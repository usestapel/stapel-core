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

A username of the reserved shape that is not the caller's OWN reserved name
is treated as held by another account, so the row is created under the
caller's own reserved name: no id can hold another id's reserved name here.

A refused id is remembered for :func:`shadow_refusal_ttl` seconds (setting
``STAPEL_JWT_SHADOW_REFUSAL_TTL``, default :data:`SHADOW_REFUSAL_TTL`) in the
default cache, per service and path (``token`` / ``event``): the key carries
:func:`service_discriminator`, so two services sharing one cache without
``KEY_PREFIX`` do not read each other's refusals. The entry records which
fields were held and by which id. A retry inside the window re-checks that
with one primary-key query: while the holder still holds the value it is
refused without an INSERT and without an ERROR line; once it does not, the
entry is dropped and the retry proceeds. The memory is consulted only when
there is no row, so a row that appears is returned at once;
``manage.py rekey_shadow_user`` and :func:`forget_shadow_refusals` clear it.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import uuid
from typing import Any, Mapping, Optional

from django.db import IntegrityError, transaction

from .guest import AUTH_TYPE_GUEST, AUTH_TYPE_UNKNOWN, stated_guest

logger = logging.getLogger(__name__)

#: Claims an event may never speak for. See the module docstring.
_PRIVILEGE_FIELDS = ("is_staff", "is_superuser", "staff_roles", "is_active")

#: Identity fields an event MAY carry through to the created row.
_IDENTITY_FIELDS = ("email", "username", "phone", "auth_type")

#: Prefix of the reserved collision username. ``StapelUsernameValidator``
#: refuses ``shadow_`` followed by 32 hex digits, so an issuer that validates
#: usernames with it cannot hand that name to anybody.
RESERVED_USERNAME_PREFIX = "shadow_"

#: Default seconds a refused id is refused from memory, without a new
#: INSERT. ``STAPEL_JWT_SHADOW_REFUSAL_TTL`` overrides it; 0 turns it off.
SHADOW_REFUSAL_TTL = 60

_RESERVED_SHAPE = re.compile(r"shadow_[0-9a-f]{32}", re.IGNORECASE)

#: Key of the reserved-name holder in a refusal's ``holders`` mapping.
RESERVED_HOLDER = "reserved username"

_REFUSAL_PATHS = ("token", "event")


#: First key of the advisory lock that serialises first-sight INSERTs of one
#: user id; the second key is derived from the id.
_INSERT_LOCK_CLASS = 0x53484457


def _insert_lock_key(uid) -> int:
    text = str(uid).strip()
    if _is_uuid(text):
        text = str(uuid.UUID(text))
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:4], "big", signed=True)


def _shadow_row_absent_locked(manager, uid, using: str) -> bool:
    """Is there still no row under *uid*? Asked under the INSERT lock.

    Call it inside ``transaction.atomic(using=using)``, right before the
    INSERT, and insert only on ``True``. *using* is the alias the INSERT is
    written to; the re-check reads the same alias, never a read replica. On
    PostgreSQL it first takes a transaction-level advisory lock keyed on the
    id, so a concurrent writer of the same id waits until this transaction
    ends and then finds the row: the loser of a first-sight race sends no
    INSERT, and the server logs no unique violation. The row is still written
    by ``save()``, so the model's ``save()`` override and the host's
    ``pre_save``/``post_save`` receivers run as before.

    Limits: on other backends only the re-check runs. A writer that does not
    take the lock still loses on the primary key, which every caller
    handles. Under REPEATABLE READ or SERIALIZABLE the caller's snapshot
    predates the wait, so the re-check cannot see the winner's row and the
    INSERT is sent and refused exactly as without the lock.
    """
    from django.db import connections

    connection = connections[using]
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(%s, %s)",
                [_INSERT_LOCK_CLASS, _insert_lock_key(uid)],
            )
    return not manager.db_manager(using).filter(pk=uid).exists()


def _create_users_from_token() -> bool:
    from stapel_core.django.jwt.utils import _create_users_from_token as _flag

    return _flag()


def _deterministic_username(uid: str, *, guest: bool) -> str:
    """The default username for a payload that carries none.

    Derived from the id, not from ``uuid4()``, so that two retries of the
    same event propose the same name and the call is replayable. The ``anon_``
    prefix is the one ``User.create_anonymous`` uses. ``user_`` takes 16 hex
    digits, not the 12 of versions before 0.107.5: by those 12
    :func:`~.guest.guest_status` recognises a copy one of them created. When
    the name is taken by another row, the reserved
    :func:`shadow_reserved_username` is used.
    """
    digits = uuid.UUID(uid).hex if _is_uuid(uid) else str(uid)
    return f"anon_{digits[:12]}" if guest else f"user_{digits[:16]}"


