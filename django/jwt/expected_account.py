"""A request may be conditional on the account it believes it is acting as.

The client names that account in ``X-Stapel-Expected-Account``. When the
account the request is served as is another one, or there is none, the request
is refused with 409 ``error.409.account_mismatch`` before any view code runs.
Without the header nothing here applies.

The value is the account id exactly as clients receive it: the token's
``user_id`` claim, which is ``str(pk)`` of the user at the issuer. A service
with copies looks its row up by that claim, so the row's primary key is the
same id in every service. Any other spelling of an id (upper case, no dashes,
a leading zero) and an empty value are 400
``error.400.expected_account_invalid``.

Where it is decided:

* :class:`~stapel_core.django.jwt.middleware.JWTAuthMiddleware`, for every
  request, DRF or not. The tokens a request carries are compared first by the
  account they claim, before they are validated, exchanged or synced to a user
  row: a request for another account reads no store and writes nothing. What
  the usual authentication then resolved is compared again.
* :class:`~stapel_core.django.jwt.authentication.JWTCookieAuthentication`,
  for the account DRF itself resolves: a view may see nobody where the Django
  session still names somebody.
* :class:`~stapel_core.django.jwt.channels.JWTAuthMiddleware`, for a WebSocket
  handshake (the header, or the ``expected_account`` query parameter).
"""
from __future__ import annotations

import re
from typing import Optional

from rest_framework.exceptions import APIException

from stapel_core.django.api.errors import (
    ERR_400_EXPECTED_ACCOUNT_INVALID,
    ERR_409_ACCOUNT_MISMATCH,
    StapelErrorResponse,
    StapelServiceError,
)

EXPECTED_ACCOUNT_HEADER = "X-Stapel-Expected-Account"
_META_KEY = "HTTP_X_STAPEL_EXPECTED_ACCOUNT"

#: The WebSocket form, for clients that cannot set a handshake header.
EXPECTED_ACCOUNT_QUERY_PARAM = "expected_account"

#: Name of the flag in the ``capabilities`` block of ``api/version/``.
EXPECTED_ACCOUNT_CAPABILITY = "expected_account"

#: Set on the Django request once the middleware has let it through.
_CONFIRMED_ATTR = "_stapel_expected_account"

#: Visible ASCII without a comma: repeated headers arrive joined by commas.
_WELL_FORMED = re.compile(r"[!-+\--~]{1,255}")


class ExpectedAccountRefused(StapelServiceError, APIException):
    """The request is refused. Raised by the authenticator, rendered by the
    middleware; both answer with the same body."""

    def __init__(self, http_status: int, error_key: str):
        super().__init__(http_status, error_key)
        self.status_code = http_status


def account_mismatch() -> ExpectedAccountRefused:
    return ExpectedAccountRefused(409, ERR_409_ACCOUNT_MISMATCH)


def parse_expected_account(raw: str) -> str:
    """*raw* when it is an account id in its canonical spelling, else raises."""
    from django.contrib.auth import get_user_model
    from django.core.exceptions import ValidationError

    if _WELL_FORMED.fullmatch(raw):
        try:
            if str(get_user_model()._meta.pk.to_python(raw)) == raw:
                return raw
        except (ValidationError, ValueError, TypeError, OverflowError):
            pass
    raise ExpectedAccountRefused(400, ERR_400_EXPECTED_ACCOUNT_INVALID)


def read_expected_account(request) -> Optional[str]:
    """The account *request* names, ``None`` when it names none.

    Raises :class:`ExpectedAccountRefused` (400) for a header that is present
    and is not an account id.
    """
    raw = request.META.get(_META_KEY)
    return None if raw is None else parse_expected_account(raw)


def tokens_claim(expected: str, *tokens: Optional[str]) -> bool:
    """Does every presented token claim to speak for *expected*?

    Read without verification, so it can only refuse: a token that passes is
    still authenticated in the usual way. ``True`` when none is presented.
    """
    from .provider import jwt_provider

    for token in tokens:
        if token:
            claims = jwt_provider.handler.decode_token(token, verify=False) or {}
            if str(claims.get("user_id") or "") != expected:
                return False
    return True


