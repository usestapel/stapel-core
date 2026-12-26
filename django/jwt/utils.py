"""
Django utility functions for JWT authentication.

Provides helper functions for loading user data from Django User model.
"""

import logging
from contextlib import contextmanager
from typing import Any, Dict, Optional

from django.db import DatabaseError, IntegrityError, transaction

logger = logging.getLogger(__name__)


def load_jwt_config_from_settings():
    """
    Load JWT configuration from Django settings.

    This function creates a JWTConfig instance with all necessary parameters
    from Django settings, supporting both HS256 and RS256 algorithms.

    For RS256, keys can be provided either:
    - Directly as PEM content via JWT_PRIVATE_KEY/JWT_PUBLIC_KEY settings
    - As file paths via JWT_PRIVATE_KEY_PATH/JWT_PUBLIC_KEY_PATH settings

    Returns:
        JWTConfig instance configured from Django settings
    """
    from datetime import timedelta

    from django.conf import settings

    from stapel_core.core.config import JWTConfig

    algorithm = getattr(settings, "JWT_ALGORITHM", "HS256")

    issuer = getattr(settings, "JWT_ISSUER", "stapel-auth")
    # JWKS URL for jku header - derive from issuer if not explicitly set
    jwks_url = getattr(settings, "JWT_JWKS_URL", None)
    if not jwks_url and issuer.startswith("http"):
        prefix = getattr(settings, "STAPEL_AUTH_SERVICE_PREFIX", "auth") or ""
        prefix_part = f"/{prefix}" if prefix else ""
        jwks_url = f"{issuer}{prefix_part}/.well-known/jwks.json"

    _cookie_name, _refresh_cookie_name = jwt_cookie_names()

    config_params = {
        "algorithm": algorithm,
        "access_token_lifetime": timedelta(
            seconds=getattr(settings, "JWT_ACCESS_TOKEN_LIFETIME", 3600)
        ),
        "refresh_token_lifetime": timedelta(
            seconds=getattr(settings, "JWT_REFRESH_TOKEN_LIFETIME", 604800)
        ),
        "issuer": issuer,
        "audience": getattr(
            settings, "JWT_AUDIENCE", None
        ),  # None = don't verify audience
        "jwks_url": jwks_url,
        # Cookie settings - must match between set_jwt_cookies and delete_cookie
        "cookie_name": _cookie_name,
        "refresh_cookie_name": _refresh_cookie_name,
        "cookie_domain": getattr(settings, "JWT_COOKIE_DOMAIN", None),
        # Default True: a service that never declared the setting still
        # gets a TLS-only cookie. Opting out is an explicit False.
        "cookie_secure": getattr(settings, "JWT_COOKIE_SECURE", True),
        "cookie_httponly": getattr(settings, "JWT_COOKIE_HTTPONLY", True),
        "cookie_samesite": getattr(settings, "JWT_COOKIE_SAMESITE", "Lax"),
    }

    if algorithm == "RS256":
        # For RS256, prefer direct key content over file paths
        private_key = getattr(settings, "JWT_PRIVATE_KEY", None)
        public_key = getattr(settings, "JWT_PUBLIC_KEY", None)

        if private_key:
            config_params["private_key"] = private_key
        elif getattr(settings, "JWT_PRIVATE_KEY_PATH", None):
            config_params["private_key_path"] = settings.JWT_PRIVATE_KEY_PATH

        if public_key:
            config_params["public_key"] = public_key
        elif getattr(settings, "JWT_PUBLIC_KEY_PATH", None):
            config_params["public_key_path"] = settings.JWT_PUBLIC_KEY_PATH

        config_params["secret_key"] = ""  # Not used for RS256
    else:
        secret = hmac_signing_key()
        if isinstance(secret, str) and not secret.strip():
            secret = ""  # a blank key is no key
        _refuse_public_key(secret)
        config_params["secret_key"] = secret

    return JWTConfig(**config_params)


def _refuse_public_key(secret) -> None:
    """Refuse a missing or well-known HMAC key: with it anyone can mint
    superuser tokens. Only ``DEBUG`` is exempt; the prototype stage, which
    ``prodguard.verify_signing_keys`` lets start, is not."""
    from django.conf import settings
    from django.core.exceptions import ImproperlyConfigured

    from stapel_core.django.prodguard import (
        is_generated_test_suite_key,
        is_shipped_secret_key,
    )

    if getattr(settings, "DEBUG", False):
        return
    if not secret or secret.startswith("django-insecure-"):
        raise ImproperlyConfigured(
            "JWT is configured for HS256 with a missing or default secret. "
            "Set JWT_SECRET_KEY (or SECRET_KEY) to a strong value, or "
            "provide JWT_PRIVATE_KEY/JWT_PUBLIC_KEY for RS256."
        )
    refused_later = is_generated_test_suite_key(str(secret))
    if is_shipped_secret_key(str(secret)) and not refused_later:
        raise ImproperlyConfigured(
            "The key that signs JWTs is a value shipped with the framework. Set "
            "JWT_SECRET_KEY (environment, provider, or in settings)."
        )


def hmac_signing_key():
    """The shared key JWTs are signed with, or ``None`` in RS256 mode.

    ``JWT_SECRET_KEY``, else ``SECRET_KEY``. Raises on an empty
    ``SECRET_KEY`` even when ``JWT_SECRET_KEY`` is set.
    """
    from django.conf import settings

    if getattr(settings, "JWT_ALGORITHM", "HS256") == "RS256":
        return None
    return getattr(settings, "JWT_SECRET_KEY", settings.SECRET_KEY)


def jwt_cookie_names() -> tuple[str, str]:
    """``(access_cookie_name, refresh_cookie_name)`` — the ONE resolution.

    Every place that touches a JWT cookie resolves its name here: the HTTP
    middleware's extractor, ``set_jwt_cookies``, the config loader, the admin
    login view's logout branch, and — since 0.44.1 — the Channels handshake
    extractor. The names used to be re-derived with a literal default at each
    call site; five copies of ``getattr(settings, "JWT_COOKIE_NAME",
    "stapel_jwt")`` is how a deployment ends up setting one cookie and reading
    another.
    """
    from django.conf import settings

    return (
        getattr(settings, "JWT_COOKIE_NAME", "stapel_jwt"),
        getattr(settings, "JWT_REFRESH_COOKIE_NAME", "stapel_refresh_jwt"),
    )


def jwt_refresh_cookie_path() -> str:
    """The ``Path`` the refresh cookie is written and cleared at — ONE
    resolution, the way :func:`jwt_cookie_names` is for the names.

    ``JWT_REFRESH_COOKIE_PATH``, default ``"/"``.

    Why a deployment narrows it (security audit 2026-09-11, §7 item 3c): at
    ``Path=/`` the refresh token — the credential the whole session hangs on,
    and the one with a lifetime measured in days — rides every request the
    browser makes to this origin. Its one legitimate destination is the
    refresh endpoint, typically ``/auth/api/v1/token/refresh/``, and a client
    whose refresh handoff already targets that path loses nothing by saying so.

    Why the default is still ``"/"``: narrowing also stops the cookie reaching
    the two places core reads it from OTHER paths —
    :class:`~stapel_core.django.jwt.middleware.JWTAuthMiddleware`'s proactive
    refresh (any path on the auth service) and the Channels handshake's cookie
    refresh (``channels._authenticate_cookie``, the 0.44.1 fix for the tab left
    open past the access cookie's expiry, which reconnects on ``/ws/…``). Those
    are features a deployment may well be relying on, so the trade is the
    deployment's to make, out loud, in one setting.

    Migration note: a browser that already holds the cookie at ``/`` keeps it
    until it expires, and will send BOTH to the refresh endpoint. Narrow the
    path together with a rotation the deployment was going to do anyway (a new
    ``JWT_REFRESH_COOKIE_NAME``, or a logout), not silently mid-session.
    """
    from django.conf import settings

    return getattr(settings, "JWT_REFRESH_COOKIE_PATH", None) or "/"