def shadow_reserved_username(uid) -> str:
    """``shadow_<32 hex>``: the username a mirrored row takes when its own
    is held by another local row. Built from the whole id, so it cannot be
    predicted from a prefix, and refused by core's username validator, so it
    cannot be registered. Guests take the same form; ``is_anonymous`` tells
    them apart."""
    text = str(uid)
    suffix = uuid.UUID(text).hex if _is_uuid(text) else text
    return f"{RESERVED_USERNAME_PREFIX}{suffix}"


def reserved_name_owner(username) -> Optional[str]:
    """The id whose reserved name *username* is, or ``None`` when it does not
    have the reserved shape (``shadow_<32 hex>``, any letter case)."""
    if not username or not _RESERVED_SHAPE.fullmatch(str(username)):
        return None
    return str(uuid.UUID(str(username)[len(RESERVED_USERNAME_PREFIX):]))


def foreign_reserved_name(username, uid) -> Optional[str]:
    """The owning id when *username* is ANOTHER id's reserved name, else
    ``None``. Compared after the caller has normalised the username."""
    owner = reserved_name_owner(username)
    if owner is None:
        return None
    if str(username).lower() == shadow_reserved_username(uid).lower():
        return None
    return owner


def _is_uuid(value: Any) -> bool:
    try:
        uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return False
    return True


#: The longest refusal window accepted; a larger value is invalid.
_MAX_REFUSAL_TTL = 7 * 24 * 3600


def service_discriminator() -> str:
    """This service's part of a shadow-memory cache key.

    ``STAPEL_SERVICE_NAME``, else ``SERVICE_NAME`` (the names the identity
    mirror registers under), else a hash of the default database (vendor,
    host, port, name) and the user table: whatever the host's cache
    ``KEY_PREFIX`` is, two services do not share an entry.
    """
    from django.conf import settings

    name = getattr(settings, "STAPEL_SERVICE_NAME", "") or getattr(settings, "SERVICE_NAME", "")
    if name:
        return str(name).strip().lower().replace(" ", "-")
    from django.contrib.auth import get_user_model
    from django.db import connections

    db = connections["default"].settings_dict
    seed = "|".join(str(db.get(k) or "") for k in ("ENGINE", "HOST", "PORT", "NAME"))
    seed += "|" + get_user_model()._meta.db_table
    return "db-" + hashlib.sha256(seed.encode()).hexdigest()[:16]


def _refusal_key(path: str, uid) -> str:
    return f"stapel:shadow_refused:{service_discriminator()}:{path}:{uid}"


def shadow_refusal_ttl() -> int:
    """Seconds a refusal is remembered: ``STAPEL_JWT_SHADOW_REFUSAL_TTL``, or
    :data:`SHADOW_REFUSAL_TTL`. A value of 0 or less turns the memory off. A
    value that is not a finite number of seconds up to a week (text, NaN,
    infinity, an overflow) is invalid and gives the default."""
    from django.conf import settings

    raw = getattr(settings, "STAPEL_JWT_SHADOW_REFUSAL_TTL", SHADOW_REFUSAL_TTL)
    try:
        number = float(raw)
        if not math.isfinite(number) or number > _MAX_REFUSAL_TTL:
            return SHADOW_REFUSAL_TTL
        return int(number)
    except (TypeError, ValueError, OverflowError):
        return SHADOW_REFUSAL_TTL


def shadow_refusal_cached(path: str, uid, fields: Optional[Mapping[str, Any]] = None) -> bool:
    """Is *uid* still refused on *path*?

    ``False`` when nothing is remembered or the cache is unreachable (the
    attempt is made). When the remembered refusal names its holders and the
    caller passes the identity *fields* it is about to insert, the holders
    are re-checked with one primary-key query: a holder that no longer holds
    the value drops the entry and the answer is ``False``.
    """
    from django.core.cache import cache

    key = _refusal_key(path, uid)
    try:
        entry = cache.get(key)
    except Exception:  # noqa: BLE001 — memory is an optimisation
        return False
    if not isinstance(entry, dict):
        # Not an entry this module wrote: a miss, never a blind refusal.
        return False
    holders = entry.get("holders")
    if not holders or fields is None:
        return True
    try:
        held = _still_held(uid, holders, fields)
    except Exception:  # noqa: BLE001 — an unreadable re-check keeps the refusal
        logger.debug("shadow refusal re-check for %s failed", uid, exc_info=True)
        return True
    if held:
        return True
    try:
        cache.delete(key)
    except Exception:  # noqa: BLE001
        pass
    return False


