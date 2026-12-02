"""Move a mirrored user onto the id the issuer now uses for that person.

The case it repairs: a service database restored from before an account's
issuer id changed. The person is here under OLD. Their first request with the
issuer's id NEW meets OLD's username, and under the default
``STAPEL_JWT_SHADOW_IDENTITY_CONFLICT = "keep_both"`` the token seam creates a
second, empty row under NEW. Once an operator knows the two ids are one
person, this command makes them one row.

It moves DATA. In one transaction:

1. OLD's and NEW's user rows are locked (``SELECT ... FOR UPDATE``, by
   primary key order). On PostgreSQL a row another connection inserts for
   OLD while the move runs waits for it, then fails its foreign key check.
2. If no row exists under NEW (FRESH), one is inserted as a copy of OLD with
   every unique column of the user table parked (from the model and from the
   database's own unique indexes), so it cannot collide with OLD. If NEW
   exists (MERGE, the ``keep_both`` case), ``--merge-into-existing`` is
   required.
3. Every foreign key, one-to-one and many-to-many row in THIS database that
   references OLD is updated to reference NEW. Each relation must target the
   user's primary key; one that does not (``to_field=...``, a related model
   whose primary key IS the user link, an unmanaged model, a model routed to
   another database, a unique constraint built from expressions) aborts the
   move.
4. Registered re-pointers (:mod:`stapel_core.django.users.rekey`) move the
   user ids that are not foreign keys.
5. The deletion collector is asked what deleting OLD would touch. Anything
   but OLD's own group and permission links (a row written for OLD that the
   plan did not move) aborts the move, naming the model. OLD is then deleted
   without cascading, inside ``shadow_rekey`` so no tombstone is published.
6. NEW's columns are set by the rules below.

Column rules, MERGE (NEW keeps its account; OLD gives it its data and name):

* NEW keeps its own ``is_staff``, ``is_superuser``, staff roles,
  ``is_active``, password, email, phone, groups, permissions and every other
  column.
* ``username``: OLD's (the name the conflict was about).
* :data:`DISPLAY_FIELDS` (first/last name, avatar, bio): OLD's where NEW's is
  empty.
* ``date_joined``: the earlier. ``last_login``: the later.
* ``--carry-privileges`` adds OLD's: ``is_staff``/``is_superuser`` become
  the OR of both, staff roles and groups/permissions the union. Never the
  password, never ``is_active``.

Column rules, FRESH (NEW is created from OLD):

* every column is OLD's, except: ``is_staff``/``is_superuser`` false, no
  staff roles, groups or permissions (``--carry-privileges`` keeps OLD's),
  and an unusable password (``--carry-password`` keeps OLD's hash).
* ``is_active``: true. If OLD is inactive the move refuses until the
  operator chooses ``--keep-inactive`` or ``--activate``.

The default is a dry run. It writes nothing and prints both rows side by side
with the outcome per column, the rows each relation re-points, the registered
re-pointers, collisions, unsupported relations, and what the command cannot
see ("not moved — check by hand"). ``--apply`` executes.

Lifecycle: if NEW is tombstoned, deactivated at the issuer, or an existing
NEW row is inactive here, ``--apply`` refuses unless ``--force-lifecycle``.

This touches THIS service's database only; every service that holds the
person under OLD runs it. Consumer mode only.

Usage::

    python manage.py rekey_shadow_user <old_id> <new_id>              # dry run
    python manage.py rekey_shadow_user <old_id> <new_id> --apply      # NEW has no row
    python manage.py rekey_shadow_user <old_id> <new_id> --apply --merge-into-existing
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from django.core.management.base import BaseCommand, CommandError

#: Columns a MERGE takes from OLD where NEW's value is empty: display
#: identity only, never a privilege, a credential or a unique column.
DISPLAY_FIELDS = ("first_name", "last_name", "avatar", "bio")

#: Privilege columns. FRESH resets them, MERGE keeps NEW's, unless
#: ``--carry-privileges``.
_FLAG_FIELDS = ("is_staff", "is_superuser")
_ROLES_FIELD = "staff_roles"

#: Non-foreign-key column names that suggest a user id (a heuristic).
_USER_ID_NAME = re.compile(r"^(user_id|owner_id|author_id|created_by.*|.*_user_id)$")

LIMITS = (
    "LIMITS: only foreign keys, one-to-ones and many-to-many links to the "
    "user's primary key in this database are moved, plus what registered "
    "re-pointers move. A user id stored without a foreign key (a generic "
    "relation, a plain UUID/char/JSON column, a db_constraint-less column "
    "under another name, another database, a cache, a search index, "
    "another service) keeps OLD's id. The list under 'not moved' is a "
    "heuristic: it names generic relations and columns whose name suggests "
    "a user id. Register a re-pointer for those that matter "
    "(stapel_core.django.users.rekey)."
)


@dataclass
class _Relation:
    model: type
    field: object
    label: str
    table: str
    old_rows: int = 0
    new_rows: int = 0
    collisions: list = field(default_factory=list)


@dataclass
class _Plan:
    relations: list = field(default_factory=list)
    unsupported: list = field(default_factory=list)
    union: dict = field(default_factory=dict)
    union_throughs: dict = field(default_factory=dict)
    absent: list = field(default_factory=list)
    repointers: list = field(default_factory=list)
    unseen: list = field(default_factory=list)

    @property
    def collisions(self):
        return [(r, c) for r in self.relations for c in r.collisions]


def _parse_id(User, raw, which):
    from django.core.exceptions import ValidationError

    try:
        value = User._meta.pk.to_python(raw)
    except (ValidationError, ValueError, TypeError):
        value = None
    if value in (None, ""):
        raise CommandError(f"{which} id {raw!r} is not a valid {User._meta.label} id")
    return value


def _unique_sets(model, fk):
    """Field-name tuples that are unique on *model* and contain *fk*, plus the
    constraints the command cannot evaluate."""
    from django.db.models import UniqueConstraint

    sets, opaque = [], []
    if fk.unique:
        sets.append(((fk.name,), None, f"unique ({fk.name})"))
    for names in model._meta.unique_together:
        if fk.name in names:
            sets.append((tuple(names), None, f"unique_together ({', '.join(names)})"))
    for constraint in model._meta.constraints:
        if not isinstance(constraint, UniqueConstraint):
            continue
        if constraint.expressions:
            opaque.append(constraint.name)
        elif fk.name in constraint.fields:
            sets.append((tuple(constraint.fields), constraint.condition, constraint.name))
    return sets, opaque


def _plan(User, old_pk, new_pk, using):
    from django.apps import apps
    from django.db import connections, router
    from django.db.models import Exists, OuterRef

    tables = set(connections[using].introspection.table_names())
    concrete_user = User._meta.concrete_model
    plan = _Plan()
    # The user's own auto-created many-to-many links (groups, permissions):
    # {through model: (field name on the user, source column, target column)}.
    for m2m in User._meta.many_to_many:
        through = m2m.remote_field.through
        if through._meta.auto_created:
            plan.union_throughs[through] = (
                m2m.name, m2m.m2m_field_name(), m2m.m2m_reverse_name()
            )
    if User._meta.parents:
        plan.unsupported.append(
            f"{User._meta.label}: multi-table inheritance on the user model"
        )

    for model in apps.get_models(include_auto_created=True):
        for fk in model._meta.concrete_fields:
            remote = getattr(fk, "remote_field", None)
            if remote is None or not (fk.many_to_one or fk.one_to_one):
                continue
            if remote.model._meta.concrete_model is not concrete_user:
                continue
            label = f"{model._meta.label}.{fk.name}"
            if model in plan.union_throughs and plan.union_throughs[model][1] == fk.name:
                name, _, target = plan.union_throughs[model]
                plan.union[name] = list(
                    model._base_manager.using(using)
                    .filter(**{fk.attname: old_pk})
                    .values_list(model._meta.get_field(target).attname, flat=True)
                )
                continue
            if not fk.target_field.primary_key:
                plan.unsupported.append(
                    f"{label}: references {fk.target_field.model._meta.label}."
                    f"{fk.target_field.name}, not the primary key"
                )
                continue
            if fk.primary_key:
                plan.unsupported.append(
                    f"{label}: the link to the user is this model's primary key"
                )
                continue
            if not model._meta.managed and not model._meta.auto_created:
                plan.unsupported.append(f"{label}: model is not managed by Django")
                continue
            if router.db_for_write(model) != using:
                plan.unsupported.append(
                    f"{label}: model is routed to database "
                    f"{router.db_for_write(model)!r}, not {using!r}"
                )
                continue
            if model._meta.db_table not in tables:
                # No table, no rows: nothing references OLD there.
                plan.absent.append(label)
                continue

            qs = model._base_manager.using(using)
            relation = _Relation(
                model=model, field=fk, label=label, table=model._meta.db_table,
                old_rows=qs.filter(**{fk.attname: old_pk}).count(),
                new_rows=qs.filter(**{fk.attname: new_pk}).count(),
            )
            sets, opaque = _unique_sets(model, fk)
            for name in opaque:
                plan.unsupported.append(
                    f"{label}: unique constraint {name} is an expression the "
                    "command cannot evaluate"
                )
            if relation.old_rows and relation.new_rows:
                for names, condition, constraint in sets:
                    scoped = qs.filter(condition) if condition is not None else qs
                    others = {
                        model._meta.get_field(n).attname: OuterRef(
                            model._meta.get_field(n).attname
                        )
                        for n in names if n != fk.name
                    }
                    colliding = scoped.filter(**{fk.attname: old_pk}).filter(
                        Exists(scoped.filter(**{fk.attname: new_pk}, **others))
                    ).count()
                    if colliding:
                        relation.collisions.append(
                            f"{relation.table} ({model._meta.label}) {constraint}: "
                            f"OLD {relation.old_rows}, NEW {relation.new_rows}, "
                            f"colliding {colliding}"
                        )
            plan.relations.append(relation)
    plan.relations.sort(key=lambda r: r.label)
    covered = _plan_repointers(plan, old_pk, using)
    plan.unseen = _unseen(User, old_pk, using, tables, covered)
    return plan


def _plan_repointers(plan, old_pk, using):
    from stapel_core.django.users.rekey import user_repointers

    covered = set()
    for entry in user_repointers():
        plan.repointers.append((entry, entry.count(old_pk, using)))
        covered.update(entry.covers)
    return covered


def _counted(qs, using):
    """``qs.count()`` in a savepoint; ``None`` when the database refuses the
    comparison (a type it cannot cast), without breaking the transaction."""
    from django.db import DatabaseError, transaction

    try:
        with transaction.atomic(using=using):
            return qs.count()
    except DatabaseError:
        return None


def _unseen(User, old_pk, using, tables, covered):
    """``[(label, kind, count)]``: generic relations and non-FK columns whose
    name suggests a user id, with the rows holding OLD's id. Read-only."""
    from django.apps import apps
    from django.core.exceptions import ValidationError
    from django.db import router

    from stapel_core.django.users.rekey import _user_content_type

    content_type = _user_content_type(User, using)
    found = []
    for model in apps.get_models():
        if model._meta.db_table not in tables or router.db_for_write(model) != using:
            continue
        qs = model._base_manager.using(using)
        for private in model._meta.private_fields:
            ct_field = getattr(private, "ct_field", None)
            fk_field = getattr(private, "fk_field", None)
            if not ct_field or not fk_field or not hasattr(private, "get_content_type"):
                continue
            object_field = model._meta.get_field(fk_field)
            label = f"{model._meta.label}.{object_field.name}"
            if label in covered:
                continue
            count = 0
            if content_type is not None:
                try:
                    value = object_field.to_python(str(old_pk))
                except (ValidationError, ValueError, TypeError):
                    value = None
                count = None if value is None else _counted(qs.filter(**{
                    model._meta.get_field(ct_field).attname: content_type.pk,
                    object_field.attname: value,
                }), using)
            found.append((label, "generic relation", count))
        for column in model._meta.concrete_fields:
            if column.is_relation or column.primary_key:
                continue
            if not _USER_ID_NAME.match(column.name) and not _USER_ID_NAME.match(column.column):
                continue
            label = f"{model._meta.label}.{column.name}"
            if label in covered:
                continue
            try:
                value = column.to_python(str(old_pk))
            except (ValidationError, ValueError, TypeError):
                continue  # this column cannot hold the id
            found.append((label, "heuristic: name",
                          _counted(qs.filter(**{column.attname: value}), using)))
    return sorted(found)


