"""The shadow user row, materialised from an EVENT instead of a token.

In a fleet, identities live in one service and every other service holds a
shadow copy of the rows it needs a foreign key to. That copy is written by
:func:`stapel_core.django.jwt.utils.get_or_create_user_from_jwt` the first
time the account presents a token HERE — which is the only moment an HTTP
request can supply one.

A bus consumer has no token, and it usually runs FIRST. The publisher emits
inside the registration request; the account's first call to this particular
service comes later, if it ever comes at all. So every handler that inserts a
row keyed on ``users.id`` in reaction to an event is racing a writer it does
not control, and losing is the common case, not the corner:

* a recordings service, 2026-09-13 — ``workspace.personal.created`` arrived
  before the shadow row and ``ZoomIngestSettings.objects.get_or_create`` died
  on ``ForeignKeyViolation ... Key (user_id)=(13484e5c-…) is not present in
  table "users"``, 3 events, 22 failed attempts, all three parked in the DLQ.
  The user's Zoom ingest default was never written and never retried.
* ``stapel_workspaces`` 0.30.3 — the same race, the other outcome: the
  consumer logged "user not found, skipping", committed the offset, and the
  account had no personal workspace for the rest of its life.
* ``stapel_billing`` / ``billing_ext`` (audit minor #11) — a charge for
  somebody who had never opened the billing screen was dropped with a
  warning, so everything they consumed in that window was free.

Three services, three independently written work-arounds, one seam. This is
that seam.

WHAT IT IS NOT. It does not authenticate anybody and it does not sync an
account. An event is not a token: it may not assert ``is_staff``,
``is_superuser``, ``staff_roles`` or ``is_active``, and this function refuses
to pass any of them on even when the payload carries them. Those fields
arrive from the right authority the first time the person presents a JWT.

WHY IT ONLY EVER INSERTS. The token seam,
``get_or_create_user_from_jwt``, is a SYNC as well as a get-or-create: in
consumer mode it REPLACES ``is_staff`` and ``is_superuser`` from the claims,
because a token is the issuer speaking about the account right now. An event
payload carries no privileges, so the seam would read that silence as
``False`` and demote the row. Under ``STAPEL_JWT_SHADOW_IDENTITY_CONFLICT =
"rekey"`` it also deletes another local row whose username, email or phone
the token carries. Neither is an event handler's business, so this module
does not call it. :func:`create_shadow_row` is the whole write: one INSERT of
a row with no privileges. If the id was inserted by somebody else in the
meantime, that row is returned exactly as it is. If another account holds the
username, the row is created under the reserved name
``shadow_<32 hex of the id>`` (``keep_both``, the default). Any other
collision deletes nothing and raises :class:`ShadowUserConflict`.

A refused id is remembered for :data:`SHADOW_REFUSAL_TTL` seconds in the
default cache, per path (``token`` / ``event``): within that window a retry
is refused without another INSERT and without another ERROR line. The memory
is consulted only when there is no row, so a row that appears is returned at
once; ``manage.py rekey_shadow_user`` and :func:`forget_shadow_refusals`
clear it.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Mapping, Optional

from django.db import IntegrityError, transaction

logger = logging.getLogger(__name__)

#: Claims an event may never speak for. See the module docstring.
_PRIVILEGE_FIELDS = ("is_staff", "is_superuser", "staff_roles", "is_active")

#: Identity fields an event MAY carry through to the created row.
_IDENTITY_FIELDS = ("email", "username", "phone", "auth_type")

#: Prefix of the reserved collision username. ``StapelUsernameValidator``
#: refuses ``shadow_`` followed by 32 hex digits, so an issuer that validates
#: usernames with it cannot hand that name to anybody.
RESERVED_USERNAME_PREFIX = "shadow_"

#: Seconds a refused id is refused from memory, without a new INSERT.
SHADOW_REFUSAL_TTL = 300

_REFUSAL_PATHS = ("token", "event")


def _create_users_from_token() -> bool:
    from stapel_core.django.jwt.utils import _create_users_from_token as _flag

    return _flag()


def _deterministic_username(uid: str, *, anonymous: bool) -> str:
    """The default username for a payload that carries none.

    Derived from the id, not from ``uuid4()``, so that two retries of the
    same event propose the same name and the call is replayable. The ``anon_``
    prefix is the one ``User.create_anonymous`` uses. When this name is taken
    by another row, the reserved :func:`shadow_reserved_username` is used.
    """
    suffix = uuid.UUID(uid).hex[:12] if _is_uuid(uid) else str(uid)[:12]
    return f"{'anon' if anonymous else 'user'}_{suffix}"


def shadow_reserved_username(uid) -> str:
    """``shadow_<32 hex>``: the username a mirrored row takes when its own
    is held by another local row. Built from the whole id, so it cannot be
    predicted from a prefix, and refused by core's username validator, so it
    cannot be registered. Guests take the same form; ``is_anonymous`` tells
    them apart."""
    text = str(uid)
    suffix = uuid.UUID(text).hex if _is_uuid(text) else text
    return f"{RESERVED_USERNAME_PREFIX}{suffix}"


def _is_uuid(value: Any) -> bool:
    try:
        uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return False
    return True


def _refusal_key(path: str, uid) -> str:
    return f"stapel:shadow_refused:{path}:{uid}"


def shadow_refusal_cached(path: str, uid) -> bool:
    """Was *uid* refused on *path* within the last :data:`SHADOW_REFUSAL_TTL`
    seconds? An unreachable cache answers ``False``: the attempt is made."""
    from django.core.cache import cache

    try:
        return bool(cache.get(_refusal_key(path, uid)))
    except Exception:  # noqa: BLE001 — memory is an optimisation
        return False


def remember_shadow_refusal(path: str, uid) -> None:
    from django.core.cache import cache

    try:
        cache.set(_refusal_key(path, uid), 1, SHADOW_REFUSAL_TTL)
    except Exception:  # noqa: BLE001
        logger.debug("shadow refusal for %s not remembered", uid, exc_info=True)


def forget_shadow_refusals(uid) -> None:
    """Drop the remembered refusals for *uid* on both paths."""
    from django.core.cache import cache

    try:
        cache.delete_many([_refusal_key(path, uid) for path in _REFUSAL_PATHS])
    except Exception:  # noqa: BLE001
        logger.debug("shadow refusals for %s not forgotten", uid, exc_info=True)


def _normalized_username(User, value):
    normalize = getattr(User, "normalize_username", None)
    return normalize(value) if normalize and value else value


def _holders(User, uid, fields: Mapping[str, Any], manager=None) -> dict[str, str]:
    """``{field: holder pk}`` for each identity value another local id holds.

    Values are normalised the way the INSERT stores them (NFKC for the
    username, the manager's email normalisation), so a value that collides
    only after normalisation is found.
    """
    manager = manager if manager is not None else User._default_manager
    held = {}
    for field in ("username", "email", "phone"):
        value = fields.get(field)
        if not value:
            continue
        if field == "username":
            value = _normalized_username(User, value)
        elif field == "email" and hasattr(manager, "normalize_email"):
            value = manager.normalize_email(value)
        other = (
            manager.filter(**{field: value}).exclude(pk=uid)
            .values_list("pk", flat=True).first()
        )
        if other is not None:
            held[field] = str(other)
    return held


def _conflict(uid, held: Mapping[str, str], mode: str, *, fallback_taken=False):
    from stapel_core.django.jwt.utils import ShadowUserConflict

    fields = list(held) + (["fallback username"] if fallback_taken else [])
    conflict = ShadowUserConflict(
        f"shadow row for {uid} not inserted: "
        f"{', '.join(fields) or 'a constraint'} held by another account"
    )
    conflict.held = fields
    conflict.other_ids = sorted(set(held.values()))
    conflict.mode = mode
    return conflict


def create_shadow_row(uid: str, identity: Mapping[str, Any]):
    """INSERT the shadow row for *uid*, or return the row already under it.

    *identity* may carry ``email``, ``username``, ``phone``, ``auth_type`` and
    ``is_anonymous``; every other key is ignored. The row is inserted with
    ``is_staff``, ``is_superuser`` and ``staff_roles`` cleared, no groups, no
    permissions and an unusable password, whatever *identity* says.

    * A row under *uid* already, including one another writer inserted while
      this call ran: it is re-read and returned untouched. The re-read
      happens after every failed INSERT and again before any refusal, so an
      account whose row exists is never refused. No UPDATE is ever issued.
    * The username is held by another id (after NFKC normalisation), under
      ``keep_both`` (the default): the row is inserted under
      :func:`shadow_reserved_username`, logged at WARNING with the key
      ``shadow_identity_conflict`` and counted
      (``outcome=fallback_username``).
    * Anything else (an email or phone under a host unique index, a taken
      reserved name, a username collision under ``rekey``): nothing is
      deleted or changed, and
      :class:`~stapel_core.django.jwt.utils.ShadowUserConflict` (an
      ``IntegrityError``) is raised naming the fields, with ``held`` and
      ``other_ids`` attributes. It carries no database text: it is raised
      ``from None``.

    Every INSERT runs in a savepoint, so a caller's transaction stays usable
    after any outcome. *uid* is the string form, exactly as the token seam
    receives it from a claim. This function neither logs a refusal nor
    remembers it; :func:`ensure_shadow_user` does both.
    """
    from django.contrib.auth import get_user_model

    from stapel_core.django.jwt.utils import (
        _count_identity_conflict,
        shadow_identity_conflict_mode,
    )

    User = get_user_model()
    manager = User._default_manager

    fields: dict[str, Any] = {}
    for field in _IDENTITY_FIELDS:
        value = identity.get(field)
        if value:
            fields[field] = value
    if "is_anonymous" in identity:
        fields["is_anonymous"] = bool(identity["is_anonymous"])
    if fields.get("email") and hasattr(manager, "normalize_email"):
        fields["email"] = manager.normalize_email(fields["email"])
    if fields.get("username"):
        fields["username"] = User.normalize_username(fields["username"])

    user = User(pk=uid, **fields)
    user.is_staff = False
    user.is_superuser = False
    user.is_active = True
    if hasattr(user, "staff_roles"):
        user.staff_roles = []
    user.set_unusable_password()

    def insert() -> bool:
        try:
            with transaction.atomic(using=manager.db):
                user.save(force_insert=True, using=manager.db)
        except IntegrityError:
            return False
        return True

    def present():
        return manager.filter(pk=uid).first()

    if insert():
        return user
    existing = present()
    if existing is not None:
        return existing

    mode = shadow_identity_conflict_mode()
    held = _holders(User, uid, fields)
    fallback = shadow_reserved_username(uid)
    fallback_taken = False
    if "username" in held and mode == "keep_both":
        fallback_taken = (
            fallback == user.username
            or manager.filter(username=fallback).exclude(pk=uid).exists()
        )
        if not fallback_taken:
            user.username = fallback
            if insert():
                logger.warning(
                    "shadow_identity_conflict user_id=%s mode=keep_both "
                    "held_by_another=username other_id=%s "
                    "outcome=fallback_username username=%s path=event "
                    "hint=\"if both ids are one person: manage.py "
                    "rekey_shadow_user %s %s --merge-into-existing\"",
                    uid, held["username"], fallback, held["username"], uid,
                )
                _count_identity_conflict("keep_both", "fallback_username")
                return user
            held = _holders(User, uid, fields)

    existing = present()
    if existing is not None:
        return existing
    raise _conflict(uid, held, mode, fallback_taken=fallback_taken) from None


def ensure_shadow_user(user_id, payload: Optional[Mapping[str, Any]] = None):
    """The local user row for *user_id*, created from *payload* if missing.

    Call this at the top of any event handler that is about to write a row
    with a foreign key to ``users``, passing the event payload as it came.

    *payload* is optional and may carry ``email``, ``username``, ``phone``,
    ``auth_type`` and ``is_anonymous``. Anything else — privileges above
    all — is ignored on purpose. An anonymous account's ``email`` is forced
    to ``NULL`` rather than an empty string, because the column is unique and
    two guests would collide on ``""``; its username defaults to
    ``anon_<id hex12>`` (``user_<id hex12>`` otherwise), and to the reserved
    ``shadow_<id hex>`` when that default is held by another row.

    Returns the ``User``, or ``None`` when there is genuinely nobody:

    * no id in the payload;
    * the account was deleted or deactivated at the issuer (consumer mode;
      the same fleet-wide facts ``get_or_create_user_from_jwt`` consults, so
      a handler cannot revive a tombstoned account by the back door);
    * ``JWT_CREATE_USERS_FROM_TOKEN`` is off — the deployment says its own
      user table is authoritative, and a background worker is the last place
      allowed to overrule that;
    * the row could not be created: a
      :class:`~stapel_core.django.jwt.utils.ShadowUserConflict` (see
      :func:`create_shadow_row`) is logged once at ERROR with the key
      ``shadow_identity_conflict``, the holder's id and the repair command,
      counted, and remembered for :data:`SHADOW_REFUSAL_TTL` seconds; a
      retry inside that window returns ``None`` without an INSERT and is
      counted as ``outcome=refused_cached``. Any other failure is logged
      with its traceback. Log lines name the payload's keys, never its
      values.

    A ``None`` is a decision, not a crash: the caller skips its write and
    says so. It is idempotent — a second call returns the first call's row
    and writes nothing. A row that exists, including one another writer
    inserted between this function's check and its INSERT, is returned
    untouched.
    """
    payload_keys = sorted(str(k) for k in (payload or {}))
    uid = str(user_id).strip() if user_id is not None else ""
    if not uid or uid.lower() in ("none", "null"):
        logger.error(
            "ensure_shadow_user called with no user id (payload_keys=%s)",
            ",".join(payload_keys),
        )
        return None

    from stapel_core.django.jwt.utils import (
        ShadowUserConflict,
        _count_identity_conflict,
        _deactivated,
        _tombstoned,
        shadow_identity_conflict_mode,
    )

    consumer_mode = _create_users_from_token()

    # Lifecycle first, before the row is consulted at all — the same order
    # and the same reason as the JWT seam: in consumer mode a row that is
    # present locally says nothing about whether the account still exists at
    # the issuer, so "deleted" has to be a fact carried from there.
    if consumer_mode:
        if _tombstoned(uid):
            logger.warning(
                "ensure_shadow_user refused: user %s was deleted at the issuer", uid
            )
            return None
        if _deactivated(uid):
            logger.warning(
                "ensure_shadow_user refused: user %s is deactivated at the issuer", uid
            )
            return None

    from django.contrib.auth import get_user_model

    User = get_user_model()

    try:
        existing = User.objects.filter(pk=uid).first()
    except Exception:
        logger.error("ensure_shadow_user: %r is not a usable user id", uid)
        return None
    if existing is not None:
        # Untouched on purpose — see the module docstring.
        return existing

    if not consumer_mode:
        logger.warning(
            "ensure_shadow_user: user %s is unknown here and "
            "JWT_CREATE_USERS_FROM_TOKEN is off — not creating a shadow row",
            uid,
        )
        return None

    if shadow_refusal_cached("event", uid):
        _count_identity_conflict(shadow_identity_conflict_mode(), "refused_cached")
        logger.debug("ensure_shadow_user: %s refused from memory", uid)
        return None

    data = dict(payload or {})
    for field in _PRIVILEGE_FIELDS:
        data.pop(field, None)

    identity: dict[str, Any] = {"user_id": uid}
    for field in _IDENTITY_FIELDS:
        value = data.get(field)
        if value:
            identity[field] = value

    anonymous = bool(data.get("is_anonymous"))
    if "is_anonymous" in data:
        identity["is_anonymous"] = anonymous
    if anonymous:
        # A guest has no email anchor. The column is unique, so "" would make
        # the second guest collide with the first.
        identity.pop("email", None)
        identity.setdefault("auth_type", "anonymous")
    identity.setdefault("username", _deterministic_username(uid, anonymous=anonymous))

    try:
        user = create_shadow_row(uid, identity)
    except ShadowUserConflict as exc:
        held = getattr(exc, "held", [])
        other_ids = getattr(exc, "other_ids", [])
        mode = getattr(exc, "mode", shadow_identity_conflict_mode())
        logger.error(
            "shadow_identity_conflict user_id=%s mode=%s held_by_another=%s "
            "other_id=%s outcome=refused error=%s path=event payload_keys=%s "
            "hint=\"if both ids are one person: manage.py rekey_shadow_user "
            "<other_id> %s\"",
            uid, mode, ",".join(held) or "none", ",".join(other_ids) or "unknown",
            type(exc).__name__, ",".join(payload_keys), uid,
        )
        _count_identity_conflict(mode, "refused")
        remember_shadow_refusal("event", uid)
        return None
    except Exception as exc:
        logger.error(
            "ensure_shadow_user: could not materialise the shadow row for "
            "user %s from the event: %s (payload_keys=%s)",
            uid,
            type(exc).__name__,
            ",".join(payload_keys),
            exc_info=True,
        )
        return None

    logger.info("ensure_shadow_user: shadow row for user %s is present", uid)
    return user


__all__ = [
    "RESERVED_USERNAME_PREFIX",
    "SHADOW_REFUSAL_TTL",
    "create_shadow_row",
    "ensure_shadow_user",
    "forget_shadow_refusals",
    "shadow_reserved_username",
]
