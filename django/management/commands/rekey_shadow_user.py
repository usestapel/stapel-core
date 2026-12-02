"""Move a mirrored user onto the id the issuer now uses for that person.

The case it repairs: a service database restored from before an account's
issuer id changed. The person is here under OLD. Their first request with the
issuer's id NEW meets OLD's username, and under the default
``STAPEL_JWT_SHADOW_IDENTITY_CONFLICT = "keep_both"`` the token seam creates a
second, empty row under NEW. Once an operator knows the two ids are one
person, this command makes them one row.

It RE-POINTS, it does not delete and re-create. In one transaction:

1. If no row exists under NEW, one is inserted as a copy of OLD, with OLD's
   unique identity values (username, email, phone) held back until step 4.
   If NEW exists (the ``keep_both`` case), ``--merge-into-existing`` is
   required and NEW's own related rows stay where they are.
2. Every foreign key, one-to-one and many-to-many link in THIS database that
   references OLD is updated to reference NEW. Relations are discovered from
   the installed models; each must target the user's primary key. A relation
   that does not (``to_field=...``, a related model whose primary key IS the
   user link, a model routed to another database or not managed by Django)
   is reported as unsupported and the command aborts, as is a unique
   constraint built from expressions on a model that links to the user. A
   model whose table does not exist in this database holds no rows and is
   listed as such. Generic relations (content type + object id) are not
   foreign keys and are not seen.
3. OLD's groups and permissions are added to NEW's (a union; nothing is
   removed from NEW).
4. OLD, which nothing references any more, is deleted inside ``shadow_rekey``
   so no deletion tombstone is published for it, and NEW takes OLD's columns.

Column rules for NEW after the move:

* ``id``: NEW.
* ``date_joined``: the earlier of the two. ``last_login``: the later of the
  two (an absent value loses).
* every other concrete column (username, email, phone, password hash, names,
  ``is_active``, ``is_staff``, ``is_superuser``, ``staff_roles``, profile
  fields, ...): OLD's value. The next token re-syncs ``is_staff``,
  ``is_superuser`` and ``staff_roles`` in consumer mode as usual.
* groups and user permissions: the union of both.

If re-pointing would put two rows into one unique slot of a related table
(OLD and NEW both have a profile, both are members of one team), the command
aborts with nothing changed and lists the table, the constraint and the
counts. It never drops either row: the operator resolves the slot and runs it
again. A database-level unique index Django does not know about is caught by
the transaction instead: the command fails and nothing is changed.

The default is a dry run. It writes nothing and prints, per relation, the rows
that will be re-pointed, the rows that would collide and any unsupported
relation. ``--apply`` executes.

The target's lifecycle is checked first: if NEW is tombstoned (deleted at the
issuer), deactivated at the issuer, or an existing NEW row is inactive here,
the dry run says so and ``--apply`` refuses unless ``--force-lifecycle`` is
given.

This touches THIS service's database only. Every service that holds the
person under OLD runs it for itself.

Consumer mode only: at the issuer the user table IS the account store, and
moving a primary key there is not bookkeeping.

Usage::

    python manage.py rekey_shadow_user <old_id> <new_id>              # dry run
    python manage.py rekey_shadow_user <old_id> <new_id> --apply
    python manage.py rekey_shadow_user <old_id> <new_id> --apply --merge-into-existing
"""
from __future__ import annotations

from dataclasses import dataclass, field

from django.core.management.base import BaseCommand, CommandError

#: Identity columns another row may hold under a unique index. They are held
#: back on the copy inserted under NEW and set once OLD is gone.
_HELD_BACK = ("username", "email", "phone")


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
    absent: list = field(default_factory=list)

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
    # The user's own auto-created many-to-many links (groups, permissions):
    # {through model: (field name on the user, source column, target column)}.
    union_throughs = {}
    for m2m in User._meta.many_to_many:
        through = m2m.remote_field.through
        if through._meta.auto_created:
            union_throughs[through] = (
                m2m.name, m2m.m2m_field_name(), m2m.m2m_reverse_name()
            )

    plan = _Plan()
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
            if model in union_throughs and union_throughs[model][1] == fk.name:
                name, _, target = union_throughs[model]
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
    return plan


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


def _insert_copy(User, old, new_pk, using):
    """NEW as a copy of OLD, with the unique identity values held back."""
    values = {
        f.attname: getattr(old, f.attname)
        for f in User._meta.concrete_fields
        if not f.primary_key
    }
    copy = User(pk=new_pk, **values)
    copy.username = f"rekey_{new_pk}"[: User._meta.get_field("username").max_length]
    for name in ("email", "phone"):
        try:
            column = User._meta.get_field(name)
        except Exception:  # noqa: BLE001 — a host model without the column
            continue
        if column.null:
            setattr(copy, column.attname, None)
    copy.save(force_insert=True, using=using)
    return copy