def _unique_column_sets(User, using):
    """Every set of user-table columns that must be unique together: from the
    model (unique fields, ``unique_together``, ``UniqueConstraint``) and from
    the database's own unique indexes. ``[(name, [field, ...])]``; an
    expression index is ``(name, None)``."""
    from django.db import connections
    from django.db.models import UniqueConstraint

    meta = User._meta
    by_column = {f.column: f for f in meta.concrete_fields}
    sets = []
    for f in meta.concrete_fields:
        if f.unique and not f.primary_key:
            sets.append((f"{meta.db_table}.{f.column}", [f]))
    for names in meta.unique_together:
        sets.append((f"unique_together ({', '.join(names)})",
                     [meta.get_field(n) for n in names]))
    for constraint in meta.constraints:
        if isinstance(constraint, UniqueConstraint):
            if constraint.expressions:
                sets.append((constraint.name, None))
            else:
                sets.append((constraint.name, [meta.get_field(n) for n in constraint.fields]))
    connection = connections[using]
    with connection.cursor() as cursor:
        found = connection.introspection.get_constraints(cursor, meta.db_table)
    for name, info in found.items():
        if not info.get("unique") or info.get("primary_key"):
            continue
        columns = info.get("columns") or []
        if not columns or any(c is None or c not in by_column for c in columns):
            sets.append((name, None))
        else:
            sets.append((name, [by_column[c] for c in columns]))
    return [(n, fs) for n, fs in sets
            if fs is None or not any(f.primary_key for f in fs)]


