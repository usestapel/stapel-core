"""
Unified JWT Provider for all Stapel services.

This module provides a SINGLE source of truth for JWT operations.
All other code should use this module instead of creating JWTConfig/TokenManager directly.

Usage:
    from stapel_core.django.jwt.provider import jwt_provider

    # Create tokens
    access, refresh = jwt_provider.create_tokens(user)

    # Validate token
    payload = jwt_provider.validate_token(token)

    # Get raw handler/manager if needed
    handler = jwt_provider.handler
    manager = jwt_provider.manager
"""

import logging
import threading
from typing import Optional, Tuple, Dict, Any

logger = logging.getLogger(__name__)


#: Session authorities consulted before an access token is minted from a
#: refresh token. See :func:`register_refresh_check`.
_refresh_checks: list = []


def register_refresh_check(check) -> None:
    """Let the service that owns sessions veto a mint-from-refresh.

    ``check(payload) -> bool`` receives the VERIFIED refresh token's claims
    and answers whether that token is still honoured (its session is live
    and the jti is its current one). Without it, core minted access tokens
    from any validly signed, non-blacklisted refresh token — including one
    whose session the refresh endpoint already refused (superseded by a
    rotation, or revoked). The two answers disagreed, and a browser holding
    such a token stayed half signed in for days. Idempotent.
    """
    if check not in _refresh_checks:
        _refresh_checks.append(check)


def unregister_refresh_check(check) -> None:
    """Remove a check registered with :func:`register_refresh_check`."""
    if check in _refresh_checks:
        _refresh_checks.remove(check)


#: Session authorities told about every access token minted from a refresh
#: token. See :func:`register_access_observer`.
_access_observers: list = []


def register_access_observer(observer) -> None:
    """Let the service that owns sessions record what a refresh minted.

    ``observer(refresh_payload, access_token)`` runs after
    :meth:`JWTProvider.refresh_access_token` minted ``access_token`` from the
    VERIFIED refresh token whose claims are ``refresh_payload`` — on every
    path that mints that way (the middleware's expired-token and proactive
    refresh, the channels re-auth, core's refresh view). A session authority
    records the access jti on the refresh token's session, so revoking that
    session can revoke the access token too; without this a token minted
    here was unknown to the session and outlived a per-device revoke until it
    expired. An observer that raises withholds the token (the call returns
    ``None``): an access token its session could not record is one that
    revocation could not reach. Idempotent.
    """
    if observer not in _access_observers:
        _access_observers.append(observer)


def unregister_access_observer(observer) -> None:
    """Remove an observer registered with :func:`register_access_observer`."""
    if observer in _access_observers:
        _access_observers.remove(observer)


class _LoaderDefault:
    """Sentinel: "caller said nothing", which is NOT the same as "caller said None".

    ``None`` has to keep meaning "re-mint from the token's own claims" — it is
    the documented framework-free behaviour of ``TokenManager`` and the only
    way to ask for it deliberately. So the django-layer default cannot be
    ``None``; it needs a third value that means "you did not choose, so you
    get the safe one".
    """

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<load_user_by_uid (default)>"


_LOADER_DEFAULT = _LoaderDefault()