def request_tokens_claim(request, expected: str) -> bool:
    """:func:`tokens_claim` over the tokens authentication would use."""
    from django.conf import settings

    from .utils import extract_jwt_from_request

    access, refresh = extract_jwt_from_request(request)
    if not getattr(settings, "JWT_REFRESH_ALLOWED", False):
        refresh = None
    return tokens_claim(expected, access, refresh)


def is_account(user, expected: str) -> bool:
    return bool(getattr(user, "is_authenticated", False)) and str(user.pk) == expected


def _request_user_is(request, expected: str) -> bool:
    from django.utils.functional import SimpleLazyObject

    from .guard import _session_uid

    user = getattr(request, "user", None)
    if type(user) is SimpleLazyObject:
        # Another account's session is not resolved: no row is read for it.
        uid = _session_uid(request)
        if uid is not None and str(uid) != expected:
            return False
    return is_account(user, expected)


def _delegated_identity_is(request, token: str, expected: str) -> bool:
    """A delegated token is admitted by DRF, after the middleware; here it is
    only verified."""
    from django.conf import settings

    from .delegation import claims_refusal, delegation_accepted
    from .provider import jwt_provider
    from .utils import jwt_cookie_names

    first_party = (
        *jwt_cookie_names(), getattr(settings, "SESSION_COOKIE_NAME", "sessionid"),
    )
    if not delegation_accepted() or any(request.COOKIES.get(n) for n in first_party):
        return False
    claims = jwt_provider.validate_delegated_token(token)
    return (
        bool(claims)
        and str(claims.get("user_id")) == expected
        and claims_refusal(claims) is None
    )


def request_identity_is(
    request, expected: str, *, use_tokens: bool, tokens_processed: bool
) -> bool:
    """Is *request*, after the JWT middleware's own work, served as *expected*?

    ``use_tokens`` is false on a session-auth admin path, where a token names
    nobody. ``tokens_processed`` is false on the paths the middleware leaves
    to the view; there a valid token names the account, and without one the
    session does.
    """
    if use_tokens:
        from .authentication import _bearer_credential
        from .delegation import is_delegated_token

        bearer = _bearer_credential(request.headers.get("authorization", ""))
        if is_delegated_token(bearer):
            return _delegated_identity_is(request, bearer, expected)
        if not tokens_processed:
            from .guard import account_refusal
            from .provider import jwt_provider
            from .utils import extract_jwt_from_request

            access, _ = extract_jwt_from_request(request)
            claims = jwt_provider.validate_token(access) if access else None
            if claims:
                return (
                    str(claims.get("user_id")) == expected
                    and account_refusal(claims=claims) is None
                )
    return _request_user_is(request, expected)


def confirm(request, expected: str) -> None:
    setattr(request, _CONFIRMED_ATTR, expected)


def is_confirmed(request, expected: str) -> bool:
    return getattr(request, _CONFIRMED_ATTR, None) == expected


def without_cookie_cleanup(request) -> None:
    """A refusal does not say what became of the credential: the stale-cookie
    cleanup is left to the next request without the header."""
    request._jwt_clear_cookies = False


def refusal_response(refused: ExpectedAccountRefused):
    """*refused* as a plain Django response, with the bytes DRF would send."""
    from django.http import HttpResponse
    from rest_framework.renderers import JSONRenderer

    body = StapelErrorResponse(refused.http_status, refused.error_key).data
    return HttpResponse(
        JSONRenderer().render(body),
        status=refused.http_status,
        content_type="application/json",
    )


def expected_account_enforced() -> bool:
    """Does this service check the header on every request, that is, is the
    JWT middleware installed? What the capability flag reports."""
    from django.conf import settings
    from django.utils.module_loading import import_string

    from .middleware import JWTAuthMiddleware

    for entry in getattr(settings, "MIDDLEWARE", None) or ():
        try:
            found = import_string(entry)
        except ImportError:
            continue
        if isinstance(found, type) and issubclass(found, JWTAuthMiddleware):
            return True
    return False


__all__ = [
    "EXPECTED_ACCOUNT_CAPABILITY",
    "EXPECTED_ACCOUNT_HEADER",
    "EXPECTED_ACCOUNT_QUERY_PARAM",
    "ExpectedAccountRefused",
    "expected_account_enforced",
    "parse_expected_account",
    "read_expected_account",
]
