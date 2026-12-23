"""May this account act here? One answer for every path that names a user.

A request names a user in one of three ways: a verified token, a refresh token
that is about to be exchanged, or a Django session. All of them ask
:func:`account_refusal`, so a fact that ends one of them ends the others.

Decision order; the first that applies is the reason:

1. the token's own ``is_active`` claim is present and not true. No store and no
   row is read;
2. the user is banned (``user_blacklisted:<uid>``);
3. the account was deleted (``user_deleted:<uid>``): in consumer mode, and in
   every mode before a token is minted;
4. the account is deactivated (``user_deactivated:<uid>``): in consumer mode;
5. the local row is inactive, or has the shape an erasure leaves behind.

A token WITHOUT an ``is_active`` claim is judged by 2-5 alone: older issuers do
not send the claim, and its absence says nothing about the account.

2-4 fail closed on an unreachable store, with ``STAPEL_BLACKLIST_FAIL_OPEN`` as
the one switch. In authoritative mode the local row is the account, so 3 and 4
are not read there on a request.
"""
from __future__ import annotations

import logging
import re
from functools import partial
from typing import Any, Mapping, Optional

logger = logging.getLogger(__name__)

REFUSED_CLAIM = "the token states the account is inactive"
REFUSED_BANNED = "user is banned"
REFUSED_DELETED = "deleted at the issuer"
REFUSED_DEACTIVATED = "deactivated at the issuer"
REFUSED_INACTIVE_ROW = "account is not active"
REFUSED_ERASED_ROW = "account was erased here"

#: Set on a user instance a backend's ``get_user`` has already put through
#: :func:`account_refusal`, so the same request does not ask the store twice.
_CHECKED_ATTR = "_stapel_account_checked"
_INSTALLED_ATTR = "_stapel_session_guard"

#: The username ``stapel_core.gdpr.identity.anonymize_identity`` writes. The
#: full shape, not its ``deleted-`` prefix: a person may be called that. It is
#: the marker because the token sync never writes a username; it does write the
#: e-mail, which therefore decides only for a row without a username of its own.
_ERASED_USERNAME = re.compile(r"deleted-[0-9a-f]{32}")


