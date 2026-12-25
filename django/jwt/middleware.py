"""
Django middleware for JWT authentication.

Clear flow:
1. Skip paths that don't need auth (health, static, login/logout pages)
2. Extract tokens from cookies/header
3. Check blacklist - reject if either token is blacklisted
4. Validate access token
5. If valid -> authenticate user
6. If invalid/expired AND refresh allowed -> try refresh
7. Set new cookies in response if refreshed
"""

import logging
from django.db import OperationalError
from django.http import HttpResponse
from django.utils.deprecation import MiddlewareMixin
from django.contrib.auth import login
from django.conf import settings

from .guard import end_refused_session, guard_session_user
from .utils import (
    get_or_create_user_from_jwt,
    extract_jwt_from_request,
    jwt_cookie_names,
    jwt_refresh_cookie_path,
    load_user_by_uid,
    set_jwt_cookies,
)
from .provider import jwt_provider

logger = logging.getLogger(__name__)


class JWTAuthMiddleware(MiddlewareMixin):
    """
    Django middleware for JWT authentication.

    Simple responsibilities:
    1. Extract tokens
    2. Check blacklist
    3. Validate tokens
    4. Refresh if needed AND allowed
    5. Authenticate user
    """

    # Paths to skip entirely - no auth processing at all
    SKIP_PATHS = (
        '/api/metrics/',
        '/metrics/',
        '/health/',
        '/healthz/',
        '/ready/',
        '/readyz/',
    )
    SKIP_PREFIXES = (
        '/static/',
        '/staticfiles/',
        '/media/',
    )
    SKIP_CONTAINS = (
        '/login/',
        '/logout/',
        '/schema/',
        '/swagger/',
        '/redoc/',
        '/docs/',
    )

    def __init__(self, get_response):
        super().__init__(get_response)
        # Use unified JWT provider - single source of truth
        logger.info("JWTAuthMiddleware initialized using jwt_provider")

    def _should_skip(self, path: str) -> bool:
        """Check if this path should skip JWT processing."""
        if any(path.endswith(p) for p in self.SKIP_PATHS):
            return True
        if any(path.startswith(p) for p in self.SKIP_PREFIXES):
            return True
        if any(p in path for p in self.SKIP_CONTAINS):
            return True
        return False

    @staticmethod
    def _session_auth() -> bool:
        from stapel_core.django.admin.conf import session_auth_enabled

        return session_auth_enabled()

    def _session_admin_path(self, path: str) -> bool:
        if not self._session_auth():
            return False
        from stapel_core.django.admin.access import is_admin_path

        return is_admin_path(path)

    def process_request(self, request):
        """
        Process incoming request for JWT authentication.

        Flow:
        0. Put the session user behind the account guard, on every path and
           with or without a token (lazy: costs nothing until it is read)
        1. Skip if path doesn't need auth
        2. Extract tokens
        3. Check blacklist -> reject if blacklisted
        4. Validate access token -> authenticate if valid
        5. If invalid, try refresh (if allowed)

        A request with ``X-Stapel-Expected-Account`` is refused when it is
        another account's or nobody's; see also :meth:`process_view`.
        """
        guard_session_user(request)

        from .expected_account import ExpectedAccountRefused, read_expected_account
        from .expected_account import refusal_response

        try:
            expected = read_expected_account(request)
            if expected is None:
                return self._process_tokens(request)
            return self._process_expected(request, expected)
        except ExpectedAccountRefused as refused:
            return refusal_response(refused)

    def _process_expected(self, request, expected: str):
        """:meth:`_process_tokens` for a request that names its account
        (see :mod:`.expected_account`). Raises when it is not that account's;
        a credential that is, but admits nobody, is left to
        :meth:`process_view`."""
        from . import expected_account as rule

        use_tokens = not self._session_admin_path(request.path)
        # Before anything is validated, refreshed or written.
        if use_tokens and not rule.request_tokens_claim(request, expected):
            raise rule.account_mismatch()

        response = self._process_tokens(request)
        if response is not None:
            return response

        try:
            current = rule.is_current(
                request, expected,
                tokens_processed=not (use_tokens and self._should_skip(request.path)),
            )
        except rule.ExpectedAccountRefused:
            rule.without_cookie_cleanup(request)
            raise
        rule.confirm(request, expected)
        if not current:
            rule.mark_not_current(request)
        return None

    def process_view(self, request, view_func, view_args, view_kwargs):
        """A request that names its account and resolved nobody reaches no
        view: it is answered here as by a view that requires authentication.
        The exception is an admissible delegated token, which only the view's
        own authenticator admits: see :func:`.expected_account.delegated_view`."""
        from . import expected_account as rule

        if not rule.is_marked_not_current(request) or rule.delegated_view(request, view_func):
            return None
        return rule.protected_view_response(request)

    def _process_tokens(self, request):
        """Steps 1-5 of :meth:`process_request`."""
        path = request.path

        # Step 1: Skip paths that don't need auth
        if self._should_skip(path):
            return None

        # Session-auth admin (STAPEL_ADMIN["SESSION_AUTH"]): the admin runs on
        # a plain Django session. A resident's JWT cookies must neither log
        # the resident into that session nor replace the admin in it.
        if self._session_admin_path(path):
            return None

        # Prevent recursion
        if getattr(request, '_jwt_processing', False):
            return None
        request._jwt_processing = True

        try:
            return self._authenticate(request)
        except OperationalError:
            logger.error("Database unavailable during JWT authentication", exc_info=True)
            return HttpResponse("Service temporarily unavailable", status=503)
        finally:
            request._jwt_processing = False

    def _authenticate(self, request):
        """Main authentication logic."""
        # Step 2: Extract tokens
        access_token, refresh_token = extract_jwt_from_request(request)

        if not access_token and not refresh_token:
            return None  # No tokens, skip auth

        # Step 3: Check blacklist for BOTH tokens
        if access_token and jwt_provider.is_blacklisted(access_token):
            logger.debug("Blacklisted access token rejected")
            request._jwt_clear_cookies = True
            return None

        if refresh_token and jwt_provider.is_blacklisted(refresh_token):
            logger.debug("Blacklisted refresh token rejected")
            request._jwt_clear_cookies = True
            return None

        # Step 4: Try to validate access token
        user_data = None
        if access_token:
            user_data = jwt_provider.validate_token(access_token)

        # Step 5: If access token valid, authenticate user
        if user_data:
            # Check user-level blacklist
            from .authentication import is_user_blacklisted
            uid = user_data.get('user_id')
            if uid and is_user_blacklisted(uid):
                logger.warning(f"User blacklisted in middleware: {uid}")
                request._jwt_clear_cookies = True
                return None

            if self._login_user(request, user_data) is False:
                return None

            # Check if we should proactively refresh (only if allowed)
            if self._refresh_allowed() and refresh_token and access_token:
                if jwt_provider.manager.is_near_expiry(access_token):
                    self._do_refresh(request, refresh_token)
            return None

        # Step 6: Access token invalid/expired, try refresh
        if refresh_token and self._refresh_allowed():
            # Re-mint from the DB (load_user_by_uid), not from the refresh
            # token's own (up-to-7-day stale) claims — otherwise a revoked
            # staff role/flag would resurrect on refresh under REPLACE (AS-2).
            new_access_token = jwt_provider.refresh_access_token(
                refresh_token, load_user_by_uid
            )
            if new_access_token:
                # Validate new token to get user data
                user_data = jwt_provider.validate_token(new_access_token)
                if user_data:
                    # Check user-level blacklist for refreshed token too
                    from .authentication import is_user_blacklisted as _is_bl
                    uid = user_data.get('user_id')
                    if uid and _is_bl(uid):
                        logger.warning(f"User blacklisted in middleware (refresh): {uid}")
                        request._jwt_clear_cookies = True
                        return None
                    if self._login_user(request, user_data) is False:
                        return None
                    request._jwt_refresh_cookie_login = True
                    request._jwt_refreshed = True
                    request._new_access_token = new_access_token
                    # The id, never the e-mail: addresses do not go in logs.
                    logger.info("Token refreshed for user %s", uid)
                    return None

        # No valid tokens
        logger.debug("JWT authentication failed - no valid tokens")
        return None

    def _refresh_allowed(self) -> bool:
        """Check if token refresh is allowed on this service."""
        return getattr(settings, 'JWT_REFRESH_ALLOWED', False)

    def _can_manage_cookies(self) -> bool:
        """Check if this service can set/clear JWT cookies. Only auth service should manage cookies."""
        return getattr(settings, 'JWT_REFRESH_ALLOWED', False)

    def _do_refresh(self, request, refresh_token: str):
        """Proactively refresh access token."""
        # Fresh DB loader (see step 6): closes the resurrection window where a
        # proactive refresh re-mints from stale refresh-token claims (AS-2).
        new_access_token = jwt_provider.refresh_access_token(
            refresh_token, load_user_by_uid
        )
        if new_access_token:
            request._jwt_refreshed = True
            request._new_access_token = new_access_token
            logger.debug("Proactive token refresh")

    def _login_user(self, request, user_data: dict) -> bool:
        """Get or create user and establish Django session.

        False when the token authenticates nobody; a Django session of the
        same user ends with it.
        """
        reasons: list = []
        user = get_or_create_user_from_jwt(user_data, reasons)
        if not user:
            request._jwt_clear_cookies = True
            end_refused_session(request, user_data, reasons[0] if reasons else None)
            return False

        # Session-auth admin: the JWT identity belongs to this request only.
        # login() would flush the session, i.e. sign out an admin who holds a
        # staff session in the same browser the moment a resident's cookie
        # reaches any API path. DRF reads request.user, so setting it (and the
        # cache AuthenticationMiddleware's lazy user uses) is enough.
        if self._session_auth():
            request.user = user
            request._cached_user = user
            return True

        # Skip login() if user is already authenticated via session —
        # login() calls rotate_token() which breaks CSRF for admin forms.
        if hasattr(request, 'user') and request.user.is_authenticated and request.user.pk == user.pk:
            return True

        # Preserve CSRF secret across login() — login() calls rotate_token()
        # which changes the CSRF secret, breaking admin forms that were loaded
        # with the old token (e.g. when session was invalidated by another service
        # sharing the same session cookie name).
        csrf_cookie = request.META.get("CSRF_COOKIE")
        csrf_needs_update = request.META.get("CSRF_COOKIE_NEEDS_UPDATE", False)

        login(request, user, backend='stapel_core.django.jwt.session.EmailAuthBackend')

        # Restore CSRF state if there was an existing cookie.
        # If no prior cookie existed (first visit), keep the new token from login().
        if csrf_cookie is not None:
            request.META["CSRF_COOKIE"] = csrf_cookie
            request.META["CSRF_COOKIE_NEEDS_UPDATE"] = csrf_needs_update
        return True

    def process_response(self, request, response):
        """
        Process response to set refreshed JWT cookies.

        Args:
            request: Django HttpRequest instance
            response: Django HttpResponse instance

        Returns:
            Modified response with JWT cookies
        """
        # Only auth service should manage cookies
        if not self._can_manage_cookies():
            return response

        # Check if we need to clear stale cookies (user not found in DB)
        if getattr(request, '_jwt_clear_cookies', False):
            # Clear JWT cookies to force re-login (must match all attributes used when setting)
            config = jwt_provider.config
            logger.debug(f"Clearing JWT cookies for {request.path}")
            response.delete_cookie(config.cookie_name, path='/', domain=config.cookie_domain, samesite=config.cookie_samesite)
            # A cookie is only cleared by a Set-Cookie with the SAME Path.
            response.delete_cookie(config.refresh_cookie_name, path=jwt_refresh_cookie_path(), domain=config.cookie_domain, samesite=config.cookie_samesite)
            return response

        # Set by utils.withhold_token_cookies(): a logout, a refused request
        if getattr(request, '_jwt_skip_cookie_update', False):
            logger.debug("Skipping JWT cookie update")
            return response

        # Check if token was refreshed during request processing
        if hasattr(request, '_jwt_refreshed') and request._jwt_refreshed:
            new_access_token = getattr(request, '_new_access_token', None)
            if new_access_token and not self._refused_without_proof(request, response):
                # Set new access token as cookie
                set_jwt_cookies(response, new_access_token)
                logger.debug("Set refreshed JWT token in response cookies")

        return response

    @staticmethod
    def _refused_without_proof(request, response) -> bool:
        """With ``STAPEL_JWT_COOKIE_CSRF`` on: a 403 to a request that has not
        proved its origin, whoever refused it (the authenticator says so itself;
        Django's CSRF check does not)."""
        from .authentication import cookie_csrf_enforced, cookie_csrf_proof_ok

        return (
            response.status_code == 403
            and cookie_csrf_enforced()
            and not cookie_csrf_proof_ok(request)
        )