def _get_user_model():
    """
    Lazy import of User model to avoid ImproperlyConfigured errors.

    Django's get_user_model() should only be called after apps are loaded.
    """
    from django.contrib.auth import get_user_model

    return get_user_model()


def _create_users_from_token() -> bool:
    """Whether a bearer token may create local users and rewrite their flags.

    ``True`` is consumer (shadow-copy) mode: an unknown ``user_id`` is
    materialised as a local row, and ``is_staff`` / ``is_superuser`` /
    ``is_active`` are REPLACED from the token's claims on every request. It is
    the right mode for a downstream service whose users genuinely live in the
    auth service — and it means one compromised signing key, or one
    over-broad claim, mints a local superuser.

    ``False`` is authoritative mode: the local database decides who exists and
    what they may do, and a token that names an unknown user is treated as
    stale.

    The default used to be ``True``, so a service that never thought about the
    question got the trusting mode. It is ``False`` now: consuming an external
    identity source is a design decision a service makes on purpose, and the
    setting is where it says so.
    """
    from django.conf import settings

    return bool(getattr(settings, "JWT_CREATE_USERS_FROM_TOKEN", False))


#: ``STAPEL_JWT_SHADOW_IDENTITY_CONFLICT`` values. ``keep_both`` is the
#: default and the value an unknown setting falls back to.
SHADOW_IDENTITY_CONFLICT_MODES = ("keep_both", "rekey")
SHADOW_IDENTITY_CONFLICT_DEFAULT = "keep_both"

#: Counter for every non-pk collision the token seam or the event path
#: resolves or refuses, labelled by ``mode`` and ``outcome``
#: (``fallback_username``, ``refused``, ``refused_cached``,
#: ``kept_local_value``).
SHADOW_IDENTITY_CONFLICT_METRIC = "jwt_shadow_identity_conflict_total"


def shadow_identity_conflict_mode() -> str:
    """What the token seam does when a mirrored row's INSERT collides with
    ANOTHER local id's username, email or phone.

    ``"keep_both"`` (default): never delete or modify the other row. A
    username collision creates the new row under the reserved
    ``shadow_<32 hex>`` name; any other collision is
    :class:`ShadowUserConflict` and the token authenticates nobody.

    ``"rekey"``: delete the other row and re-create it under the token's id.
    That treats a username, email or phone match as proof of identity, and
    it deletes everything that cascades from the other row.

    An unrecognised value resolves to ``"keep_both"``; the
    ``stapel_core.jwt.E003`` check names it and refuses the worker at boot.
    """
    from django.conf import settings

    value = getattr(
        settings, "STAPEL_JWT_SHADOW_IDENTITY_CONFLICT", SHADOW_IDENTITY_CONFLICT_DEFAULT
    )
    if value in SHADOW_IDENTITY_CONFLICT_MODES:
        return value
    return SHADOW_IDENTITY_CONFLICT_DEFAULT


def _count_identity_conflict(mode: str, outcome: str) -> None:
    try:
        from stapel_core.observability import metrics

        metrics.counter(
            SHADOW_IDENTITY_CONFLICT_METRIC, 1.0, {"mode": mode, "outcome": outcome},
            description=(
                "Mirrored user rows whose INSERT collided with another local "
                "id's username, email or phone."
            ),
        )
    except Exception:  # pragma: no cover — the facade already guards itself
        logger.debug("shadow identity conflict not counted", exc_info=True)


def load_user_by_uid(uid: str) -> Optional[Dict[str, Any]]:
    """
    Load fresh user data from the database by primary key.

    This is the **re-mint loader**: ``TokenManager.refresh_access_token``
    calls it so that a new access token carries what the database says now,
    not what the presented refresh token claimed when it was issued (up to
    ``JWT_REFRESH_TOKEN_LIFETIME``, 7 days by default). Every refresh path in
    the package passes it — the middleware's two, and the explicit
    ``JWTRefreshView``.

    Returning ``None`` is how a refresh is REFUSED, so this function decides
    who may still be re-credentialled. It asks
    :func:`~stapel_core.django.jwt.guard.account_refusal`, the same guard that
    authentication asks (a ban and, in consumer mode, a deactivation at the
    issuer refuse here too), and these are the cases with a history:

    * the uid is **tombstoned** — deleted at the issuer (0.41.0). This is the
      MINT half of the deletion gate; 0.40.0 only closed the authentication
      half. A consumer-mode service holds a shadow row for a user the issuer
      has since deleted, so the row is still here and the query below still
      finds it: without this check that service re-mints a fresh access token
      for a deleted account. The resulting token was refused at
      authentication, which is a check somewhere else — exactly the shape
      that stops being true after one refactor, and exactly the class
      (a second path to a guarded action that skips the choke point) that
      produced the rest of this file's history.
    * the user no longer exists — a deleted account cannot be re-minted;
    * the user is no longer active — deactivation ("close this account",
      "suspend this employee") must take effect on the next refresh, not up
      to a week later. Without this, a refresh token outlived the account it
      spoke for.

    The tombstone check is deliberately **not** gated on
    ``JWT_CREATE_USERS_FROM_TOKEN``, unlike the one in
    ``get_or_create_user_from_jwt``. Two reasons. A guard that reads a mode
    flag has a config-shaped bypass, and the misconfiguration this closes —
    ``JWT_REFRESH_ALLOWED=True`` on a consumer-mode service — happens
    precisely because settings get copied between services, so the flags
    cannot be trusted to be coherent. And the cost argument that justified
    gating the authentication check does not apply here: that one runs per
    request, this one runs per refresh, which is bounded by the access-token
    lifetime. It also adds no new failure mode when the store is unreachable:
    the refresh path already fails closed there, via the user-ban check in
    ``JWTProvider.refresh_access_token``.

    Args:
        uid: User primary key, as carried in the token's ``user_id`` claim

    Returns:
        Dictionary with fresh user data, or None if the uid is tombstoned or
        the user is missing, deactivated, or unreadable
    """
    from .guard import account_refusal, row_refusal

    refusal = account_refusal(uid, minting=True)
    if refusal:
        logger.warning("Refusing to re-mint for user %s: %s", uid, refusal)
        return None

    User = _get_user_model()
    try:
        user = User.objects.get(pk=uid)
    except User.DoesNotExist:
        logger.warning(f"User not found: {uid}")
        return None
    except Exception as e:
        logger.error(f"Error loading user by uid: {e}")
        return None

    refusal = row_refusal(user)
    if refusal:
        logger.warning("Refusing to re-mint for user %s: %s", uid, refusal)
        return None

    try:
        return serialize_user_to_jwt_data(user)
    except Exception as e:
        logger.error(f"Error loading user by uid: {e}")
        return None


def serialize_user_to_jwt_data(user) -> Dict[str, Any]:
    """
    Convert Django User model to JWT payload data.

    Args:
        user: Django User instance

    Returns:
        Dictionary with user data for JWT token
    """
    data = {
        "user_id": str(user.pk),
        "email": user.email,
        "username": user.username,
        "is_staff": user.is_staff,
        "is_superuser": user.is_superuser,
        "is_active": user.is_active,
    }

    # Add optional fields if they exist on the user model. A copy that was
    # never told whether the account is a guest does not claim that it is not.
    from stapel_core.django.users.guest import AUTH_TYPE_UNKNOWN

    if getattr(user, "auth_type", None) != AUTH_TYPE_UNKNOWN or getattr(user, "is_anonymous", False):
        if hasattr(user, "is_anonymous"):
            data["is_anonymous"] = user.is_anonymous
        if hasattr(user, "auth_type"):
            data["auth_type"] = user.auth_type
    if hasattr(user, "phone") and user.phone:
        data["phone"] = user.phone

    # Staff roles claim (admin-suite AS-2): staff/superuser tokens only.
    # Present-but-empty is authoritative ("zero roles"); absence means the
    # user model has no field (pre-AS-2) — consumers must not touch local
    # state for such tokens.
    if data["is_staff"] or data["is_superuser"]:
        roles = getattr(user, "staff_roles", None)
        if roles is not None:
            data["staff_roles"] = sorted(str(r) for r in roles)

    return data