def claims_refusal(claims: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Step 1: what the token says about its own account."""
    if claims and "is_active" in claims and claims["is_active"] not in (True,):
        return REFUSED_CLAIM
    return None


def row_refusal(user) -> Optional[str]:
    """Step 5: what an already loaded local row says. Reads nothing.

    On a user model whose ``username`` is empty or returns the e-mail, the
    e-mail is the marker: there a copy with an ``@deleted.invalid`` address is
    refused as erased, whoever wrote the address.
    """
    if not getattr(user, "is_active", True):
        return REFUSED_INACTIVE_ROW
    from stapel_core.gdpr.identity import TOMBSTONE_EMAIL_SUFFIX

    username = str(getattr(user, "username", "") or "")
    email = str(getattr(user, "email", "") or "")
    if username and username != email:
        erased = _ERASED_USERNAME.fullmatch(username) is not None
    else:
        erased = email.endswith(TOMBSTONE_EMAIL_SUFFIX)
    if erased:
        return REFUSED_ERASED_ROW
    return None


def account_refusal(
    uid=None,
    *,
    claims: Optional[Mapping[str, Any]] = None,
    user=None,
    minting: bool = False,
) -> Optional[str]:
    """Why this account may not act, or ``None``. See the module docstring.

    Pass what is known: *claims* of a verified token, a loaded *user* row, or
    a bare *uid*. ``minting=True`` is for a token exchange, where the deletion
    record counts in every mode.
    """
    refusal = claims_refusal(claims)
    if refusal:
        return refusal

    if uid is None:
        uid = (claims or {}).get("user_id") if user is None else user.pk
    if uid:
        from .authentication import is_user_blacklisted
        from .utils import _create_users_from_token, _deactivated, _tombstoned

        consumer = _create_users_from_token()
        if is_user_blacklisted(uid):
            return REFUSED_BANNED
        if (consumer or minting) and _tombstoned(uid):
            return REFUSED_DELETED
        if consumer and _deactivated(uid):
            return REFUSED_DEACTIVATED

    return row_refusal(user) if user is not None else None


def session_backend_user(user):
    """*user* when it may hold a session, else ``None``: the last step of a
    backend's ``get_user``."""
    refusal = account_refusal(user=user)
    if refusal:
        logger.info("Session user %s refused: %s", user.pk, refusal)
        return None
    setattr(user, _CHECKED_ATTR, True)
    return user


# ---------------------------------------------------------------------------
# The Django session of a request
# ---------------------------------------------------------------------------


def _on_record(uid) -> bool:
    """Is a ban, deletion or deactivation of *uid* readable right now?

    A refusal that comes from an unreachable store is not a fact about the
    account: it refuses the request and leaves the session in place.
    """
    from stapel_core.core.revocation_store import revocation_cache

    from . import deactivation, tombstone
    from .authentication import _USER_BLACKLIST_PREFIX

    keys = (
        f"{_USER_BLACKLIST_PREFIX}{uid}", tombstone._key(uid), deactivation._key(uid),
    )
    try:
        store = revocation_cache()
        return any(store.get(key) for key in keys)
    except Exception as exc:
        logger.error("Cannot read the revocation store for %s: %s", uid, exc)
        return False


def _session_uid(request):
    """The primary key the request's Django session names, or ``None``."""
    from django.contrib.auth import SESSION_KEY, get_user_model
    from django.core.exceptions import ValidationError

    session = getattr(request, "session", None)
    raw = session.get(SESSION_KEY) if session is not None else None
    if raw is None:
        return None
    try:
        return get_user_model()._meta.pk.to_python(raw)
    except (ValidationError, ValueError, TypeError):
        # Another service's primary key type: not a user of this service.
        return None


def _flush(request, uid, refusal: str):
    from django.contrib.auth.models import AnonymousUser

    logger.warning("Django session of user %s ended: %s", uid, refusal)
    request.session.flush()
    request.user = request._cached_user = AnonymousUser()
    # Dropped, not set: login() may follow in the same request, and before
    # Django 6.1 it does not replace this cache.
    request.__dict__.pop("_acached_user", None)
    return request.user


def _settle(request, user):
    """The user of the request's session after the guard: *user*, or anonymous
    with the session flushed.

    In authoritative mode the row is left to the session's own backend: a host
    may have chosen one that admits inactive users (Django's
    ``AllowAllUsersModelBackend``). A ban ends the session in both modes.
    """
    from django.contrib.auth.models import AnonymousUser

    from .utils import _create_users_from_token

    consumer = _create_users_from_token()
    if user.is_authenticated:
        if getattr(user, _CHECKED_ATTR, False):
            return user
        uid, row = user.pk, user if consumer else None
    else:
        # The backend answered nobody. When the session names a user, find out
        # whether that is a refusal; only a refused session costs this query.
        uid = _session_uid(request)
        if uid is None:
            return user
        row = None
        if consumer:
            from django.contrib.auth import get_user_model

            row = get_user_model()._base_manager.filter(pk=uid).first()

    refusal = account_refusal(uid, user=row)
    if refusal is None:
        return user
    if (row is not None and row_refusal(row)) or _on_record(uid):
        return _flush(request, uid, refusal)
    logger.warning("Session user %s refused: %s", uid, refusal)
    return AnonymousUser()


def guard_session_user(request) -> None:
    """Put the session user of *request* behind :func:`account_refusal`.

    Lazy, like the attributes it wraps: a request that never looks at its user
    loads no session, no row and no key. A ``request.user`` that is already a
    concrete object was not resolved from the session and is left alone.
    """
    from django.utils.functional import SimpleLazyObject

    if getattr(request, _INSTALLED_ATTR, False) or not hasattr(request, "session"):
        return
    inner = getattr(request, "user", None)
    if type(inner) is not SimpleLazyObject:
        return
    setattr(request, _INSTALLED_ATTR, True)

    def resolve():
        inner.is_authenticated  # noqa: B018 - evaluates the lazy object
        return _settle(request, inner._wrapped)

    request.user = SimpleLazyObject(resolve)
    if hasattr(request, "auser"):
        request.auser = partial(_guarded_auser, request, request.auser)


async def _guarded_auser(request, inner):
    from asgiref.sync import sync_to_async

    user = await inner()
    if getattr(request, "_stapel_auser", None) is not user:
        user = await sync_to_async(_settle)(request, user)
        request._acached_user = request._stapel_auser = user
    return user


def end_refused_session(request, claims: Mapping[str, Any], refusal) -> None:
    """The token presented with *request* was refused: so is a session of the
    same user. A session of somebody else is judged on its own facts."""
    from django.contrib.auth import get_user_model
    from django.core.exceptions import ValidationError

    if refusal != REFUSED_CLAIM:
        # Banned, deleted, deactivated, inactive: the session is judged by the
        # same facts when its user is resolved, which is now.
        if hasattr(request, "user"):
            request.user.is_authenticated  # noqa: B018 - evaluates it
        return
    uid = _session_uid(request)
    if uid is None:
        return
    try:
        same = uid == get_user_model()._meta.pk.to_python(claims.get("user_id"))
    except (ValidationError, ValueError, TypeError):
        same = False
    if same:
        _flush(request, uid, refusal)


__all__ = [
    "account_refusal",
    "claims_refusal",
    "end_refused_session",
    "guard_session_user",
    "row_refusal",
    "session_backend_user",
]