def _parking(User, new_pk, using):
    """``(parked, unparkable, expressions)``: ``{attname: value}`` NEW's copy
    holds until OLD is gone, so it cannot collide with OLD on any unique
    column of the user table.

    Every nullable column is parked as NULL (the copy gets OLD's values in
    the final update anyway), which also covers expression indexes over
    nullable columns such as ``lower(email)``. A unique set with no nullable
    column parks its first text column as ``rekey_<new hex>``. A set with
    neither is *unparkable* (the move refuses); an expression index is
    listed in *expressions* (warned about, not refused)."""
    from django.db import models

    parked = {f.attname: None for f in User._meta.concrete_fields
              if f.null and not f.primary_key}
    unparkable, expressions = [], []
    tag = f"rekey_{str(new_pk).replace('-', '')}"
    for name, fields in _unique_column_sets(User, using):
        if fields is None:
            expressions.append(name)
            continue
        if any(f.attname in parked for f in fields):
            continue
        text = [f for f in fields if isinstance(f, (models.CharField, models.TextField))]
        if text:
            limit = text[0].max_length or len(tag)
            parked[text[0].attname] = tag[-limit:] if limit < len(tag) else tag
        else:
            unparkable.append(name)
    return parked, unparkable, expressions


def _lifecycle_problems(new_pk, new_row):
    from stapel_core.django.jwt.utils import _deactivated, _tombstoned

    problems = []
    if _tombstoned(new_pk):
        problems.append(f"{new_pk} is tombstoned: the account was deleted at the issuer")
    if _deactivated(new_pk):
        problems.append(f"{new_pk} is deactivated at the issuer")
    if new_row is not None and not getattr(new_row, "is_active", True):
        problems.append(f"the existing row {new_pk} is inactive here")
    return problems