class ShadowUserConflict(IntegrityError):
    """The mirrored user row could not be inserted, and nothing was deleted.

    NOT the first-contact race: that one is resolved in place, and the row
    under the id is re-read before any refusal, so an account whose row
    exists is never refused. This is raised when the row is still absent and
    another local id holds something the INSERT needs: an email or phone
    under a host unique index, a username whose reserved fallback is also
    taken, or (under ``rekey``, on a collision this seam cannot attribute to
    any row) a constraint it cannot reason about. Under ``keep_both`` it is
    raised ``from None`` and its message names fields, never values. It
    subclasses ``IntegrityError`` so existing handlers, retries and DLQ
    policies keep working, and it exists so the failure is not read as
    "already mirrored" by whoever sees it next.
    """


class _ShadowRowPresent(IntegrityError):
    """The row appeared before this token's INSERT was sent.

    Raised inside the INSERT's savepoint, nothing sent, so that the loser
    takes the same path a primary-key collision takes: the row is re-read and
    this token's claims are applied to it. It never leaves this module.
    """


def _token_write_alias() -> str:
    """The alias the user row is written to, and so locked and re-read on."""
    from django.contrib.auth import get_user_model
    from django.db import router

    return router.db_for_write(get_user_model())


def _lock_token_insert(User, pk, using: str) -> None:
    """Take the shadow INSERT lock for *pk* on *using*; raise when its row
    exists there."""
    from stapel_core.django.users.shadow import _shadow_row_absent_locked

    if not _shadow_row_absent_locked(User.objects, pk, using):
        raise _ShadowRowPresent(f"shadow row for {pk} is already present")


#: Who speaks through :func:`get_or_create_user_from_jwt`. A token says what was
#: true when it was issued; an event is the issuer's statement.
IDENTITY_SOURCE_TOKEN = "token"
IDENTITY_SOURCE_EVENT = "event"


def _apply_jwt_fields(user, user_data: Dict[str, Any], phone=None):
    """Apply optional JWT fields (is_anonymous, auth_type, phone) to a NEW
    row. Claims that do not say whether the account is a guest leave
    ``auth_type`` empty, not the model default."""
    from stapel_core.django.users.guest import AUTH_TYPE_UNKNOWN, stated_guest

    if stated_guest(user_data) is None:
        if hasattr(user, "auth_type"):
            user.auth_type = AUTH_TYPE_UNKNOWN
    else:
        for name, value in _guest_fields(user, user_data).items():
            if getattr(user, name) != value:
                setattr(user, name, value)
    if phone and hasattr(user, "phone"):
        user.phone = phone


def _guest_fields(user, user_data: Dict[str, Any]) -> Dict[str, Any]:
    """``is_anonymous`` and ``auth_type`` as *user_data* states them, for a
    row that is to follow it. Empty when it states neither."""
    from stapel_core.django.users.guest import (
        AUTH_TYPE_GUEST,
        AUTH_TYPE_UNKNOWN,
        stated_guest,
    )

    guest = stated_guest(user_data)
    if guest is None:
        return {}
    fields = {}
    if hasattr(user, "is_anonymous"):
        fields["is_anonymous"] = guest
    if hasattr(user, "auth_type"):
        if user_data.get("auth_type"):
            fields["auth_type"] = user_data["auth_type"]
        elif guest:
            fields["auth_type"] = AUTH_TYPE_GUEST
        elif user.auth_type == AUTH_TYPE_UNKNOWN:
            # Known now, though not how the account signs in: the default.
            fields["auth_type"] = user._meta.get_field("auth_type").get_default()
    return fields


def _sync_guest_fields(user, user_data: Dict[str, Any], source: str) -> list[str]:
    """Bring ``is_anonymous`` and ``auth_type`` of an existing row in line with
    *user_data*, as far as *source* may. Returns the changed columns.

    An event is applied as sent. A token is applied only to a copy (consumer
    mode), and there it never makes a guest of a registered account: a guest's
    token outlives the sign-up. A copy whose status is not known yet takes
    whatever comes first.
    """
    from stapel_core.django.users.guest import AUTH_TYPE_GUEST, guest_status

    fields = _guest_fields(user, user_data)
    if source == IDENTITY_SOURCE_TOKEN and fields:
        if not _create_users_from_token():
            return []
        if guest_status(user) is False and (
            fields.get("is_anonymous") or fields.get("auth_type") == AUTH_TYPE_GUEST
        ):
            return []
    changed = [name for name, value in fields.items() if getattr(user, name) != value]
    for name in changed:
        setattr(user, name, fields[name])
    return changed


def _ensure_user_in_staff_group(user) -> bool:
    """
    Add user to Staff group if not already a member.

    Args:
        user: Django User instance

    Returns:
        True if user was added, False if already member or error
    """
    try:
        from stapel_core.django.groups import add_user_to_staff_group

        return add_user_to_staff_group(user)
    except Exception as e:
        logger.warning(f"Could not add user to Staff group: {e}")
        return False


def _tombstoned(uid) -> bool:
    """Imported inside the call so tests (and callers) patch ONE name."""
    from .tombstone import is_user_tombstoned

    return is_user_tombstoned(uid)


def _deactivated(uid) -> bool:
    """Imported inside the call so tests (and callers) patch ONE name."""
    from .deactivation import is_user_deactivated

    return is_user_deactivated(uid)


@contextmanager
def shadow_rekey(uid):
    """:func:`stapel_core.django.jwt.tombstone.shadow_rekey`, imported late.

    Same reason as the two above: one name for a test to patch, and no
    import-time dependency between these two modules.
    """
    from .tombstone import shadow_rekey as _shadow_rekey

    with _shadow_rekey(uid):
        yield