def _still_held(uid, holders: Mapping[str, str], fields: Mapping[str, Any]) -> bool:
    """Does the conflict a refusal recorded still stand for *fields*?

    One query: the holders' rows by primary key. An email or phone still
    held keeps it; a held username keeps it only while the reserved name is
    held as well (when the refusal recorded that), because otherwise the
    username collision now resolves to the reserved name.
    """
    from django.contrib.auth import get_user_model

    User = get_user_model()
    manager = User._default_manager
    wanted = {}
    for field in ("username", "email", "phone"):
        value = fields.get(field)
        if not value:
            continue
        if field == "username":
            value = _normalized_username(User, value)
        elif field == "email" and hasattr(manager, "normalize_email"):
            value = manager.normalize_email(value)
        wanted[field] = value
    if RESERVED_HOLDER in holders:
        wanted[RESERVED_HOLDER] = shadow_reserved_username(uid)
    columns = [c for c in ("username", "email", "phone")
               if any(c == f or (c == "username" and f == RESERVED_HOLDER) for f in holders)]
    ids = {str(v) for f, v in holders.items() if f in wanted}
    if not ids or not columns:
        return False
    rows = {str(r["pk"]): r for r in manager.filter(pk__in=ids).values("pk", *columns)}

    def holds(field):
        holder = holders.get(field)
        if holder is None or field not in wanted:
            return False
        column = "username" if field == RESERVED_HOLDER else field
        row = rows.get(str(holder))
        return row is not None and row.get(column) == wanted[field]

    if holds("email") or holds("phone"):
        return True
    if holds("username"):
        return RESERVED_HOLDER not in holders or holds(RESERVED_HOLDER)
    return False


def remember_shadow_refusal(path: str, uid, holders: Optional[Mapping[str, str]] = None) -> None:
    """Remember that *uid* was refused on *path*. *holders* is
    ``{field: holding id}``; with it a later retry can tell that the conflict
    is gone (see :func:`shadow_refusal_cached`)."""
    from django.core.cache import cache

    ttl = shadow_refusal_ttl()
    if ttl <= 0:
        return
    entry = {"holders": {str(k): str(v) for k, v in (holders or {}).items()}}
    try:
        cache.set(_refusal_key(path, uid), entry, ttl)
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


def _conflict(uid, held: Mapping[str, str], mode: str, *, reserved_holder=None):
    from stapel_core.django.jwt.utils import ShadowUserConflict

    holders = dict(held)
    if reserved_holder is not None:
        holders[RESERVED_HOLDER] = str(reserved_holder)
    fields = list(held) + (["fallback username"] if reserved_holder is not None else [])
    conflict = ShadowUserConflict(
        f"shadow row for {uid} not inserted: "
        f"{', '.join(fields) or 'a constraint'} held by another account"
    )
    conflict.held = fields
    conflict.holders = holders
    conflict.other_ids = sorted(set(held.values()))
    conflict.mode = mode
    return conflict


def _reserved_holder(manager, uid, fallback):
    """The pk of ANOTHER row holding *fallback*, or ``None``."""
    return (manager.filter(username=fallback).exclude(pk=uid)
            .values_list("pk", flat=True).first())


def _log_foreign_reserved(uid, owner, own, path):
    from stapel_core.django.jwt.utils import _count_identity_conflict

    logger.warning(
        "shadow_identity_conflict user_id=%s mode=keep_both "
        "held_by_another=username reason=reserved_for_another_id other_id=%s "
        "outcome=fallback_username username=%s path=%s",
        uid, owner, own, path,
    )
    _count_identity_conflict("keep_both", "fallback_username")