def _column_names(User):
    return {f.attname for f in User._meta.concrete_fields}


def _carry_roles(old_roles, new_roles):
    return list(dict.fromkeys([*(new_roles or []), *(old_roles or [])]))


def _final_columns(User, old, new, *, fresh, options):
    """``{attname: value}`` NEW gets once OLD is gone."""
    names = _column_names(User)
    carry = options["carry_privileges"]
    if fresh:
        values = {
            f.attname: getattr(old, f.attname)
            for f in User._meta.concrete_fields if not f.primary_key
        }
        for flag in _FLAG_FIELDS:
            if flag in names and not carry:
                values[flag] = False
        if _ROLES_FIELD in names and not carry:
            values[_ROLES_FIELD] = []
        if "password" in names and not options["carry_password"]:
            from django.contrib.auth.hashers import make_password

            values["password"] = make_password(None)
        if "is_active" in names:
            values["is_active"] = bool(old.is_active) or bool(options["activate"])
        return values
    values = {"username": old.username}
    for name in DISPLAY_FIELDS:
        if name in names and not User._meta.get_field(name).unique:
            if not getattr(new, name) and getattr(old, name):
                values[name] = getattr(old, name)
    for name, pick in (("date_joined", min), ("last_login", max)):
        if name in names:
            present = [v for v in (getattr(old, name), getattr(new, name)) if v]
            if present:
                values[name] = pick(present)
    if carry:
        for flag in _FLAG_FIELDS:
            if flag in names:
                values[flag] = bool(getattr(old, flag)) or bool(getattr(new, flag))
        if _ROLES_FIELD in names:
            values[_ROLES_FIELD] = _carry_roles(getattr(old, _ROLES_FIELD),
                                                getattr(new, _ROLES_FIELD))
    return values


def _mask_email(value):
    if not value:
        return "-"
    local, _, domain = str(value).partition("@")
    return f"{local[:1]}***@{domain}" if domain else f"{local[:1]}***"


def _shown(column, value):
    if column == "email":
        return _mask_email(value)
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (list, tuple)):
        return ",".join(str(v) for v in value) or "-"
    return "-" if value in (None, "") else str(value)