class CsrfExemptAPIMiddleware(MiddlewareMixin):
    """
    Middleware to exempt API endpoints from CSRF verification — but ONLY
    for clients that cannot be victims of CSRF.

    A request authenticated by an Authorization header or a service API key
    is immune to CSRF by construction (the browser will not attach those
    cross-site). A request whose only credential is a COOKIE is a browser
    session: exempting it makes every mutating endpoint CSRF-vulnerable
    whenever SameSite is relaxed. Such requests must carry the CSRF token (or
    the X-Requested-With custom header, which is subject to CORS preflight and
    therefore proves same-origin JS).

    "A cookie" means the JWT cookie **or Django's session cookie** (0.40.0).
    Only the JWT one was counted before, so the exact case this docstring
    described — a browser session, blanket-exempted from CSRF on every
    mutating /api/ endpoint — was live for session-authenticated requests.
    That is not a hypothetical pairing: the JWT middleware calls ``login()``,
    so a browser that ever authenticated holds a session cookie, and DRF's
    ``SessionAuthentication`` accepts it on its own.

    With ``STAPEL_JWT_COOKIE_CSRF`` on, a refresh cookie this service exchanges
    (``JWT_REFRESH_ALLOWED``) is a credential too. A request that carries it
    alone stays exempt when it proves its origin
    (:func:`~stapel_core.django.jwt.authentication.cookie_csrf_proof_ok`).
    """

    def process_request(self, request):
        """Mark API requests as CSRF exempt when safe to do so."""
        if '/api/' not in request.path:
            return None
        has_cookie_credential = bool(
            request.COOKIES.get(jwt_cookie_names()[0])
            or request.COOKIES.get(
                getattr(settings, 'SESSION_COOKIE_NAME', 'sessionid')
            )
        )
        has_header_credential = bool(
            request.META.get('HTTP_AUTHORIZATION')
            or request.META.get('HTTP_X_API_KEY')
        )
        if has_cookie_credential and not has_header_credential:
            # Browser session: keep CSRF unless same-origin is proven by a
            # custom header (triggers CORS preflight cross-origin).
            if request.META.get('HTTP_X_REQUESTED_WITH') == 'XMLHttpRequest':
                setattr(request, '_dont_enforce_csrf_checks', True)
            return None
        if not has_header_credential and self._refresh_cookie_unproven(request):
            return None
        setattr(request, '_dont_enforce_csrf_checks', True)
        return None

    @staticmethod
    def _refresh_cookie_unproven(request) -> bool:
        """Can the refresh cookie authenticate *request*, without the proof the
        access cookie would need?"""
        from .authentication import cookie_csrf_enforced, cookie_csrf_proof_ok

        return bool(
            cookie_csrf_enforced()
            and getattr(settings, 'JWT_REFRESH_ALLOWED', False)
            and request.COOKIES.get(jwt_cookie_names()[1])
            and not cookie_csrf_proof_ok(request)
        )

    def process_response(self, request, response):
        """Remove CSRF/session cookies from API responses to avoid interfering with admin sessions."""
        if '/api/' in request.path:
            response.cookies.pop(settings.CSRF_COOKIE_NAME, None)
            response.cookies.pop(settings.SESSION_COOKIE_NAME, None)
        return response