def get_or_create_user_from_jwt(
    user_data: Dict[str, Any],
    reasons: list = None,
    *,
    source: str = IDENTITY_SOURCE_TOKEN,
):
    """
    Get or create the Django user a validated token speaks for.

    This is the one seam every JWT authentication path in the package shares
    — the middleware, the DRF authentication class, ``JWTAuthBackend`` and
    the channels middleware all resolve their principal through it, and all
    four already treat ``None`` as "authenticate nobody". So this is where
    the account-lifecycle gate belongs, not repeated at four call sites where
    the fifth caller written next month would forget it.

    **An inactive user is nobody.** Django's own contract is that
    ``is_active=False`` cannot authenticate (``ModelBackend`` enforces it via
    ``user_can_authenticate``), but ``django.contrib.auth.login()`` does not
    check — and the JWT paths call ``login()`` directly, having verified a
    signature rather than a password. Without this gate a closed or suspended
    account kept authenticating on every one of them until its access token
    expired on its own.

    Consumer mode learns lifecycle from the fleet-wide revocation namespace,
    NOT from the token: ``user_deactivated:<uid>`` is consulted before
    the row is read or written, and the ``is_active`` claim no longer moves the local
    row at all. It used to — replayed onto the row *before* this gate — so a
    token minted while the account was live carried ``is_active: true`` for
    the rest of its lifetime, reactivated the shadow row, and then passed the
    check it had just satisfied. Deactivation reached the issuer and nobody
    else (measured on a deployed fleet, 0.41.0). A gate a credential can
    satisfy by asserting its own conclusion is not a gate.

    The claim counts in the other direction only: a token that states the
    account is inactive is refused before any row is read, created or synced.
    An absent claim says nothing. The order is that of
    :func:`~stapel_core.django.jwt.guard.account_refusal`.

    Args:
        user_data: User data from a token that has ALREADY been validated

    Returns:
        Django User instance, or None if the user could not be resolved or
        is not active

    *reasons*, when given, is a list this function APPENDS the refusal to —
    see :func:`resolve_jwt_user`. Every existing caller passes nothing and is
    unaffected, which is the point: the four authentication paths that share
    this seam did not move.

    *source* says who speaks. ``"token"`` (the default): claims of a bearer
    token, which cannot turn a registered account into a guest, and at the
    issuer do not touch ``is_anonymous`` or ``auth_type`` at all. ``"event"``:
    a payload the issuer published; a projection handler passes it, and both
    fields are applied in either direction.
    """
    if source not in (IDENTITY_SOURCE_TOKEN, IDENTITY_SOURCE_EVENT):
        raise ValueError(f"unknown identity source {source!r}")
    if reasons is None:
        reasons = []
    return _resolve_jwt_user(user_data, reasons, source)


def resolve_jwt_user(user_data: Dict[str, Any]):
    """:func:`get_or_create_user_from_jwt`, plus the reason for a ``None``.

    Returns ``(user, None)`` or ``(None, reason)`` where *reason* is a short
    phrase naming WHICH gate answered.

    This exists because of a production hour spent on the wrong bug
    (a billing service, 2026-09-13). The DRF authentication class logged
    ``JWT Auth Failed - User creation failed`` for every ``None`` this seam
    returns — and the ``None`` in question was a guest whose account had been
    merged into the one they had just proved they owned 111 ms earlier, so
    the tombstone gate was refusing their stale cookie exactly as designed.
    Nothing had failed and nothing was being created. The reason was already
    in this module's own WARNING one line above in the log; it just never
    reached the caller that writes the ERROR, so the ERROR guessed, and the
    guess is what the on-call reads first.

    One implementation, two entry points: callers that only need the user
    keep calling :func:`get_or_create_user_from_jwt`.
    """
    reasons: list[str] = []
    user = get_or_create_user_from_jwt(user_data, reasons)
    if user is not None:
        return user, None
    return None, (reasons[0] if reasons else "user could not be resolved")


def _resolve_jwt_user(
    user_data: Dict[str, Any], reasons: list, source: str = IDENTITY_SOURCE_TOKEN
):
    """The body of the two functions above. *reasons* collects the refusal."""
    from .guard import account_refusal, row_refusal
    from .privileges import capped_by_row, current_claims, tokens_may_raise

    # The token's own claim and the fleet-wide records, BEFORE the row is
    # consulted at all: in consumer mode a missing row is the normal
    # first-contact case and a present one says whatever this service last
    # heard, so "deleted" and "deactivated" are facts carried from the issuer.
    refusal = account_refusal(claims=user_data)
    if refusal:
        logger.warning(
            "JWT authentication refused: user %s: %s",
            user_data.get("user_id"), refusal,
        )
        reasons.append(refusal)
        return None

    if source == IDENTITY_SOURCE_TOKEN:
        # Before the row: what an outdated token says about privileges must
        # reach neither the row nor this request.
        user_data = current_claims(user_data)

    user = _get_or_create_user_from_jwt(user_data, reasons, source)

    refusal = row_refusal(user) if user is not None else None
    if refusal:
        logger.warning(
            "JWT authentication refused: user %s: %s",
            user_data.get("user_id"), refusal,
        )
        reasons.append(refusal)
        return None

    # Bridge to stapel_core.access (AS-1): stamp the validated claim onto the
    # request user instance so MandateBackend's claim_roles source reads the
    # FRESH token, not a stale stored field. Transient attribute,
    # request-scoped (CLAIM_ATTR = "_stapel_staff_roles_claim").
    if user is not None and "staff_roles" in user_data:
        from stapel_core.access.sources import CLAIM_ATTR

        if source == IDENTITY_SOURCE_TOKEN and not tokens_may_raise():
            user_data = capped_by_row(user_data, user)
        setattr(
            user, CLAIM_ATTR, [str(r) for r in (user_data.get("staff_roles") or [])]
        )
    return user


def _sync_user_from_jwt(
    user, user_data: Dict[str, Any], source: str = IDENTITY_SOURCE_TOKEN
):
    """Replay the validated claims onto a user row that already exists.

    One writer for the sync, reached two ways: the ordinary second request,
    where the row was found by primary key, and the loser of a first-contact
    race, whose INSERT collided with the winner's. The second used to return
    the winner's row untouched, so the claims that request carried — a
    changed email, a staff flag, new roles — were dropped on the floor and
    only landed on whatever request came next.

    An inactive or erased row is returned as it is: nothing a token carries is
    written onto it, and the caller refuses it.
    """
    from .guard import row_refusal
    from .privileges import capped_by_row, tokens_may_raise

    if row_refusal(user):
        return user

    pk = user_data.get("user_id")

    # Staff status sync-down (admin-suite AS-2, c.3). ``changed`` lists the
    # columns this sync writes; only those are saved (see below).
    changed: list[str] = []
    create_from_jwt = _create_users_from_token()

    if source == IDENTITY_SOURCE_TOKEN and not tokens_may_raise():
        user_data = capped_by_row(user_data, user)

    if create_from_jwt:
        # Consumer (shadow-copy) mode — REPLACE from the claim (c.3):
        # auth is the source of truth for staff status. The old
        # "upgrade-only" rule is gone: it made revocation impossible (A3)
        # AND let a replayed stale token re-elevate a demoted admin. The
        # claims arrive here already limited to what the issuer's record
        # allows a token of this age (see .privileges).
        jwt_is_staff = bool(user_data.get("is_staff", False))
        jwt_is_superuser = bool(user_data.get("is_superuser", False))
        if user.is_staff != jwt_is_staff:
            user.is_staff = jwt_is_staff
            changed.append("is_staff")
        if user.is_superuser != jwt_is_superuser:
            user.is_superuser = jwt_is_superuser
            changed.append("is_superuser")
        # Roles: REPLACE only when the claim is present. Absence =
        # pre-AS-2 token = no information: never grant and never revoke
        # from silence (no downgrade AND no upgrade by an old token).
        if "staff_roles" in user_data and hasattr(user, "staff_roles"):
            claim_roles = [str(r) for r in (user_data.get("staff_roles") or [])]
            if list(user.staff_roles or []) != claim_roles:
                user.staff_roles = claim_roles
                changed.append("staff_roles")
        # Account lifecycle is NOT synced from the claim, in either
        # direction (0.43.0). A token carries the lifecycle state of the
        # moment it was minted and asserts it for the rest of its life,
        # so letting it write `is_active` let it reactivate a row and
        # then pass the gate that reads that row. Fleet-wide lifecycle
        # travels in the revocation namespace (`user_deactivated:<uid>`,
        # checked above); what is left in this column is whatever THIS
        # service decided locally, which a bearer token may not overrule.
    # else: authoritative-user-store mode (auth service / monolith with
    # stapel-auth): the local DB is canonical, a token must never write
    # staff attributes OR account lifecycle back into it. (This fixes the
    # pre-AS-2 hole where a stale staff token replayed at the auth service
    # re-elevated a demoted admin via upgrade-only, and audit GDPR-01,
    # where a token issued before account closure — which carries
    # is_active=true for the rest of its lifetime — wrote that value back
    # and undid the closure. Closure and reactivation belong to the
    # lifecycle service, never to a bearer token.)

    # Email: replace only when the claim carries one. Writing the absent
    # case through nulled the column on every request that presented a
    # token without it.
    jwt_email = user_data.get("email")
    if jwt_email and user.email != jwt_email:
        user.email = jwt_email
        changed.append("email")

    changed += _sync_guest_fields(user, user_data, source)
    jwt_phone = user_data.get("phone") or None
    if jwt_phone and hasattr(user, "phone"):
        # Compared in the form the model stores, so an unchanged number
        # sent un-normalised is not rewritten on every request.
        normalize = getattr(type(user), "normalize_phone", None)
        if callable(normalize):
            jwt_phone = normalize(jwt_phone)
        if user.phone != jwt_phone:
            user.phone = jwt_phone
            changed.append("phone")

    columns = _with_auto_now(user, changed)
    if columns:
        # Only the columns this sync changed: the instance was read at the
        # start of the request, and a full-row save would write its stale
        # copy of every other column over whatever was written since (a
        # merge by rekey_shadow_user, an admin edit). In a savepoint: an
        # email or phone another local row holds under a host unique index
        # must not poison the caller's transaction.
        try:
            with transaction.atomic():
                user.save(update_fields=columns)
        except IntegrityError:
            _sync_keeping_local_identity(user, user_data, changed)
        except DatabaseError:
            # A value the column cannot hold (an over-long phone or email):
            # the privilege claims still land, alone, and the token is
            # refused as before.
            _write_privileges_alone(user, changed)
            raise
        else:
            logger.info(f"Updated user from JWT: {pk}")

    # Auto-add staff users to Staff group
    if user.is_staff and not user.is_superuser:
        _ensure_user_in_staff_group(user)

    return user