def _snapshot(user):
    """The privilege/identity view the dry run prints for one row."""
    if user is None:
        return None
    return {
        "username": user.username,
        "email": getattr(user, "email", None),
        "is_active": user.is_active,
        "is_staff": user.is_staff,
        "is_superuser": user.is_superuser,
        "staff_roles": list(getattr(user, _ROLES_FIELD, None) or []),
        "usable_password": "yes" if user.has_usable_password() else "no",
        "groups": sorted(user.groups.values_list("name", flat=True)),
        "permissions": str(user.user_permissions.count()),
    }


def _outcomes(old_s, new_s, *, fresh, options):
    """``[(column, OLD, NEW, after, outcome)]`` for the dry-run table."""
    carry = options["carry_privileges"]
    rows = []

    def add(column, after, outcome):
        rows.append((column, _shown(column, old_s[column]),
                     "(no row)" if new_s is None else _shown(column, new_s[column]),
                     _shown(column, after), outcome))

    if fresh:
        add("username", old_s["username"], "taken from OLD")
        add("email", old_s["email"], "taken from OLD")
        if old_s["is_active"]:
            add("is_active", True, "taken from OLD")
        elif options["keep_inactive"]:
            add("is_active", False, "taken from OLD (--keep-inactive)")
        elif options["activate"]:
            add("is_active", True, "set active (--activate)")
        else:
            add("is_active", False, "REFUSED: choose --keep-inactive or --activate")
        for column in ("is_staff", "is_superuser", "staff_roles", "groups"):
            if carry:
                add(column, old_s[column], "taken from OLD (--carry-privileges)")
            else:
                add(column, [] if column in ("staff_roles", "groups") else False, "dropped")
        if carry:
            add("permissions", old_s["permissions"], "taken from OLD (--carry-privileges)")
        else:
            add("permissions", "0", "dropped")
        if options["carry_password"]:
            add("usable_password", old_s["usable_password"], "taken from OLD (--carry-password)")
        else:
            add("usable_password", "no",
                "dropped (--carry-password keeps it)" if old_s["usable_password"] == "yes"
                else "dropped")
        return rows

    add("username", old_s["username"], "taken from OLD")
    add("email", new_s["email"], "kept from NEW")
    add("is_active", new_s["is_active"], "kept from NEW")
    for column in ("is_staff", "is_superuser"):
        if carry:
            add(column, old_s[column] or new_s[column], "either (--carry-privileges)")
        else:
            add(column, new_s[column], "kept from NEW")
    if carry:
        add("staff_roles", _carry_roles(old_s["staff_roles"], new_s["staff_roles"]),
            "union (--carry-privileges)")
        add("groups", sorted(set(old_s["groups"]) | set(new_s["groups"])),
            "union (--carry-privileges)")
        add("permissions", f"{new_s['permissions']}+{old_s['permissions']}",
            "union (--carry-privileges)")
    else:
        add("staff_roles", new_s["staff_roles"], "kept from NEW")
        add("groups", new_s["groups"], "kept from NEW (OLD's dropped)")
        add("permissions", new_s["permissions"], "kept from NEW (OLD's dropped)")
    add("usable_password", new_s["usable_password"], "kept from NEW")
    return rows


def _insert_copy(User, old, new_pk, using, parked):
    """NEW as a copy of OLD with the unique columns parked, no groups or
    permissions yet."""
    values = {
        f.attname: getattr(old, f.attname)
        for f in User._meta.concrete_fields
        if not f.primary_key
    }
    values.update(parked)
    copy = User(pk=new_pk, **values)
    # Not save(): it would rewrite parked values (an empty username, a NULL
    # password) and send post_save(created=True), whose receivers (a default
    # profile, a welcome mail) must not run for a row that is being moved.
    User._base_manager.db_manager(using).bulk_create([copy])
    return User._base_manager.using(using).get(pk=new_pk)


