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
different ones it raises.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable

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
    label = str(name or "").strip()
    if not label:
        raise ValueError("register_user_repointer() needs a non-empty name")
    if not callable(count) or not callable(repoint):
        raise TypeError(f"user re-pointer {label!r}: count and repoint must be callable")
    entry = UserRepointer(label, count, repoint, tuple(str(c) for c in covers))
    with _lock:
        existing = _repointers.get(label)
        if existing is not None:
            if existing != entry:
                raise ValueError(
                    f"user re-pointer {label!r} is already registered with "
                    "different callables; one name is one re-pointer"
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


def _value_for(field, pk):
    return field.to_python(str(pk))


def register_user_id_column(model, field_name: str, *, name: str | None = None) -> UserRepointer:
    """A re-pointer for a plain column holding a user id (no foreign key).

    The column's own type decides the comparison: a UUID column matches the
    id, a char column its canonical string form.
    """
    field = model._meta.get_field(field_name)
    label = f"{model._meta.label}.{field.name}"

    def count(old_pk, using):
        return model._base_manager.using(using).filter(
            **{field.attname: _value_for(field, old_pk)}).count()

    def repoint(old_pk, new_pk, using):
        return model._base_manager.using(using).filter(
            **{field.attname: _value_for(field, old_pk)}
        ).update(**{field.attname: _value_for(field, new_pk)})

    return register_user_repointer(name or label, count=count, repoint=repoint, covers=(label,))


def register_generic_user_relation(
    model, ct_field: str = "content_type", fk_field: str = "object_id", *, name: str | None = None
) -> UserRepointer:
    """A re-pointer for a generic relation (content type + object id) whose
    rows may point at the user model."""
    from django.contrib.auth import get_user_model

    object_field = model._meta.get_field(fk_field)
    ct_attname = model._meta.get_field(ct_field).attname
    label = f"{model._meta.label}.{object_field.name}"

    def rows(old_pk, using):
        ct = _user_content_type(get_user_model(), using)
        if ct is None:
            return None
        return model._base_manager.using(using).filter(
            **{ct_attname: ct.pk, object_field.attname: _value_for(object_field, old_pk)})

    def count(old_pk, using):
        qs = rows(old_pk, using)
        return 0 if qs is None else qs.count()

    def repoint(old_pk, new_pk, using):
        qs = rows(old_pk, using)
        if qs is None:
            return 0
        return qs.update(**{object_field.attname: _value_for(object_field, new_pk)})

    return register_user_repointer(name or label, count=count, repoint=repoint, covers=(label,))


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
    "register_generic_user_relation",
    "register_user_id_column",
    "register_user_repointer",
    "unregister_user_repointer",
    "user_repointers",
]