def create_shadow_row(uid: str, identity: Mapping[str, Any]):
    """INSERT the shadow row for *uid*, or return the row already under it.

    *identity* may carry ``email``, ``username``, ``phone``, ``auth_type`` and
    ``is_anonymous``; every other key is ignored. When it says nothing about
    the account being a guest, ``auth_type`` is stored empty and
    :func:`~stapel_core.django.users.guest.guest_status` is ``None``. The row is inserted with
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
    after any outcome. Before it, the id is locked and re-read (see
    :func:`_shadow_row_absent_locked`): a concurrent writer of the same id
    returns the row without sending an INSERT the server would refuse. *uid*
    is the string form, exactly as the token seam receives it from a claim.
    This function neither logs a refusal nor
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
    guest = stated_guest(identity)
    if guest is not None:
        fields["is_anonymous"] = guest
        if guest:
            fields.setdefault("auth_type", AUTH_TYPE_GUEST)
    elif hasattr(User, "auth_type"):
        fields["auth_type"] = AUTH_TYPE_UNKNOWN
    if fields.get("email") and hasattr(manager, "normalize_email"):
        fields["email"] = manager.normalize_email(fields["email"])
    if fields.get("username"):
        fields["username"] = User.normalize_username(fields["username"])

    mode = shadow_identity_conflict_mode()
    owner = foreign_reserved_name(fields.get("username"), uid)
    if owner is not None:
        # Another id's reserved name is held by that id, whether or not its
        # row exists here yet: it is never inserted under this id.
        if mode != "keep_both":
            existing = manager.filter(pk=uid).first()
            if existing is not None:
                return existing
            raise _conflict(uid, {"username": owner}, mode) from None
        fields["username"] = shadow_reserved_username(uid)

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
                if not _shadow_row_absent_locked(manager, uid, manager.db):
                    return False
                user.save(force_insert=True, using=manager.db)
        except IntegrityError:
            return False
        return True

    def present():
        return manager.filter(pk=uid).first()

    if insert():
        if owner is not None:
            _log_foreign_reserved(uid, owner, user.username, "event")
        return user
    existing = present()
    if existing is not None:
        return existing

    held = _holders(User, uid, fields)
    fallback = shadow_reserved_username(uid)
    reserved_holder = None
    if "username" in held and mode == "keep_both":
        reserved_holder = _reserved_holder(manager, uid, fallback)
        if reserved_holder is None and fallback == user.username:
            reserved_holder = held["username"]
        if reserved_holder is None:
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
    raise _conflict(uid, held, mode, reserved_holder=reserved_holder) from None


def ensure_shadow_user(user_id, payload: Optional[Mapping[str, Any]] = None):
    """The local user row for *user_id*, created from *payload* if missing.

    Call this at the top of any event handler that is about to write a row
    with a foreign key to ``users``, passing the event payload as it came.

    *payload* is optional and may carry ``email``, ``username``, ``phone``,
    ``auth_type`` and ``is_anonymous``. Anything else — privileges above
    all — is ignored on purpose. An anonymous account's ``email`` is forced
    to ``NULL`` rather than an empty string, because the column is unique and
    two guests would collide on ``""``; its username defaults to
    ``anon_<id hex12>`` (``user_<id hex16>`` otherwise), and to the reserved
    ``shadow_<id hex>`` when that default is held by another row.

    Pass ``is_anonymous`` whenever the event carries it. Without it the copy's
    :func:`~stapel_core.django.users.guest.guest_status` is ``None``, and a
    limit treats it as a guest until the account's first token or projection
    event.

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
      counted, and remembered for :func:`shadow_refusal_ttl` seconds; a
      retry inside that window while the holder still holds the value
      returns ``None`` without an INSERT and is counted as
      ``outcome=refused_cached``. Any other failure is logged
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

    data = dict(payload or {})
    for field in _PRIVILEGE_FIELDS:
        data.pop(field, None)

    identity: dict[str, Any] = {"user_id": uid}
    for field in _IDENTITY_FIELDS:
        value = data.get(field)
        if value:
            identity[field] = value

    guest = stated_guest(data)
    if guest is not None:
        identity["is_anonymous"] = guest
    if guest:
        # A guest has no email anchor. The column is unique, so "" would make
        # the second guest collide with the first.
        identity.pop("email", None)
        identity.setdefault("auth_type", AUTH_TYPE_GUEST)
    identity.setdefault("username", _deterministic_username(uid, guest=bool(guest)))

    if shadow_refusal_cached("event", uid, identity):
        _count_identity_conflict(shadow_identity_conflict_mode(), "refused_cached")
        logger.debug("ensure_shadow_user: %s refused from memory", uid)
        return None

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
        remember_shadow_refusal("event", uid, getattr(exc, "holders", None))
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
    "foreign_reserved_name",
    "forget_shadow_refusals",
    "reserved_name_owner",
    "service_discriminator",
    "shadow_refusal_ttl",
    "shadow_reserved_username",
]