def _assert_old_is_bare(User, old, using, plan):
    """Ask the deletion collector what deleting OLD would touch. Only OLD and
    its own group/permission links may go; anything else (a row written for
    OLD that the plan did not move) aborts the move, naming the model."""
    from django.db.models.deletion import Collector, ProtectedError, RestrictedError

    allowed = set(plan.union_throughs)
    concrete_user = User._meta.concrete_model
    collector = Collector(using=using, origin=old)
    try:
        collector.collect([old])
    except (ProtectedError, RestrictedError) as exc:
        models_ = sorted({o._meta.label for o in getattr(exc, "protected_objects", None)
                          or getattr(exc, "restricted_objects", None) or ()})
        raise CommandError(
            "rows still reference OLD after the move and would block its "
            f"deletion ({', '.join(models_) or type(exc).__name__}); nothing was changed"
        ) from None
    left = set()
    for model, instances in collector.data.items():
        if model._meta.concrete_model is concrete_user:
            if any(str(i.pk) != str(old.pk) for i in instances):
                left.add(model._meta.label)
        elif instances:
            left.add(model._meta.label)
    for qs in collector.fast_deletes:
        if qs.model not in allowed and qs.exists():
            left.add(qs.model._meta.label)
    for (fk, _), objs in collector.field_updates.items():
        for batch in objs:
            if (batch.exists() if hasattr(batch, "exists") else batch):
                left.add(fk.model._meta.label)
    # Relations the collector skips (DO_NOTHING, database-level on_delete).
    for relation in plan.relations:
        if relation.model._base_manager.using(using).filter(
                **{relation.field.attname: old.pk}).exists():
            left.add(relation.model._meta.label)
    if left:
        raise CommandError(
            "rows written for OLD while the move ran would be deleted or "
            f"nulled with it ({', '.join(sorted(left))}); nothing was changed. "
            "Run the dry run again."
        )


def _delete_old_row(old, using):
    """Delete OLD's own links and its row, without the collector: nothing
    else may be removed with it (checked by :func:`_assert_old_is_bare`; a
    row the check could not see fails the database's foreign key instead)."""
    from django.db.models import signals

    User = type(old)
    for m2m in User._meta.many_to_many:
        through = m2m.remote_field.through
        if through._meta.auto_created:
            through._base_manager.using(using).filter(
                **{m2m.m2m_field_name(): old.pk}).delete()
    signals.pre_delete.send(sender=User, instance=old, using=using, origin=old)
    User._base_manager.using(using).filter(pk=old.pk)._raw_delete(using)
    signals.post_delete.send(sender=User, instance=old, using=using, origin=old)


def _clear_refusal_cache(*uids):
    from stapel_core.django.users.shadow import forget_shadow_refusals

    for uid in uids:
        forget_shadow_refusals(uid)


def _database_error_text(exc):
    """Name the constraint and table of a database error, never its values."""
    from django.db import DatabaseError

    if not isinstance(exc, DatabaseError):
        return type(exc).__name__
    cause = exc.__cause__ or exc
    diag = getattr(cause, "diag", None)
    constraint = getattr(diag, "constraint_name", None) if diag else None
    table = getattr(diag, "table_name", None) if diag else None
    if constraint or table:
        return (f"{type(exc).__name__}: constraint {constraint or '?'} "
                f"on table {table or '?'}")
    text = str(cause)
    match = re.match(r"^(UNIQUE|NOT NULL|CHECK|FOREIGN KEY) constraint failed(: [\w., ]+)?$", text)
    if match:
        return f"{type(exc).__name__}: {text}"
    return f"{type(exc).__name__} (database detail withheld)"