class ServiceAPIKeyMiddleware(MiddlewareMixin):
    """
    Middleware to authenticate internal service-to-service requests via X-API-KEY.
    Marks the request as service-originated when the key matches configured values.
    Supports a single shared key (`SERVICE_API_KEY`) or a mapping (`SERVICE_API_KEYS`).
    """

    header_name = "HTTP_X_API_KEY"

    @staticmethod
    def _matches(presented, configured) -> bool:
        """Constant-time equality over BYTES, for an attacker-written header.

        ``hmac.compare_digest`` refuses ``str`` arguments that are not
        ASCII-only and raises ``TypeError``, so a single non-ASCII byte in
        ``X-API-KEY`` used to leave a middleware — i.e. a 500 on every request
        that carried one, from an unauthenticated caller. Encoding both sides
        keeps the compare constant-time and makes a non-ASCII header what it
        always was: a key that does not match.
        """
        import hmac

        presented_bytes = (
            presented if isinstance(presented, bytes) else str(presented).encode()
        )
        configured_bytes = (
            configured if isinstance(configured, bytes) else str(configured).encode()
        )
        return hmac.compare_digest(presented_bytes, configured_bytes)

    def process_request(self, request):
        api_key = request.META.get(self.header_name)
        if not api_key:
            return None

        # Prefer single shared key (constant-time compare)
        shared_key = getattr(settings, "SERVICE_API_KEY", None)
        if shared_key and self._matches(api_key, shared_key):
            request.is_service_request = True
            request.service_name = "internal"
            return None

        service_keys = getattr(settings, "SERVICE_API_KEYS", {})
        for service_name, key in service_keys.items():
            if key and self._matches(api_key, key):
                request.is_service_request = True
                request.service_name = service_name
                return None

        logger.warning("Invalid service API key attempt")
        return None
