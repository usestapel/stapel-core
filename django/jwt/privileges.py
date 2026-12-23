"""What a token may change on a user row that already exists.

A token repeats what was true when it was issued, for the rest of its life.
:data:`TOKEN_FIELDS` lists every column the token sync writes and how far a
token is believed for it; a test compares the list with the writer.

Privileges (``is_staff``, ``is_superuser``, ``staff_roles``) are the case that
needs a fact from the issuer. A copy takes them from tokens, because that is
the only way a promotion reaches a service without an event projection. So the
issuer publishes what the account holds now, with the time, into the same
shared store as the deactivation record: ``user_privileges:<uid>``. A token
issued at or before that time is believed only as far as the record goes, on
the row and for the request; a later token is believed as sent.

The record is written by a ``post_save`` receiver on ``AUTH_USER_MODEL`` in
issuer mode, after commit. A queryset ``update()`` sends no signal: call
:func:`publish_privileges` next to it. No record (an issuer that does not
write one, an expired or flushed store) leaves the token believed as sent.
The record lives as long as a deactivation record, which is longer than any
access token.

An unreachable store follows ``STAPEL_BLACKLIST_FAIL_OPEN`` like every read of
it: closed, the token gives no privileges (the account guard has refused the
request before that); open, it is believed as sent.
"""
from __future__ import annotations

import inspect
import logging
import time
from typing import Any, Dict, Mapping, Optional

logger = logging.getLogger(__name__)

#: Raised only by a token newer than the issuer's record; lowered by any.
NOT_FROM_AN_OLDER_TOKEN = "not from an older token"
#: Moves from guest to registered only. The issuer never undoes a sign-up, so
#: a token that states one is right however old it is.
ONE_WAY = "one way"
#: Grants nothing by itself. A token may write an outdated value; the next
#: token or event corrects it.
INFORMATIONAL = "informational"

#: Every column the token sync writes on an existing row. A column that is not
#: here (``is_active``, ``username``, the verified flags, names) is not written.
TOKEN_FIELDS: Dict[str, str] = {
    "is_staff": NOT_FROM_AN_OLDER_TOKEN,
    "is_superuser": NOT_FROM_AN_OLDER_TOKEN,
    "staff_roles": NOT_FROM_AN_OLDER_TOKEN,
    "is_anonymous": ONE_WAY,
    "auth_type": ONE_WAY,
    "email": INFORMATIONAL,
    "phone": INFORMATIONAL,
}

PRIVILEGE_FIELDS = tuple(
    name for name, rule in TOKEN_FIELDS.items() if rule == NOT_FROM_AN_OLDER_TOKEN
)

PRIVILEGES_PREFIX = "user_privileges:"

_NOTHING = {"is_staff": False, "is_superuser": False, "staff_roles": []}
_ABSENT = object()


def tokens_may_raise() -> bool:
    """``STAPEL_JWT_TOKEN_MAY_RAISE_PRIVILEGES``, default ``True``.

    ``False`` is for a service that applies the issuer's events with
    ``source="event"``: there a token only ever lowers privileges, on a new
    copy too, and an event raises them.
    """
    from django.conf import settings

    value = getattr(settings, "STAPEL_JWT_TOKEN_MAY_RAISE_PRIVILEGES", True)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _key(uid) -> str:
    return f"{PRIVILEGES_PREFIX}{uid}"


def asserts_privileges(claims: Mapping[str, Any]) -> bool:
    return any(claims.get(name) for name in PRIVILEGE_FIELDS)


def capped(claims: Mapping[str, Any], held: Mapping[str, Any]) -> Dict[str, Any]:
    """*claims* without the privileges that *held* does not have. A privilege
    that *held* does not name is unknown there and stays as claimed."""
    result = dict(claims)
    for flag in ("is_staff", "is_superuser"):
        result[flag] = bool(claims.get(flag)) and bool(held.get(flag, True))
    if "staff_roles" in claims:
        # Roles belong to staff: the issuer's serializer sends none otherwise.
        staff = result["is_staff"] or result["is_superuser"]
        roles = (claims["staff_roles"] or []) if staff else []
        if "staff_roles" in held:
            kept = {str(role) for role in held["staff_roles"] or []}
            roles = [role for role in roles if str(role) in kept]
        result["staff_roles"] = list(roles)
    return result