class JWTProvider:
    """
    Singleton-style JWT provider that lazily initializes JWT components.

    All JWT operations should go through this class to ensure consistency.
    """

    _instance = None
    _init_lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def _ensure_initialized(self):
        """Lazy initialization to avoid import-time Django settings access.

        Uses double-checked locking so two concurrent first-request threads
        don't each build their own handler/manager (cf. bus/router.get_bus).
        """
        if self._initialized:
            return

        with self._init_lock:
            if self._initialized:
                return

            from .utils import load_jwt_config_from_settings
            from stapel_core.core.token_manager import TokenManager
            from stapel_core.core.jwt_handler import JWTHandler

            self._config = load_jwt_config_from_settings()
            self._blacklist = self._init_blacklist()
            self._handler = JWTHandler(self._config)
            self._manager = TokenManager(self._config, blacklist=self._blacklist)
            self._initialized = True

            logger.info(
                f"JWTProvider initialized: algorithm={self._config.algorithm}, "
                f"can_sign={self._config.can_sign()}, can_verify={self._config.can_verify()}"
            )

    def _init_blacklist(self):
        """Initialize token blacklist.

        TokenBlacklist is backed by Django's cache framework (LocMem in tests,
        Redis in production via django-redis) — no raw Redis client is needed.
        """
        from stapel_core.core.token_blacklist import TokenBlacklist
        try:
            return TokenBlacklist()
        except Exception as e:
            logger.warning(f"Could not initialize token blacklist: {e}")
            return TokenBlacklist()

    @property
    def config(self):
        """Get JWT configuration."""
        self._ensure_initialized()
        return self._config

    @property
    def handler(self):
        """Get JWTHandler instance."""
        self._ensure_initialized()
        return self._handler

    @property
    def manager(self):
        """Get TokenManager instance."""
        self._ensure_initialized()
        return self._manager

    def create_tokens(self, user) -> Tuple[str, str]:
        """
        Create access and refresh tokens for a Django user.

        Args:
            user: Django User instance

        Returns:
            Tuple of (access_token, refresh_token)
        """
        self._ensure_initialized()
        from .utils import serialize_user_to_jwt_data
        user_data = serialize_user_to_jwt_data(user)
        return self._manager.create_tokens(user_data)

    def create_tokens_from_data(self, user_data: Dict[str, Any]) -> Tuple[str, str]:
        """
        Create access and refresh tokens from user data dict.

        Args:
            user_data: Dictionary with user information

        Returns:
            Tuple of (access_token, refresh_token)
        """
        self._ensure_initialized()
        return self._manager.create_tokens(user_data)

    def _user_banned(self, user_data: Optional[Dict[str, Any]]) -> bool:
        """Is the user this token speaks for banned?

        Per-user revocation ("log this person out everywhere", "ban this
        account") is a django-layer concept — it reads a django cache and has
        no place in the framework-free TokenManager — so the django layer is
        where it is enforced, on the seam every django caller shares. Imported
        inside the call so tests (and the middleware) patch one name.
        """
        if not user_data:
            return False
        from .authentication import is_user_blacklisted

        user_id = user_data.get('user_id')
        if user_id and is_user_blacklisted(user_id):
            logger.warning("Token rejected: user %s is blacklisted", user_id)
            return True
        return False

    def validate_token(self, token: str) -> Optional[Dict[str, Any]]:
        """
        Validate an access token and return payload.

        "Valid" includes "not revoked": the manager refuses a blacklisted jti
        and this method additionally refuses a token belonging to a banned
        user. Every caller of this method — the DRF authentication class, the
        django auth backend, channels, and any caller written tomorrow —
        therefore gets revocation without opting in. Callers that used to run
        their own blacklist probe still may; it costs one extra cache GET.

        Args:
            token: JWT token string

        Returns:
            Token payload dict or None if invalid, revoked, or user-banned
        """
        self._ensure_initialized()
        user_data = self._manager.validate_access_token(token)
        if self._user_banned(user_data):
            return None
        return user_data

    def create_delegated_token(
        self,
        user_data,
        *,
        scope,
        actor: str,
        session_id: str,
        lifetime: Optional[int] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Mint a delegated token: read-only, scope-limited, short-lived.

        ``user_data`` is a user instance or a claims dict. A dict must state
        ``is_staff``, ``is_superuser`` and ``is_active`` as bools, may state
        ``is_anonymous`` as a bool, and may not carry ``staff_roles``.
        ``scope`` is a space-separated string or a list of scope names;
        ``actor`` names the third-party client (signed as ``act.sub``).
        ``session_id`` is signed as ``sid`` for the record only: core never
        checks it, so revoking the session does NOT reach this token by
        itself. The minter must record the returned token's ``jti`` against
        the session so that the session's revocation blacklists it.
        ``lifetime`` (seconds) is clamped to
        ``STAPEL_DELEGATION["MAX_LIFETIME_SECONDS"]``; there is no refresh
        counterpart. ``extra`` adds claims but may not set any identity,
        privilege or registered claim. The principal check runs on the final
        merged claims: a staff, superuser, anonymous or inactive principal is
        refused here as well as at every verifier.
        """
        from .delegation import claims_refusal, delegation_max_lifetime

        self._ensure_initialized()
        if isinstance(user_data, dict):
            for flag in ("is_staff", "is_superuser", "is_active"):
                if flag not in user_data:
                    raise ValueError(f"user_data must state {flag!r} explicitly")
        else:
            from .utils import serialize_user_to_jwt_data

            user_data = serialize_user_to_jwt_data(user_data)
        if self._config.user_identifier_field not in user_data:
            raise ValueError(
                f"user_data must contain '{self._config.user_identifier_field}'"
            )
        self._handler.check_delegated_extra(extra)
        reason = claims_refusal({**user_data, **(extra or {})})
        if reason:
            raise ValueError(f"refusing to delegate: {reason}")
        if isinstance(scope, (list, tuple, set, frozenset)):
            scope = " ".join(sorted(str(s).strip() for s in scope if str(s).strip()))
        ceiling = delegation_max_lifetime()
        seconds = ceiling if lifetime is None else min(int(lifetime), ceiling)
        return self._handler.generate_delegated_token(
            user_data,
            scope=scope,
            actor=actor,
            session_id=session_id,
            lifetime_seconds=seconds,
            extra=extra,
        )

    def validate_delegated_token(self, token: str) -> Optional[Dict[str, Any]]:
        """Verify a delegated token; the delegated twin of :meth:`validate_token`.

        Signature, expiry, jti blacklist and user ban, exactly as for an access
        token, but only ``token_type == "delegated"`` passes. Returns the full
        verified payload (``jti``/``exp``/``iat`` included) or ``None``.
        Admission (service opt-in, method, path, principal) is NOT decided
        here: that is :func:`stapel_core.django.jwt.delegation.admit`.
        """
        self._ensure_initialized()
        payload = self._manager.validate_delegated_token(token)
        if self._user_banned(payload):
            return None
        return payload

    def refresh_access_token(
        self, refresh_token: str, load_user_data=_LOADER_DEFAULT
    ) -> Optional[str]:
        """
        Refresh an access token using refresh token.

        Minting a new access token is the one operation that outlives the
        credential presented for it, so both revocation layers run BEFORE the
        mint: the manager refuses a blacklisted refresh jti, and a banned user
        gets no new token even if their refresh token is otherwise perfect.

        **The database loader is the default, not an opt-in.** Omitting it
        used to mean "re-mint from the refresh token's own claims", which are
        as old as the token — up to ``JWT_REFRESH_TOKEN_LIFETIME``, 7 days by
        default. Every caller that forgot the argument therefore resurrected
        whatever the database had since revoked: a demoted admin's staff flag,
        a deactivated account, a deleted user. Core's own refresh view was one
        such caller (fixed in 0.38.0), and every consumer that calls this
        method is another one nobody can audit from here. A safe behaviour
        that each caller must remember is not a safe behaviour, so the safe
        one is now what you get for free.

        Args:
            refresh_token: JWT refresh token
            load_user_data: callback(user_id) -> user_data dict, used to load
                           fresh claims from the database. Defaults to
                           ``stapel_core.django.jwt.utils.load_user_by_uid``.
                           Pass ``None`` to deliberately re-mint from the
                           token's own claims — an explicit, greppable choice
                           with no legitimate use inside a Django process.

        Returns:
            New access token or None if refresh failed, was revoked, the user
            is banned, or the database no longer has an active user for it
        """
        self._ensure_initialized()
        if load_user_data is _LOADER_DEFAULT:
            from .utils import load_user_by_uid

            load_user_data = load_user_by_uid
        # Validate first so the ban check sees the token's real identity, and
        # so a revoked refresh token never reaches the minting step at all.
        user_data = self._manager.validate_refresh_token(refresh_token)
        if not user_data:
            return None
        # The loader answers for the database; this is what the presented token
        # and the fleet-wide records say about the account.
        from .guard import account_refusal

        refusal = account_refusal(claims=user_data, minting=True)
        if refusal:
            logger.warning(
                "Refresh refused: user %s: %s", user_data.get("user_id"), refusal
            )
            return None
        payload = None
        if _refresh_checks:
            payload = self.handler.decode_token(refresh_token) or {}
            for check in list(_refresh_checks):
                if not check(payload):
                    logger.info(
                        "refresh refused by the session authority (user %s)",
                        payload.get("user_id"),
                    )
                    return None
        access_token = self._manager.refresh_access_token(refresh_token, load_user_data)
        if access_token and _access_observers:
            if payload is None:
                payload = self.handler.decode_token(refresh_token) or {}
            for observer in list(_access_observers):
                try:
                    observer(payload, access_token)
                except Exception:
                    logger.exception(
                        "access token withheld: the session authority could not "
                        "record it (user %s)",
                        payload.get("user_id"),
                    )
                    return None
        return access_token

    def is_blacklisted(self, token: str) -> bool:
        """Check if token is blacklisted."""
        self._ensure_initialized()
        jti = self._manager.get_token_jti(token)
        if jti:
            return self._manager.is_blacklisted(jti)
        return False

    def blacklist_token(self, token: str) -> bool:
        """Add token to blacklist. Only a token WE signed can be revoked.

        This used to decode with ``verify=False``, which meant the ``jti`` it
        revoked came from an unauthenticated string. Anyone who could observe
        or guess a victim's ``jti`` could mint an unsigned token carrying it
        and revoke that victim's live session — a denial of service on another
        user's account, from an endpoint that requires no authentication.
        (Guessing is not the realistic path — ``jti`` is a uuid4 — but
        observing one is: any component that logs or forwards a token has it.)

        An already-expired token still returns False, as it always did — the
        ``expires_in > 0`` guard below means there is nothing left to revoke.
        Logging out with a stale access token is unaffected: the refresh token
        beside it is a separate, live credential and is revoked on its own.
        """
        self._ensure_initialized()
        from datetime import datetime, timezone
        payload = self._handler.decode_token(token, verify=True)
        if payload and 'jti' in payload and 'exp' in payload:
            expires_in = datetime.fromtimestamp(payload['exp'], tz=timezone.utc) - datetime.now(timezone.utc)
            if expires_in.total_seconds() > 0:
                self._blacklist.blacklist_token(payload['jti'], expires_in)
                return True
        return False

    def get_jwks(self) -> Optional[Dict[str, Any]]:
        """Get JWKS for public key verification."""
        self._ensure_initialized()
        return self._handler.get_jwks()

    def reset(self):
        """Reset provider (useful for testing)."""
        self._initialized = False


# Global singleton instance
jwt_provider = JWTProvider()