#: Columns a sync may fail to write because another row holds the value.
_SYNC_IDENTITY_COLUMNS = ("email", "phone")


#: Claims a sync writes alone when the identity columns cannot be written.
_SYNC_PRIVILEGE_COLUMNS = ("is_staff", "is_superuser", "staff_roles")


def _concrete_columns(user, names) -> list[str]:
    """*names* that are concrete columns of the user model: a host model may
    expose ``staff_roles`` or ``phone`` as a property, which ``update_fields``
    refuses and a full save never wrote either."""
    concrete = {f.name for f in user._meta.concrete_fields if not f.primary_key}
    return [n for n in dict.fromkeys(names) if n in concrete]


def _with_auto_now(user, columns) -> list[str]:
    """The concrete *columns* plus the model's ``auto_now`` columns
    (``updated_at``), which ``update_fields`` would otherwise leave
    untouched; empty when no concrete column changed."""
    columns = _concrete_columns(user, columns)
    if not columns:
        return []
    auto = [
        f.name for f in user._meta.concrete_fields
        if getattr(f, "auto_now", False) and f.name not in columns
    ]
    return columns + auto


def _write_privileges_alone(user, changed) -> dict:
    """Write the privilege claims this sync changed, and nothing else: a
    demotion lands even when the identity columns cannot be written."""
    privileges = {
        name: getattr(user, name)
        for name in _concrete_columns(user, _SYNC_PRIVILEGE_COLUMNS)
        if name in changed
    }
    if privileges:
        with transaction.atomic():
            type(user)._base_manager.filter(pk=user.pk).update(**privileges)
    return privileges


def _sync_keeping_local_identity(user, user_data: Dict[str, Any], changed=()) -> None:
    """A sync collided on a value another local row holds.

    The row keeps its stored email and phone, every other claim (staff flags
    and roles above all) is still written, the other row is never touched,
    and the request authenticates. One WARNING per id per
    ``shadow_refusal_ttl()`` seconds names the fields and the holder's id.
    """
    from django.core.cache import cache

    from stapel_core.django.users.shadow import (
        _holders,
        service_discriminator,
        shadow_refusal_ttl,
    )

    User = type(user)
    columns = [c for c in _SYNC_IDENTITY_COLUMNS if hasattr(user, c)]
    wanted = {c: getattr(user, c) for c in columns}
    held = _holders(User, user.pk, wanted)
    stored = User._base_manager.filter(pk=user.pk).values(*columns).first() or {}
    kept = [c for c in columns if c in held] if held else columns
    for column in kept:
        setattr(user, column, stored.get(column))
    remaining = [c for c in changed if c not in kept]
    columns = _with_auto_now(user, remaining)
    try:
        if columns:
            with transaction.atomic():
                user.save(update_fields=columns)
    except IntegrityError:
        # Still colliding on something unattributed: write the privilege
        # claims this sync changed, alone (a demotion must land), and keep
        # every stored value.
        privileges = _write_privileges_alone(user, changed)
        user.refresh_from_db()
        for name, value in privileges.items():
            setattr(user, name, value)
    except DatabaseError:
        _write_privileges_alone(user, changed)
        raise
    mode = shadow_identity_conflict_mode()
    _count_identity_conflict(mode, "kept_local_value")
    try:
        first = cache.add(
            f"stapel:shadow_sync_conflict:{service_discriminator()}:{user.pk}", 1,
            shadow_refusal_ttl(),
        )
    except Exception:  # noqa: BLE001 — logging is the fallback
        first = True
    if first:
        logger.warning(
            "shadow_identity_conflict user_id=%s mode=%s held_by_another=%s "
            "other_id=%s outcome=kept_local_value path=sync",
            user.pk,
            mode,
            ",".join(held) or "unknown",
            ",".join(sorted(set(held.values()))) or "unknown",
        )


def _refuse_unless_present(
    User, pk, user_data, held, *, mode, reserved_holder=None,
    source=IDENTITY_SOURCE_TOKEN,
):
    """Refuse the token, unless its row exists by now.

    The row is re-read first: a concurrent writer (an event handler, a
    second request) may have inserted it under the reserved name while this
    request decided. That row is the account, so it is synced and returned
    like any primary-key hit. Otherwise the refusal is logged once at ERROR
    (field names and the holder's id, never values), counted, remembered for
    ``shadow_refusal_ttl()`` seconds, and raised without the database's text.
    """
    from stapel_core.django.users.shadow import remember_shadow_refusal

    raced = User.objects.filter(pk=pk).first()
    if raced is not None:
        return _sync_user_from_jwt(raced, user_data, source)
    fields = list(held) + (["fallback username"] if reserved_holder is not None else [])
    other_ids = sorted(set(held.values()))
    logger.error(
        "shadow_identity_conflict user_id=%s mode=%s held_by_another=%s "
        "other_id=%s outcome=refused path=token "
        "hint=\"if both ids are one person: manage.py rekey_shadow_user "
        "<other_id> %s\"",
        pk,
        mode,
        ",".join(fields) or "none",
        ",".join(other_ids) or "unknown",
        pk,
    )
    _count_identity_conflict(mode, "refused")
    holders = dict(held)
    if reserved_holder is not None:
        from stapel_core.django.users.shadow import RESERVED_HOLDER

        holders[RESERVED_HOLDER] = str(reserved_holder)
    remember_shadow_refusal("token", pk, holders)
    conflict = ShadowUserConflict(
        f"shadow row for {pk} not inserted: "
        f"{', '.join(fields) or 'a constraint'} held by another account"
    )
    conflict.logged = True
    raise conflict from None


def _finish_token_row(user, user_data: Dict[str, Any], phone) -> None:
    """The claims ``create_user`` does not take, and the unusable password."""
    _apply_jwt_fields(user, user_data, phone)
    if "staff_roles" in user_data and hasattr(user, "staff_roles"):
        user.staff_roles = [str(r) for r in (user_data.get("staff_roles") or [])]
    # Set unusable password since auth is handled by auth service
    user.set_unusable_password()
    user.save()