class Command(BaseCommand):
    help = (
        "Move a mirrored (shadow) user from OLD_ID onto NEW_ID by re-pointing "
        "every row that references OLD. Dry run by default; --apply to act."
    )

    def add_arguments(self, parser):
        parser.add_argument("old_id")
        parser.add_argument("new_id")
        parser.add_argument(
            "--apply", action="store_true",
            help="Perform the move. Without it nothing is written.",
        )
        parser.add_argument(
            "--merge-into-existing", action="store_true",
            help="NEW_ID already has a row (the keep_both case): merge OLD into it.",
        )
        parser.add_argument(
            "--force-lifecycle", action="store_true",
            help="Proceed although NEW_ID is tombstoned, deactivated or inactive.",
        )
        parser.add_argument(
            "--carry-privileges", action="store_true",
            help="Also give NEW OLD's is_staff, is_superuser, staff roles, groups "
                 "and permissions (never the password or is_active).",
        )
        parser.add_argument(
            "--carry-password", action="store_true",
            help="NEW has no row: keep OLD's password hash (default: unusable).",
        )
        parser.add_argument(
            "--keep-inactive", action="store_true",
            help="NEW has no row and OLD is inactive: create NEW inactive.",
        )
        parser.add_argument(
            "--activate", action="store_true",
            help="NEW has no row and OLD is inactive: create NEW active.",
        )

    def handle(self, *args, old_id, new_id, apply=False, merge_into_existing=False,
               force_lifecycle=False, carry_privileges=False, carry_password=False,
               keep_inactive=False, activate=False, **_):
        from django.contrib.auth import get_user_model

        from stapel_core.django.jwt.utils import _create_users_from_token

        if not _create_users_from_token():
            raise CommandError(
                "rekey_shadow_user runs only in consumer mode "
                "(JWT_CREATE_USERS_FROM_TOKEN=True); here the user table is "
                "the account store."
            )
        if keep_inactive and activate:
            raise CommandError("--keep-inactive and --activate exclude each other")
        options = dict(carry_privileges=carry_privileges, carry_password=carry_password,
                       keep_inactive=keep_inactive, activate=activate)

        User = get_user_model()
        manager = User._base_manager
        using = User._default_manager.db
        old_pk = _parse_id(User, old_id, "old")
        new_pk = _parse_id(User, new_id, "new")
        if str(old_pk) == str(new_pk):
            raise CommandError("old and new id are the same")

        old = manager.using(using).filter(pk=old_pk).first()
        if old is None:
            raise CommandError(f"no user row with id {old_pk}")
        new = manager.using(using).filter(pk=new_pk).first()
        fresh = new is None
        if not fresh and (carry_password or keep_inactive or activate):
            raise CommandError(
                "--carry-password, --keep-inactive and --activate apply only "
                "when NEW has no row; on a merge NEW keeps its own password "
                "and is_active"
            )

        plan = _plan(User, old_pk, new_pk, using)
        _, unparkable, expressions = _parking(User, new_pk, using) if fresh else ({}, [], [])
        problems = _lifecycle_problems(new_pk, new)
        inactive_old = fresh and not old.is_active and not (keep_inactive or activate)
        self._report(plan, problems, old, new, new_pk, apply, options,
                     unparkable, expressions, inactive_old)

        if not fresh and not merge_into_existing:
            raise CommandError(
                f"a user row with id {new_pk} already exists; re-run with "
                "--merge-into-existing to merge OLD into it"
            )
        if plan.unsupported:
            if apply:
                raise CommandError(
                    "unsupported relation(s), nothing was changed:\n  "
                    + "\n  ".join(plan.unsupported)
                )
            return
        if plan.collisions:
            if apply:
                raise CommandError(
                    "re-pointing would put two rows into one unique slot; "
                    "nothing was changed. Resolve these and run again:\n  "
                    + "\n  ".join(c for _, c in plan.collisions)
                )
            return
        if problems and apply and not force_lifecycle:
            raise CommandError(
                "the target's lifecycle says this person is gone: "
                + "; ".join(problems)
                + ". Nothing was changed. Use --force-lifecycle to move anyway."
            )
        if unparkable and apply:
            raise CommandError(
                "unique constraint(s) on the user table the copy cannot avoid: "
                f"{', '.join(unparkable)}; nothing was changed"
            )
        if inactive_old and apply:
            raise CommandError(
                f"OLD {old_pk} is inactive here. Choose --keep-inactive (NEW is "
                "created inactive) or --activate (NEW is created active). "
                "Nothing was changed."
            )
        if not apply:
            self.stdout.write("nothing written; re-run with --apply")
            return

        try:
            self._move(User, old_pk, new_pk, using, fresh, options)
        except CommandError:
            raise
        except Exception as exc:  # noqa: BLE001 — one clean refusal, rolled back
            raise CommandError(
                f"the move failed and nothing was changed: {_database_error_text(exc)}"
            ) from None

        _clear_refusal_cache(old_pk, new_pk)
        self.stdout.write(f"moved user {old_pk} -> {new_pk}")

    def _move(self, User, old_pk, new_pk, using, fresh, options):
        from django.db import transaction

        from stapel_core.django.jwt.utils import shadow_rekey

        manager = User._base_manager.using(using)
        with transaction.atomic(using=using), shadow_rekey(old_pk):
            # Lock both rows, in primary-key order, before re-reading anything.
            locked = {str(u.pk): u for u in manager.select_for_update()
                      .filter(pk__in=[old_pk, new_pk]).order_by("pk")}
            old = locked.get(str(old_pk))
            new = locked.get(str(new_pk))
            if old is None:
                raise CommandError(f"no user row with id {old_pk}; nothing was changed")
            if (new is None) != fresh:
                raise CommandError(
                    f"the row under {new_pk} "
                    + ("appeared" if fresh else "disappeared")
                    + " while planning; nothing was changed. Run the dry run again."
                )
            plan = _plan(User, old_pk, new_pk, using)
            if plan.unsupported or plan.collisions:
                raise CommandError(
                    "the database changed while planning; nothing was "
                    "changed. Run the dry run again."
                )
            if fresh:
                parked, unparkable, _ = _parking(User, new_pk, using)
                if unparkable:
                    raise CommandError(
                        "unique constraint(s) on the user table the copy cannot "
                        f"avoid: {', '.join(unparkable)}; nothing was changed"
                    )
                new = _insert_copy(User, old, new_pk, using, parked)
            for relation in plan.relations:
                if relation.old_rows:
                    relation.model._base_manager.using(using).filter(
                        **{relation.field.attname: old_pk}
                    ).update(**{relation.field.attname: new_pk})
            for entry, _ in plan.repointers:
                entry.repoint(old_pk, new_pk, using)
            if options["carry_privileges"]:
                for name, ids in plan.union.items():
                    getattr(new, name).add(*ids)
            old.refresh_from_db(using=using)
            new.refresh_from_db(using=using)
            _assert_old_is_bare(User, old, using, plan)
            values = _final_columns(User, old, new, fresh=fresh, options=options)
            _delete_old_row(old, using)
            manager.filter(pk=new_pk).update(**values)

    def _report(self, plan, problems, old, new, new_pk, apply, options,
                unparkable, expressions, inactive_old):
        out = self.stdout.write
        fresh = new is None
        header = "APPLY" if apply else "DRY RUN"
        action = "no row: created from OLD" if fresh else "merge into the existing row"
        out(f"{header}: move user {old.pk} -> {new_pk} (NEW {action})")
        if options["carry_privileges"]:
            out("!! --carry-privileges: OLD's is_staff, is_superuser, staff roles, "
                "groups and permissions are given to NEW. Groups and permissions "
                "persist; check that OLD's privileges belong to this person. !!")
        old_s, new_s = _snapshot(old), _snapshot(new)
        rows = _outcomes(old_s, new_s, fresh=fresh, options=options)
        out("columns (email masked):")
        widths = [max(len(r[i]) for r in rows + [("column", "OLD", "NEW", "after", "")])
                  for i in range(4)]
        out("  " + "  ".join(h.ljust(w) for h, w in zip(("column", "OLD", "NEW", "after"),
                                                         widths)) + "  outcome")
        for row in rows:
            out("  " + "  ".join(v.ljust(w) for v, w in zip(row[:4], widths)) + "  " + row[4])
        if fresh:
            out("  every other column: taken from OLD; date_joined/last_login: OLD's")
            if old_s["usable_password"] == "yes" and not options["carry_password"]:
                out("NOTICE: OLD has a usable password; NEW gets an unusable one "
                    "unless --carry-password")
        else:
            out(f"  display fields ({', '.join(DISPLAY_FIELDS)}): OLD's where NEW's "
                "is empty; date_joined: the earlier; last_login: the later; every "
                "other column: kept from NEW")
        if not old.is_active:
            if fresh and inactive_old:
                out("WARNING: OLD is inactive here; --apply refuses without "
                    "--keep-inactive or --activate")
            elif not fresh:
                out("WARNING: OLD is inactive here; NEW keeps its own is_active")
        out("rows re-pointed from OLD to NEW:")
        moving = [r for r in plan.relations if r.old_rows]
        for relation in moving:
            out(f"  {relation.label}: {relation.old_rows}")
        if not moving:
            out("  none")
        for name, ids in sorted(plan.union.items()):
            verdict = "added to NEW" if options["carry_privileges"] else "dropped with OLD"
            out(f"  user.{name}: {len(ids)} {verdict}")
        for label in plan.absent:
            out(f"  {label}: no table in this database, nothing to re-point")
        if plan.repointers:
            out("registered re-pointers:")
            for entry, count in plan.repointers:
                out(f"  {entry.name}: {count}")
        if plan.collisions:
            out("collisions (both ids hold the same unique slot):")
            for _, line in plan.collisions:
                out(f"  {line}")
        else:
            out("collisions: none")
        if plan.unsupported:
            out("unsupported relations (the move aborts):")
            for line in plan.unsupported:
                out(f"  {line}")
        for name in unparkable:
            out(f"WARNING: unique constraint {name} on the user table has no "
                "nullable or text column to park; --apply refuses")
        for name in expressions:
            out(f"WARNING: unique index {name} on the user table is an expression; "
                "nullable columns are parked, but the copy may still collide with OLD")
        out("not moved — check by hand (rows holding OLD's id):")
        for label, kind, count in plan.unseen:
            out(f"  {label} ({kind}): {'not counted' if count is None else count}")
        if not plan.unseen:
            out("  none found")
        out(LIMITS)
        for problem in problems:
            out(f"WARNING: {problem}; --apply refuses without --force-lifecycle")