def _delete_old_row(old, using):
    old.delete(using=using)


def _merged_columns(User, old_values, new_values):
    merged = {}
    for f in User._meta.concrete_fields:
        if f.primary_key:
            continue
        name = f.attname
        if name == "date_joined":
            candidates = [v for v in (old_values[name], new_values[name]) if v]
            merged[name] = min(candidates) if candidates else old_values[name]
        elif name == "last_login":
            candidates = [v for v in (old_values[name], new_values[name]) if v]
            merged[name] = max(candidates) if candidates else None
        else:
            merged[name] = old_values[name]
    return merged


def _clear_refusal_cache(*uids):
    from stapel_core.django.users.shadow import forget_shadow_refusals

    for uid in uids:
        forget_shadow_refusals(uid)


class Command(BaseCommand):
    help = (
        "Move a mirrored (shadow) user from OLD_ID onto NEW_ID by re-pointing "
        "every row that references OLD. Dry run by default; --apply to act."
    )

    def add_arguments(self, parser):
        parser.add_argument("old_id")
        parser.add_argument("new_id")
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Perform the move. Without it nothing is written.",
        )
        parser.add_argument(
            "--merge-into-existing",
            action="store_true",
            help="NEW_ID already has a row (the keep_both case): merge OLD into it.",
        )
        parser.add_argument(
            "--force-lifecycle",
            action="store_true",
            help="Proceed although NEW_ID is tombstoned, deactivated or inactive.",
        )

    def handle(self, *args, old_id, new_id, apply=False, merge_into_existing=False,
               force_lifecycle=False, **options):
        from django.contrib.auth import get_user_model
        from django.db import transaction

        from stapel_core.django.jwt.utils import _create_users_from_token, shadow_rekey

        if not _create_users_from_token():
            raise CommandError(
                "rekey_shadow_user runs only in consumer mode "
                "(JWT_CREATE_USERS_FROM_TOKEN=True); here the user table is "
                "the account store."
            )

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

        plan = _plan(User, old_pk, new_pk, using)
        problems = _lifecycle_problems(new_pk, new)
        self._report(plan, problems, old_pk, new_pk, new, apply)

        if new is not None and not merge_into_existing:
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
        if not apply:
            self.stdout.write("nothing written; re-run with --apply")
            return

        try:
            with transaction.atomic(using=using), shadow_rekey(old_pk):
                # Re-read inside the transaction: the plan was computed outside.
                locked = _plan(User, old_pk, new_pk, using)
                if locked.unsupported or locked.collisions:
                    raise CommandError(
                        "the database changed while planning; nothing was "
                        "changed. Run the dry run again."
                    )
                if new is None:
                    new = _insert_copy(User, old, new_pk, using)
                for relation in locked.relations:
                    if relation.old_rows:
                        relation.model._base_manager.using(using).filter(
                            **{relation.field.attname: old_pk}
                        ).update(**{relation.field.attname: new_pk})
                for name, ids in locked.union.items():
                    getattr(new, name).add(*ids)
                old.refresh_from_db(using=using)
                new.refresh_from_db(using=using)
                old_values = {f.attname: getattr(old, f.attname)
                              for f in User._meta.concrete_fields}
                new_values = {f.attname: getattr(new, f.attname)
                              for f in User._meta.concrete_fields}
                _delete_old_row(old, using)
                manager.using(using).filter(pk=new_pk).update(
                    **_merged_columns(User, old_values, new_values)
                )
        except CommandError:
            raise
        except Exception as exc:  # noqa: BLE001 — one clean refusal, rolled back
            raise CommandError(
                f"the move failed and nothing was changed: {type(exc).__name__}: {exc}"
            ) from exc

        _clear_refusal_cache(old_pk, new_pk)
        self.stdout.write(f"moved user {old_pk} -> {new_pk}")

    def _report(self, plan, problems, old_pk, new_pk, new, apply):
        out = self.stdout.write
        header = "APPLY" if apply else "DRY RUN"
        action = "merge into the existing row" if new is not None else "create it"
        out(f"{header}: move user {old_pk} -> {new_pk} (NEW {action})")
        out("rows re-pointed from OLD to NEW:")
        moving = [r for r in plan.relations if r.old_rows]
        for relation in moving:
            out(f"  {relation.label}: {relation.old_rows}")
        if not moving:
            out("  none")
        for name, ids in sorted(plan.union.items()):
            out(f"  user.{name}: {len(ids)} added to NEW (union)")
        for label in plan.absent:
            out(f"  {label}: no table in this database, nothing to re-point")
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
        for problem in problems:
            out(f"WARNING: {problem}; --apply refuses without --force-lifecycle")