def _insert_token_row(User, pk, user_data, *, email, username, phone):
    """INSERT the row with every claim in ONE savepoint, so a collision on
    any column (a phone under a host unique index included) leaves nothing
    behind and is seen by the conflict handler."""
    alias = _token_write_alias()
    with transaction.atomic(using=alias):
        _lock_token_insert(User, pk, alias)
        user = User.objects.create_user(
            pk=pk,
            email=email,
            username=username,
            is_staff=user_data.get("is_staff", False),
            is_superuser=user_data.get("is_superuser", False),
            is_active=user_data.get("is_active", True),
        )
        _finish_token_row(user, user_data, phone)
    return user


def _keep_both_on_identity_collision(
    User, pk, user_data, collision, *, email, username, phone,
    source=IDENTITY_SOURCE_TOKEN,
):
    """``keep_both``: the other row is never deleted or modified.

    A username is a label, so a username collision (compared after the same
    NFKC normalisation the INSERT applies) creates this account under the
    reserved ``shadow_<32 hex>`` name. Usernames are not synced, so the next
    request is a plain primary-key hit. An email or phone collision, or a
    reserved name another id holds, refuses the token (see
    :func:`_refuse_unless_present`). The row under the token's id is re-read
    before any refusal, so an account whose row exists is never refused.
    """
    from stapel_core.django.users.shadow import (
        _holders,
        _reserved_holder,
        shadow_reserved_username,
    )

    identity = {"username": username, "email": email, "phone": phone}
    held = _holders(User, pk, identity, User.objects)
    if "username" not in held:
        return _refuse_unless_present(
            User, pk, user_data, held, mode="keep_both", source=source
        )

    fallback = shadow_reserved_username(pk)
    reserved_holder = _reserved_holder(User.objects, pk, fallback)
    if reserved_holder is not None:
        return _refuse_unless_present(
            User, pk, user_data, held, mode="keep_both",
            reserved_holder=reserved_holder, source=source,
        )

    try:
        user = _insert_token_row(
            User, pk, user_data, email=email, username=fallback, phone=phone
        )
    except IntegrityError:
        held = _holders(User, pk, identity, User.objects)
        return _refuse_unless_present(
            User, pk, user_data, held, mode="keep_both", source=source
        )

    logger.warning(
        "shadow_identity_conflict user_id=%s mode=keep_both "
        "held_by_another=%s other_id=%s outcome=fallback_username username=%s "
        "path=token hint=\"if both ids are one person: manage.py "
        "rekey_shadow_user %s %s --merge-into-existing\"",
        pk,
        ",".join(held),
        ",".join(sorted(set(held.values()))),
        fallback,
        held["username"],
        pk,
    )
    _count_identity_conflict("keep_both", "fallback_username")
    if user.is_staff and not user.is_superuser:
        _ensure_user_in_staff_group(user)
    return user


#: Non-pk collision handlers by mode. ``rekey`` is the inline legacy path in
#: :func:`_get_or_create_user_from_jwt`; a new mode adds an entry here.
_IDENTITY_CONFLICT_HANDLERS = {"keep_both": _keep_both_on_identity_collision}


