"""Re-pointers for user ids ``manage.py rekey_shadow_user`` cannot see.

The command moves every foreign key, one-to-one and many-to-many row that
references the old id. A user id stored WITHOUT a foreign key is invisible to
it: a generic relation (content type + object id), a plain UUID or char
column, a JSON field, a column in another database. The command reports the
generic relations and the columns whose name suggests a user id, with the
count of rows holding the old id, under "not moved — check by hand".

A host or library that owns such a column registers a re-pointer for it,
from its ``AppConfig.ready()``. Every registered re-pointer is shown in the
dry run with its count and runs inside the command's transaction, after the
foreign keys are moved and before the old row is deleted; if it raises,
nothing is changed. ::

    from stapel_core.django.users.rekey import register_user_id_column

    class MyConfig(AppConfig):
        def ready(self):
            register_user_id_column(AuditEntry, "actor_id")

Registering the same name twice with the same callables is a no-op; with
different ones it raises. :func:`register_user_id_column` and
:func:`register_generic_user_relation` are no-ops when called again for the
same model and field under the same name (an ``AppConfig.ready()`` that runs
twice); a different target under that name raises.

Rows of a model built on :class:`stapel_core.django.models.RevisionMixin` get
a new revision when they are moved, so a client syncing with
``get_changes_since(cursor)`` receives them. ``save()`` is not called and
``pre_save``/``post_save`` are not sent; :data:`post_repoint` is, once per
relation, after the command's transaction commits.
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from stapel_core.signals import post_repoint

#: ``count(old_pk, using) -> rows holding old_pk``
CountCallable = Callable[[Any, str], int]
#: ``repoint(old_pk, new_pk, using) -> rows changed``
RepointCallable = Callable[[Any, Any, str], int]


@dataclass(frozen=True)
class UserRepointer:
    """One registered re-pointer. *covers* lists ``app_label.Model.field``
    labels it handles; the command leaves them out of "check by hand"."""

    name: str
    count: CountCallable
    repoint: RepointCallable
    covers: tuple[str, ...] = ()
    #: What a built-in helper re-points (kind, model label, field names);
    #: identical re-registration is recognised by it. Empty for callables.
    target: tuple = field(default=(), compare=False)
    #: The model a built-in helper re-points (the :data:`post_repoint` sender).
    model: Any = field(default=None, compare=False)



_lock = threading.Lock()
_repointers: dict[str, UserRepointer] = {}


def register_user_repointer(
    name: str,
    *,
    count: CountCallable,
    repoint: RepointCallable,
    covers=(),
) -> UserRepointer:
    """Register *repoint* under *name*. Call from ``AppConfig.ready()``.

    *count* answers how many rows hold the old id (the dry run prints it);
    *repoint* moves them and returns how many it changed. Both receive the
    database alias the command works on, and run inside its transaction.
    """
    return _register(name, count, repoint, covers, target=())


def _register(name, count, repoint, covers, *, target, model=None) -> UserRepointer:
    label = str(name or "").strip()
    if not label:
        raise ValueError("register_user_repointer() needs a non-empty name")
    if not callable(count) or not callable(repoint):
        raise TypeError(f"user re-pointer {label!r}: count and repoint must be callable")
    entry = UserRepointer(label, count, repoint, tuple(str(c) for c in covers), target, model)
    with _lock:
        existing = _repointers.get(label)
        if existing is not None:
            same = (existing.target == entry.target and existing.covers == entry.covers
                    if target else existing == entry)
            if not same:
                raise ValueError(
                    f"user re-pointer {label!r} is already registered for "
                    "something else; one name is one re-pointer"
                )
            return existing
        _repointers[label] = entry
    return entry


def unregister_user_repointer(name: str) -> None:
    """Remove *name* (tests, and a library that turns a feature off)."""
    with _lock:
        _repointers.pop(str(name), None)


def user_repointers() -> tuple[UserRepointer, ...]:
    """The registered re-pointers, by name."""
    with _lock:
        return tuple(_repointers[k] for k in sorted(_repointers))


def _forms(field, pk) -> list:
    """The stored forms of *pk* a column of *field*'s type may hold: the id
    itself for a UUID column; for a text column holding a UUID, both the
    canonical dashed form and the 32-hex form."""
    from django.db import models

    forms = [field.to_python(str(pk))]
    if isinstance(field, (models.CharField, models.TextField)):
        try:
            parsed = uuid.UUID(str(pk))
        except (ValueError, AttributeError, TypeError):
            return forms
        for form in (str(parsed), parsed.hex):
            if form not in forms:
                forms.append(form)
    return forms


def move_rows(queryset, field, new_value) -> int:
    """Set *field* to *new_value* on every row of *queryset*; the rows moved.

    One statement. A model built on
    :class:`~stapel_core.django.models.RevisionMixin` also gets new
    revisions, allocated the way its ``save()`` allocates them (the table's
    revision lock, then ``MAX(revision) + 1``), one distinct number per row
    (``MAX + 1 .. MAX + n``, by primary key), so ``get_changes_since(cursor)``
    returns every moved row and a page boundary cannot fall inside a shared
    number. ``save()`` is not called and no model signal is sent.
    """
    from django.db import connections, transaction
    from django.db.models import F, Max

    from stapel_core.django.models import RevisionMixin, _get_revision_lock

    model, using = queryset.model, queryset.db
    if not issubclass(model, RevisionMixin):
        return queryset.update(**{field.attname: new_value})

    connection = connections[using]
    qn = connection.ops.quote_name
    meta = model._meta
    table, pk = qn(meta.db_table), qn(meta.pk.column)
    column, revision = qn(field.column), qn(meta.get_field("revision").column)
    inner, params = (queryset.order_by().annotate(rk_pk=F("pk")).values_list("rk_pk")
                     .query.get_compiler(using).as_sql())
    sql = (
        f"UPDATE {table} SET {column} = %s, {revision} = %s + moved.rn "
        f"FROM (SELECT ids.rk_pk, ROW_NUMBER() OVER (ORDER BY ids.rk_pk) AS rn "
        f"FROM ({inner}) AS ids) AS moved "
        f"WHERE {table}.{pk} = moved.rk_pk"
    )

    def run():
        with transaction.atomic(using=using):
            model._lock_revision_table(using)
            base = model._base_manager.using(using).aggregate(top=Max("revision"))["top"] or 0
            with connection.cursor() as cursor:
                cursor.execute(sql, [field.get_db_prep_value(new_value, connection), base,
                                     *params])
                return cursor.rowcount

    if connection.vendor == "postgresql":
        return run()
    with _get_revision_lock(using, meta.db_table):
        return run()


def register_user_id_column(model, field_name: str, *, name: str | None = None) -> UserRepointer:
    """A re-pointer for a plain column holding a user id (no foreign key).

    The column's own type decides the comparison: a UUID column matches the
    id; a char or text column matches both the canonical dashed form and the
    32-hex form, and a moved row keeps the form it had. Calling it again for
    the same model and field under the same name is a no-op.
    """
    field = model._meta.get_field(field_name)
    label = f"{model._meta.label}.{field.name}"

    def count(old_pk, using):
        return model._base_manager.using(using).filter(
            **{f"{field.attname}__in": _forms(field, old_pk)}).count()

    def repoint(old_pk, new_pk, using):
        manager = model._base_manager.using(using)
        return sum(
            move_rows(manager.filter(**{field.attname: old}), field, new)
            for old, new in zip(_forms(field, old_pk), _forms(field, new_pk))
        )

    return _register(name or label, count, repoint, (label,),
                     target=("column", model._meta.label, field.name), model=model)


def register_generic_user_relation(
    model, ct_field: str = "content_type", fk_field: str = "object_id", *, name: str | None = None
) -> UserRepointer:
    """A re-pointer for a generic relation (content type + object id) whose
    rows may point at the user model. Calling it again for the same model and
    fields under the same name is a no-op."""
    from django.contrib.auth import get_user_model

    object_field = model._meta.get_field(fk_field)
    ct_attname = model._meta.get_field(ct_field).attname
    label = f"{model._meta.label}.{object_field.name}"

    def rows(old_pk, using):
        ct = _user_content_type(get_user_model(), using)
        if ct is None:
            return None
        return model._base_manager.using(using).filter(
            **{ct_attname: ct.pk, object_field.attname: object_field.to_python(str(old_pk))})

    def count(old_pk, using):
        qs = rows(old_pk, using)
        return 0 if qs is None else qs.count()

    def repoint(old_pk, new_pk, using):
        qs = rows(old_pk, using)
        if qs is None:
            return 0
        return move_rows(qs, object_field, object_field.to_python(str(new_pk)))

    return _register(name or label, count, repoint, (label,),
                     target=("generic", model._meta.label, ct_field, object_field.name),
                     model=model)


def _user_content_type(User, using):
    """The user model's content type, read-only: ``None`` when contenttypes
    is not installed or has no row for it (then nothing can point at it)."""
    from django.apps import apps

    if not apps.is_installed("django.contrib.contenttypes"):
        return None
    from django.contrib.contenttypes.models import ContentType

    return ContentType.objects.db_manager(using).filter(
        app_label=User._meta.app_label, model=User._meta.model_name
    ).first()


__all__ = [
    "UserRepointer",
    "move_rows",
    "post_repoint",
    "register_generic_user_relation",
    "register_user_id_column",
    "register_user_repointer",
    "unregister_user_repointer",
    "user_repointers",
]