def capped_by_row(claims: Mapping[str, Any], user=None) -> Dict[str, Any]:
    """:func:`capped` by what the local row holds; by nothing without a row."""
    held = _NOTHING if user is None else {
        name: getattr(user, name, None) for name in PRIVILEGE_FIELDS
    }
    return capped(claims, held)


def _held_by(user) -> Dict[str, Any]:
    """The privileges of *user*, read from the instance: a host model may
    expose one as a property instead of a column. One that cannot be read is
    recorded as not held. Only one that the model's class does not define, and
    the instance does not have either, is left out."""
    held: Dict[str, Any] = {}
    for name in PRIVILEGE_FIELDS:
        try:
            value = getattr(user, name)
            if name == "staff_roles":
                value = [str(role) for role in value or []]
            else:
                value = bool(value)
        except Exception as exc:
            # The static lookup runs no descriptor: a property whose getter
            # raises AttributeError is still defined by the class.
            defined = inspect.getattr_static(type(user), name, _ABSENT) is not _ABSENT
            if isinstance(exc, AttributeError) and not defined:
                continue
            logger.error(
                "Cannot read %s of %s, recorded as not held: %s", name, user.pk, exc)
            value = [] if name == "staff_roles" else False
        held[name] = value
    return held


def current_claims(claims: Mapping[str, Any]) -> Mapping[str, Any]:
    """*claims* of a validated token, as far as the issuer's record goes.

    The store is read only for claims that assert a privilege. Claims with
    neither ``exp`` nor ``iat`` are not a token's and are returned unchanged:
    a projection handler that does not say so yet. A token without ``iat``
    counts as older than any record.
    """
    if not asserts_privileges(claims) or not ("exp" in claims or "iat" in claims):
        return claims
    from stapel_core.core.revocation_store import revocation_cache

    uid = claims.get("user_id")
    try:
        record = revocation_cache().get(_key(uid))
    except Exception as exc:
        logger.error("Cannot read the privileges record for %s: %s", uid, exc)
        from .authentication import _blacklist_fail_open

        return claims if _blacklist_fail_open() else capped(claims, _NOTHING)
    if not isinstance(record, dict):
        return claims
    try:
        newer = int(claims["iat"]) > int(record["at"])
    except (KeyError, TypeError, ValueError):
        newer = False
    return claims if newer else capped(claims, record)


def publish_privileges(uid) -> bool:
    """Publish what the row of *uid* holds now. ``False`` when there is no row
    or the store refused it.

    Called for you after a ``save()`` of the user in issuer mode. Call it next
    to a queryset ``update()`` of ``is_staff``, ``is_superuser`` or
    ``staff_roles``, after the transaction has committed.
    """
    from django.contrib.auth import get_user_model
    from django.db import router

    from stapel_core.core.revocation_store import revocation_cache

    from .deactivation import deactivation_ttl

    User = get_user_model()
    try:
        user = User._base_manager.using(router.db_for_write(User)).filter(pk=uid).first()
        if user is None:
            return False
        record = {**_held_by(user), "at": int(time.time())}
        revocation_cache().set(_key(uid), record, deactivation_ttl())
    except Exception as exc:
        logger.error("Cannot publish the privileges of %s: %s", uid, exc)
        return False
    return True


def _on_user_saved(
    sender, instance, created=False, raw=False, using=None,
    update_fields: Optional[Any] = None, **kwargs,
):
    """``post_save``: the issuer's row may have lost a privilege."""
    from django.db import transaction

    from .utils import _create_users_from_token

    # A new account has no earlier token; a copy is not the issuer's word.
    if created or raw or instance.pk is None or _create_users_from_token():
        return
    if update_fields is not None and not set(PRIVILEGE_FIELDS) & set(update_fields):
        return
    pk = instance.pk
    transaction.on_commit(lambda: publish_privileges(pk), using=using)


def connect_privileges_broadcast() -> None:
    """Wire the receiver onto AUTH_USER_MODEL. Idempotent (dispatch_uid)."""
    from django.conf import settings
    from django.db.models.signals import post_save

    post_save.connect(
        _on_user_saved,
        sender=settings.AUTH_USER_MODEL,
        dispatch_uid="stapel_core_user_privileges_broadcast",
    )


__all__ = [
    "INFORMATIONAL",
    "NOT_FROM_AN_OLDER_TOKEN",
    "ONE_WAY",
    "PRIVILEGE_FIELDS",
    "TOKEN_FIELDS",
    "publish_privileges",
    "tokens_may_raise",
]