def _get_or_create_user_from_jwt(
    user_data: Dict[str, Any],
    reasons: list = None,
    source: str = IDENTITY_SOURCE_TOKEN,
):
    """Core get-or-create logic for :func:`get_or_create_user_from_jwt`.

    The public wrapper stamps the transient ``staff_roles`` claim
    (CLAIM_ATTR) onto whatever user this returns. *reasons* is the refusal
    collector threaded down from :func:`resolve_jwt_user`; it is optional so
    that this function keeps its old one-argument signature for any caller
    that already had it.
    """
    if reasons is None:
        reasons = []
    User = _get_user_model()
    pk = user_data.get("user_id")
    if not pk:
        logger.error("No id in JWT data")
        reasons.append("the token carries no user_id")
        return None

    try:
        # Try to get existing user by PK
        user = User.objects.get(pk=pk)

        return _sync_user_from_jwt(user, user_data, source)

    except User.DoesNotExist:
        # Check if we should create users from JWT
        # Auth service should NOT create users - if user_id not found, JWT is stale
        # Other services should create users to sync from auth service
        create_from_jwt = _create_users_from_token()

        if not create_from_jwt:
            # Auth service mode: reject stale JWT, user must re-login
            logger.warning(
                f"User {pk} not found and JWT_CREATE_USERS_FROM_TOKEN=False. JWT is stale."
            )
            reasons.append(
                "unknown user and JWT_CREATE_USERS_FROM_TOKEN is off (stale token)"
            )
            return None

        # Microservice mode: create user from JWT
        if source == IDENTITY_SOURCE_TOKEN:
            from .privileges import capped_by_row, tokens_may_raise

            if not tokens_may_raise():
                user_data = capped_by_row(user_data)
        try:
            username = user_data.get("username")
            email = user_data.get("email")

            # Normalize empty strings to None to avoid unique constraint issues
            # Empty strings violate unique constraints, but NULLs are allowed
            if email == "":
                email = None

            phone = user_data.get("phone")
            if phone == "":
                phone = None
            elif phone:
                # Normalize phone to E.164
                try:
                    import phonenumbers

                    parsed = phonenumbers.parse(phone, None)
                    if phonenumbers.is_valid_number(parsed):
                        phone = phonenumbers.format_number(
                            parsed, phonenumbers.PhoneNumberFormat.E164
                        )
                except Exception:
                    pass

            # Ensure username is never None - generate if needed
            if not username:
                import uuid

                username = f"user_{uuid.uuid4().hex[:8]}"

            # ── Create FIRST, repair only on a collision (0.60.1) ───────
            #
            # The order used to be the other way round: look for a row under
            # an alternate unique key (phone / email / username), and only
            # create if none was found. That lookup exists for one narrow
            # case — a service database restored from before the person's
            # issuer id changed, where the same human has a different local
            # primary key — and its repair is destructive: delete the row,
            # create it again under the id the token names.
            #
            # First contact is the COMMON case, and two of them race
            # constantly: the composer fires GET and POST analysis in one
            # tick, the photo step two parallel uploads. Both read
            # DoesNotExist, one creates the row, and the other then found
            # that brand-new row by email and ran the repair on it. So the
            # destructive path — written for a restored database — was being
            # driven by ordinary concurrency, on a row that was correct.
            #
            # Creating first inverts that: the loser of the race collides on
            # the primary key, re-reads it, and returns the winner's row. The
            # repair is reached only by a collision that is NOT on the issuer
            # id, which is exactly the restored-database case it was written
            # for.
            #
            # Every mode but "rekey" inserts the row with all of its claims
            # in one savepoint, so a collision on any column is seen here
            # and nothing is left behind; "rekey" keeps its original order.
            mode = shadow_identity_conflict_mode()
            legacy = mode == "rekey"
            reserved_owner = None
            if not legacy:
                from stapel_core.django.users.shadow import (
                    _normalized_username,
                    foreign_reserved_name,
                    shadow_refusal_cached,
                    shadow_reserved_username,
                )

                # Another id's reserved name is that id's, whether or not
                # its row exists here yet: treated as a held username.
                reserved_owner = foreign_reserved_name(
                    _normalized_username(User, username), pk
                )
                if reserved_owner is not None:
                    username = shadow_reserved_username(pk)
                identity = {"username": username, "email": email, "phone": phone}
                if shadow_refusal_cached("token", pk, identity):
                    _count_identity_conflict(mode, "refused_cached")
                    logger.debug("shadow row for %s refused from memory", pk)
                    reasons.append("shadow row creation failed (ShadowUserConflict)")
                    return None
            collision = None
            user = None
            alias = _token_write_alias()
            try:
                if legacy:
                    with transaction.atomic(using=alias):
                        _lock_token_insert(User, pk, alias)
                        user = User.objects.create_user(
                            pk=pk,
                            email=email,
                            username=username,
                            is_staff=user_data.get("is_staff", False),
                            is_superuser=user_data.get("is_superuser", False),
                            is_active=user_data.get("is_active", True),
                        )
                else:
                    user = _insert_token_row(
                        User, pk, user_data, email=email, username=username,
                        phone=phone,
                    )
            except IntegrityError as exc:
                collision = exc

            if collision is not None:
                # ── The first-contact race, resolved in place (0.84.0) ────
                #
                # Two services (or two requests of one service) see the same
                # new account's first token in the same tick, both read
                # DoesNotExist, both INSERT, and one loses on `users_pkey`.
                # Measured on a client fleet's production database: 48 losses
                # between 2026-09-13 and 2026-09-17, ~10/day and rising with
                # signups.
                #
                # Losing is EXPECTED, so it is not an error path: the loser
                # re-reads the winner's row and collapses into the ordinary
                # second-request case. One re-read, no loop — if the row is
                # gone again the fall-through below decides, and nothing
                # calls back into the create.
                #
                # It syncs rather than returning the row untouched, because
                # the loser is holding a validated token that may say more
                # than the winner's did (a changed email, a staff flag, roles
                # the winner's payload had no business carrying — an EVENT
                # payload never carries privileges, see
                # stapel_core.django.users.shadow). Returning the winner's
                # row raw dropped those claims for that whole request.
                raced = User.objects.db_manager(alias).filter(pk=pk).first()
                if raced is not None:
                    logger.info(
                        "Shadow row for %s was created concurrently; "
                        "applying this token's claims to it",
                        pk,
                    )
                    return _sync_user_from_jwt(raced, user_data, source)

                # The collision was on an alternate unique key: another local
                # id holds this token's username, email or phone. Every mode
                # but "rekey" has a handler; "rekey" continues below.
                handler = _IDENTITY_CONFLICT_HANDLERS.get(mode)
                if handler is not None:
                    return handler(
                        User, pk, user_data, collision,
                        email=email, username=username, phone=phone,
                        source=source,
                    )

                existing_user = None
                if phone:
                    existing_user = User.objects.filter(phone=phone).first()
                if not existing_user and email:
                    existing_user = User.objects.filter(email=email).first()
                if not existing_user and username:
                    existing_user = User.objects.filter(username=username).first()
                if existing_user is None:
                    # Nothing to re-key and nothing to return — the constraint
                    # that fired is not one this function can reason about.
                    # Named, so that it is never read as "already mirrored".
                    logger.error(
                        "Shadow row for %s could not be inserted and no row "
                        "matches its phone/email/username: %s",
                        pk,
                        collision,
                    )
                    raise ShadowUserConflict(str(collision)) from collision

                # ── Compared as TEXT, and this is the other half of it ────
                # `pk` arrives as a `str` off the JWT claim; `existing_user.pk`
                # is whatever the model's field returns, which for a UUID
                # primary key is a `uuid.UUID`. `UUID(x) != str(x)` is True in
                # Python, so the SAME id compared unequal and the re-key ran on
                # a row that needed no re-keying: it DELETED the user and
                # created them again.
                #
                # That delete is not recoverable, because deletion is a fact
                # the fleet publishes: `tombstone.py`'s `post_delete` receiver
                # writes `user_deleted:<uid>` into the shared revocation
                # namespace, and `get_or_create_user_from_jwt` consults it
                # before any claim — in EVERY service, not only this one. So a
                # brand-new seller was tombstoned fleet-wide by the very code
                # that mirrors them in, and every service answered 401
                # ("Authentication credentials were not provided") for the rest
                # of the account's life while their cookie stayed perfectly
                # valid. Measured on a client fleet's stand, 2026-09-04:
                # 8 accounts burned in 24 h, every one logging "updating PK
                # from X to X" with the two ids identical.
                old_pk = existing_user.pk
                if str(old_pk) == str(pk):
                    return existing_user

                logger.info(
                    f"Found existing user by email/phone/username, "
                    f"re-keying PK from {old_pk} to {pk}"
                )
                # Atomic delete+create. `shadow_rekey` keeps the delete from
                # writing a fleet-wide deletion tombstone: this row is being
                # re-keyed, and the account at the issuer is alive — it is the
                # account being re-created in the next statement.
                with transaction.atomic(using=alias), shadow_rekey(old_pk):
                    _lock_token_insert(User, pk, alias)
                    User.objects.filter(pk=old_pk).delete()
                    user = User.objects.create_user(
                        pk=pk,
                        email=email,
                        username=username,
                        is_staff=user_data.get("is_staff", False),
                        is_superuser=user_data.get("is_superuser", False),
                        is_active=user_data.get("is_active", True),
                    )
                _apply_jwt_fields(user, user_data, phone)
                if "staff_roles" in user_data and hasattr(user, "staff_roles"):
                    user.staff_roles = [
                        str(r) for r in (user_data.get("staff_roles") or [])
                    ]
                user.set_unusable_password()
                user.save()
                logger.info(f"Re-created user with new PK: {pk}")
                return user

            if legacy:
                _finish_token_row(user, user_data, phone)
            elif reserved_owner is not None:
                from stapel_core.django.users.shadow import _log_foreign_reserved

                _log_foreign_reserved(pk, reserved_owner, user.username, "token")

            # Auto-add staff users to Staff group
            if user.is_staff and not user.is_superuser:
                _ensure_user_in_staff_group(user)

            return user
        except Exception as e:
            if not getattr(e, "logged", False):
                logger.error(f"Error creating user: {e}", exc_info=True)
            reasons.append(f"shadow row creation failed ({type(e).__name__})")
            return None
    except Exception as e:
        logger.error(f"Error getting/creating user: {e}", exc_info=True)
        reasons.append(f"user store unreadable ({type(e).__name__})")
        return None


def _bearer_header_token(request) -> Optional[str]:
    """The token of a ``Bearer`` Authorization header, or ``None``."""
    auth_header = request.headers.get("authorization", "")
    return auth_header[7:] if auth_header.startswith("Bearer ") else None


def extract_jwt_from_request(request) -> tuple[Optional[str], Optional[str]]:
    """
    Extract JWT tokens from Django request.

    Checks both cookies and Authorization header.

    Args:
        request: Django HttpRequest instance

    Returns:
        Tuple of (access_token, refresh_token)
    """
    cookie_name, refresh_cookie_name = jwt_cookie_names()

    # Try to get from cookies first
    access_token = request.COOKIES.get(cookie_name)
    refresh_token = request.COOKIES.get(refresh_cookie_name)

    # Fallback to Authorization header for access token
    if not access_token:
        bearer = _bearer_header_token(request)
        if bearer is not None:
            access_token = bearer

    return access_token, refresh_token


def withhold_token_cookies(request) -> None:
    """Send no renewed access cookie with the response to *request*.

    :class:`~stapel_core.django.jwt.middleware.JWTAuthMiddleware` may renew the
    access token while it authenticates a request and attaches the new cookie to
    the response. A view whose answer must not carry it (a refusal, a logout)
    calls this. Cookies the view sets itself, and the middleware's removal of
    cookies that admit nobody, are not affected.

    Takes a Django or a DRF request. The flag behind it is the attribute
    ``_jwt_skip_cookie_update`` of the Django request; code that sets the
    attribute directly keeps working.
    """
    getattr(request, "_request", request)._jwt_skip_cookie_update = True


def set_jwt_cookies(response, access_token: str, refresh_token: Optional[str] = None):
    """
    Set JWT tokens as HTTP-only cookies on response.

    Args:
        response: Django HttpResponse instance
        access_token: JWT access token
        refresh_token: Optional JWT refresh token
    """
    from django.conf import settings

    # Get settings or use defaults
    cookie_name, refresh_cookie_name = jwt_cookie_names()
    cookie_domain = getattr(settings, "JWT_COOKIE_DOMAIN", None)
    # Default True, matching get_jwt_config: absent setting means TLS-only.
    cookie_secure = getattr(settings, "JWT_COOKIE_SECURE", True)
    cookie_httponly = getattr(settings, "JWT_COOKIE_HTTPONLY", True)
    cookie_samesite = getattr(settings, "JWT_COOKIE_SAMESITE", "Lax")
    access_token_lifetime = getattr(settings, "JWT_ACCESS_TOKEN_LIFETIME", 3600)
    refresh_token_lifetime = getattr(settings, "JWT_REFRESH_TOKEN_LIFETIME", 604800)

    # Set access token cookie
    response.set_cookie(
        cookie_name,
        access_token,
        max_age=access_token_lifetime,
        domain=cookie_domain,
        path="/",
        secure=cookie_secure,
        httponly=cookie_httponly,
        samesite=cookie_samesite,
    )

    # Set refresh token cookie if provided. Its Path is the deployment's
    # decision (jwt_refresh_cookie_path); the access cookie's never is —
    # it authenticates every call and must reach every path.
    if refresh_token:
        response.set_cookie(
            refresh_cookie_name,
            refresh_token,
            max_age=refresh_token_lifetime,
            domain=cookie_domain,
            path=jwt_refresh_cookie_path(),
            secure=cookie_secure,
            httponly=cookie_httponly,
            samesite=cookie_samesite,
        )


def setup_centralized_admin_login(admin_site, auth_service_prefix: str = "auth"):
    """
    Configure Django admin to redirect login to centralized auth service.

    This function monkey-patches the admin site's login method to redirect
    unauthenticated users to the centralized auth service instead of showing
    a local login page.

    Args:
        admin_site: Django AdminSite instance (usually django.contrib.admin.site)
        auth_service_prefix: URL prefix for auth service (default: 'auth')

    Example:
        from django.contrib import admin
        from stapel_core.django.jwt.utils import setup_centralized_admin_login

        # In urls.py, before defining urlpatterns
        setup_centralized_admin_login(admin.site, auth_service_prefix='auth')
    """
    from urllib.parse import urlencode

    from django.conf import settings
    from django.shortcuts import redirect
    from django.urls import get_script_prefix

    from stapel_core.django.redirects import safe_redirect_path

    # Get current service URL prefix
    url_prefix = getattr(settings, "URL_PREFIX", "")

    def custom_admin_login(request, extra_context=None):
        """Redirect to centralized auth service for login."""
        # Get the page the user was trying to access
        # If 'next' names a page of this deployment, use it; otherwise default
        # to current service admin
        # (script-prefix aware — survives sub-path deployments).
        root = get_script_prefix()
        next_url = safe_redirect_path(
            request.GET.get("next"),
            default=f"{root}{url_prefix}admin/",
            request=request,
        )

        # Build login URL with next parameter
        login_url = f"{root}{auth_service_prefix}/admin/login/"
        if next_url != login_url:
            login_url = f"{login_url}?{urlencode({'next': next_url})}"

        return redirect(login_url)

    # Monkey-patch the admin site login method
    admin_site.login = custom_admin_login


def get_admin_logout_urlpattern(
    url_prefix: str = "", auth_service_prefix: str = "auth"
):
    """
    Get URL pattern for JWT-based admin logout.

    This returns a URL pattern that MUST be added BEFORE admin.site.urls
    to properly override Django's default logout.

    Args:
        url_prefix: URL prefix for current service (e.g., 'translate/')
        auth_service_prefix: URL prefix for auth service (default: 'auth')

    Returns:
        URL pattern for admin logout

    Example:
        from stapel_core.django.jwt.utils import get_admin_logout_urlpattern

        urlpatterns = [
            # Logout MUST be before admin.site.urls
            get_admin_logout_urlpattern(url_prefix, 'auth'),
            path(f'{url_prefix}admin/', admin.site.urls),
        ]
    """
    from django.conf import settings
    from django.shortcuts import redirect
    from django.urls import get_script_prefix, path

    from stapel_core.django.jwt.views import JWTLogoutView

    class AdminJWTLogoutView(JWTLogoutView):
        """Logout view that redirects to auth service login page."""

        def _do_logout_and_redirect(self, request):
            """Perform logout and return redirect with cleared cookies."""
            request._jwt_skip_cookie_update = True
            answer = super().post(request)
            if answer.status_code == 403:  # no origin proof: nothing changed
                return answer

            redirect_response = redirect(
                f"{get_script_prefix()}{auth_service_prefix}/admin/login/"
            )

            cookie_name, refresh_cookie_name = jwt_cookie_names()
            cookie_domain = getattr(settings, "JWT_COOKIE_DOMAIN", None)
            cookie_samesite = getattr(settings, "JWT_COOKIE_SAMESITE", "Lax")

            redirect_response.delete_cookie(
                cookie_name, path="/", domain=cookie_domain, samesite=cookie_samesite
            )
            redirect_response.delete_cookie(
                refresh_cookie_name,
                path=jwt_refresh_cookie_path(),
                domain=cookie_domain,
                samesite=cookie_samesite,
            )
            return redirect_response

        def post(self, request):
            return self._do_logout_and_redirect(request)

        def get(self, request):
            return self._do_logout_and_redirect(request)

    return path(
        f"{url_prefix}admin/logout/", AdminJWTLogoutView.as_view(), name="admin-logout"
    )


def reset_sequences_for_models(*models):
    """
    Reset PostgreSQL sequences for specified models.

    Call this after bulk operations that insert data with explicit IDs
    (fixtures, imports, migrations) to ensure sequences are in sync.

    Args:
        *models: Django model classes to reset sequences for.
                 If no models provided, resets all models in the project.

    Example:
        from categories.models import Feature, Category
        from stapel_core.django.jwt.utils import reset_sequences_for_models

        # After bulk import
        Feature.objects.bulk_create(features_with_ids)
        reset_sequences_for_models(Feature)

        # Or reset multiple models
        reset_sequences_for_models(Feature, Category)

        # Or reset all models (slower, use sparingly)
        reset_sequences_for_models()
    """
    from django.db import connection

    from django.apps import apps

    if models:
        model_list = models
    else:
        model_list = apps.get_models()

    for model in model_list:
        pk_field = model._meta.pk
        if pk_field is None:
            continue

        field_type = type(pk_field).__name__
        if field_type not in ("AutoField", "BigAutoField"):
            continue

        table_name = model._meta.db_table
        pk_column = pk_field.column
        sequence_name = f"{table_name}_{pk_column}_seq"

        try:
            with connection.cursor() as cursor:
                # Get max ID
                cursor.execute(f'SELECT MAX("{pk_column}") FROM "{table_name}"')
                row = cursor.fetchone()
                max_id = row[0] if row else 0

                if max_id is None:
                    max_id = 0

                # Get current sequence value
                cursor.execute(f'SELECT last_value FROM "{sequence_name}"')
                row = cursor.fetchone()
                current_val = row[0] if row else 0

                # Reset if needed
                if current_val < max_id:
                    cursor.execute(
                        f"SELECT setval('\"{sequence_name}\"', %s)", [max_id]
                    )
                    logger.info(
                        f"Reset sequence {sequence_name}: {current_val} -> {max_id}"
                    )
        except Exception as e:
            logger.warning(f"Could not reset sequence for {table_name}: {e}")
