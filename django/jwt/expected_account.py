"""A request may be conditional on the account it believes it is acting as.

The client names that account in ``X-Stapel-Expected-Account``. The request is
refused with 409 ``error.409.account_mismatch`` before any view code runs when
it would be served as another account, or when nothing it carries verifiably
names an account. A view runs only for a currently valid identity of the named
account: when a verifiable token is that account's but is expired, revoked or
refused, every view, one open to anonymous callers included, gives the answer of a view
that requires authentication. Without the header nothing here applies.

The value is the ``user_id`` as the server gave it: the token's claim, which is
``str(pk)`` of the user at the issuer. A service with copies looks its row up by
that claim, so the row's primary key is the same id in every service. The value
is read as the primary key type reads it, so the case of a UUID does not
matter; a key that is case-sensitive text stays so. An empty value, more than
one, or one that is not an id is 400 ``error.400.expected_account_invalid``.

A logout that carries the header and an expired access credential is answered
401 like any other request. The client renews once, without the header, and
repeats the logout with it; when the renewal is refused as well, the session is
over.

Where it is decided:

* :class:`~stapel_core.django.jwt.middleware.JWTAuthMiddleware`, for every
  request, DRF or not. The tokens a request carries are compared first by the
  account they claim, before they are validated, exchanged or synced to a user
  row: a request for another account reads no store and writes nothing. What
  the usual authentication then resolved is compared again. When it resolved
  nobody, ``process_view`` answers instead of the view, whatever the view is
  (:func:`delegated_view` is the exception).
* :class:`~stapel_core.django.jwt.authentication.JWTCookieAuthentication`: a
  DRF view that would go on without a user is answered 401, for example when
  the middleware resolved an identity the class does not read. On a host
  without the middleware it also compares the account.
* :class:`~stapel_core.django.jwt.channels.JWTAuthMiddleware`, for a WebSocket
  handshake (the header, or the ``expected_account`` query parameter).
* An authentication class, or a WebSocket middleware, of the host's own: only
  when it calls :func:`enforce_expected_account`.
"""
from __future__ import annotations

import re
import uuid
from functools import lru_cache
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

#: The setting by which a host without the JWT middleware states that the
#: service checks the header.
STATED_SETTING = "STAPEL_EXPECTED_ACCOUNT_CHECKED"

#: The attribute by which an authentication class states that it compares.
DECLARATION = "checks_expected_account"

#: Set on the Django request once the middleware has let it through.
_CONFIRMED_ATTR = "_stapel_expected_account"

#: Set beside it when the credential is that account's but admits nobody.
_NOT_CURRENT_ATTR = "_stapel_expected_account_not_current"

#: Visible ASCII without a comma: repeated headers arrive joined by commas.
_WELL_FORMED = re.compile(r"[!-+\--~]{1,255}")


class ExpectedAccountRefused(StapelServiceError, APIException):
    """The request is refused. Raised by the authenticator, rendered by the
    middleware; both answer with the same body."""

    #: Added to the answer by the exception handler.
    response_headers = {"Cache-Control": "no-store"}

    def __init__(self, http_status: int, error_key: str):
        super().__init__(http_status, error_key)
        self.status_code = http_status

    @property
    def close_code(self) -> int:
        """The WebSocket close code of the same answer: 4409 or 4400."""
        return 4000 + self.http_status


def account_mismatch() -> ExpectedAccountRefused:
    return ExpectedAccountRefused(409, ERR_409_ACCOUNT_MISMATCH)


def _account_id(value, *, any_spelling: bool = False) -> Optional[str]:
    """*value* as the user model spells its primary key, ``None`` when it is
    not one or, without *any_spelling*, differs from that spelling by more than
    letter case."""
    from django.contrib.auth import get_user_model
    from django.core.exceptions import ValidationError

    text = str(value).strip()
    if not _WELL_FORMED.fullmatch(text):
        return None
    try:
        account = str(get_user_model()._meta.pk.to_python(text))
    except (ValidationError, ValueError, TypeError, OverflowError):
        return None
    return account if any_spelling or account.lower() == text.lower() else None


def parse_expected_account(raw: str) -> str:
    """The account id *raw* spells, else raises."""
    account = _account_id(raw)
    if account is None:
        raise ExpectedAccountRefused(400, ERR_400_EXPECTED_ACCOUNT_INVALID)
    return account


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
            if _account_id(claims.get("user_id")) != expected:
                return False
    return True


def tokens_were_issued_to(expected: str, *tokens: Optional[str]) -> bool:
    """Is one of the tokens signed by the issuer for *expected*? An expired or
    revoked one counts: it does not admit anybody, it says whose request this
    is."""
    from .provider import jwt_provider

    for token in tokens:
        if token:
            claims = jwt_provider.handler.decode_token(
                token, verify=True, allow_expired=True) or {}
            if _account_id(claims.get("user_id")) == expected:
                return True
    return False


def _presented_tokens(request) -> tuple:
    from .authentication import _bearer_credential
    from .delegation import is_delegated_token
    from .utils import extract_jwt_from_request

    access, refresh = extract_jwt_from_request(request)
    if not access:
        # A delegated token is recognised in any spelling of the scheme.
        bearer = _bearer_credential(request.headers.get("authorization", ""))
        access = bearer if is_delegated_token(bearer) else None
    return access, refresh


def request_tokens_claim(request, expected: str) -> bool:
    """:func:`tokens_claim` over the tokens authentication would use."""
    from django.conf import settings

    access, refresh = _presented_tokens(request)
    if not getattr(settings, "JWT_REFRESH_ALLOWED", False):
        refresh = None
    return tokens_claim(expected, access, refresh)


def is_account(user, expected: str) -> bool:
    return bool(getattr(user, "is_authenticated", False)) and str(user.pk) == expected


def _token_is_current(token: str, expected: str) -> bool:
    """Would *token* authenticate *expected* now? For the paths where nobody
    has asked yet; reads the user row and does not write it."""
    from django.contrib.auth import get_user_model

    from .guard import account_refusal
    from .provider import jwt_provider
    from .utils import _create_users_from_token

    claims = jwt_provider.validate_token(token)
    if not claims or _account_id(claims.get("user_id")) != expected:
        return False
    row = get_user_model()._base_manager.filter(pk=expected).first()
    if row is None and not _create_users_from_token():
        return False
    return account_refusal(claims=claims, user=row) is None


def is_current(request, expected: str, *, tokens_processed: bool = True) -> bool:
    """Is *request*, once authenticated in the usual way, made by *expected*
    with a currently valid identity?

    ``False`` when it resolved nobody but carries a signed token of the
    account; raises the mismatch when it is another account's or nobody's.
    ``tokens_processed`` is false on the paths the JWT middleware leaves to
    the view: there a valid token names the account, before the session does.
    """
    from django.utils.functional import SimpleLazyObject

    from .guard import _session_uid

    access, refresh = _presented_tokens(request)
    if not tokens_processed and access and _token_is_current(access, expected):
        return True

    user = getattr(request, "user", None)
    if type(user) is SimpleLazyObject:
        # Another account's session is not resolved: no row is read for it.
        uid = _session_uid(request)
        if uid is not None and str(uid) != expected:
            raise account_mismatch()
    if getattr(user, "is_authenticated", False):
        if is_account(user, expected):
            return True
    elif tokens_were_issued_to(expected, access, refresh):
        return False
    raise account_mismatch()


def confirm(request, expected: str) -> None:
    setattr(request, _CONFIRMED_ATTR, expected)


def is_confirmed(request, expected: str) -> bool:
    return getattr(request, _CONFIRMED_ATTR, None) == expected


def mark_not_current(request) -> None:
    setattr(request, _NOT_CURRENT_ATTR, True)


def is_marked_not_current(request) -> bool:
    return getattr(request, _NOT_CURRENT_ATTR, False)


def _reads_the_session(authenticator_class) -> bool:
    from rest_framework.authentication import SessionAuthentication

    return (
        isinstance(authenticator_class, type)
        and issubclass(authenticator_class, SessionAuthentication)
        and authenticator_class.authenticate is SessionAuthentication.authenticate
    )


def _later_classes(request, authenticator) -> list:
    """The classes after *authenticator* on this DRF request."""
    chain = list(getattr(request, "authenticators", None) or ())
    if authenticator not in chain:
        return []
    return [type(other) for other in chain[chain.index(authenticator) + 1:]]


def session_answers(request, authenticator, expected: str) -> bool:
    """Will an authenticator after *authenticator* on this DRF request admit
    *expected* by the Django session?"""
    later = _later_classes(request, authenticator)
    user = getattr(getattr(request, "_request", request), "user", None)
    return (
        any(_reads_the_session(other) for other in later)
        and is_account(user, expected)
        and user.is_active
    )


def _class_compares(authenticator_class) -> bool:
    """Does the ``authenticate`` this class runs compare the account? Its
    author says so with ``checks_expected_account = True``. The statement is
    about the ``authenticate`` beside it: a subclass with its own repeats it."""
    for base in getattr(authenticator_class, "__mro__", ()):
        if DECLARATION in vars(base):
            return vars(base)[DECLARATION] is True
        if "authenticate" in vars(base):
            return False
    return False


def _later_classes_compare(request, authenticator, *, host_decides: bool) -> bool:
    """Is every user that a class after *authenticator* on this DRF request can
    sign in compared? One class that does not compare is enough for a no, and
    so is a Django session read before the first that does. With *host_decides*,
    one of them is a class whose ``authenticate`` is not core's."""
    from .authentication import JWTCookieAuthentication

    compared = decides = False
    for other in _later_classes(request, authenticator):
        if _class_compares(other):
            compared = True
            if not host_decides or other.authenticate is not JWTCookieAuthentication.authenticate:
                decides = True
        elif not _reads_the_session(other):
            return False
        elif not compared:
            user = getattr(getattr(request, "_request", request), "user", None)
            if getattr(user, "is_authenticated", False):
                return False
    return decides


def settle_nobody(request, authenticator, expected: str, *, host_decides: bool = False) -> None:
    """*authenticator* recognised nobody in a request made for *expected*.

    Returns when the later authenticators decide; otherwise raises, since an open
    view would run without a user: 409, or what a protected view raises when
    the request does carry a credential of the account. *host_decides* is set by
    core's class: it leaves a request to a class of the host's that compares, or
    to the Django session of the account.
    """
    from rest_framework.exceptions import NotAuthenticated

    if _later_classes_compare(request, authenticator, host_decides=host_decides):
        return
    http = getattr(request, "_request", request)
    # Already decided where the JWT middleware is installed.
    if not is_confirmed(http, expected):
        is_current(http, expected)
    # Core's class looks for the session alone, whatever stands beside it.
    answered = session_answers(request, authenticator, expected) and (
        host_decides or all(
            _class_compares(other) or _reads_the_session(other)
            for other in _later_classes(request, authenticator)
        )
    )
    if not answered:
        raise NotAuthenticated()


def _id_of(account, expected: str) -> Optional[str]:
    """The id of a user, or a given id in any spelling the ORM looks up, except
    with space around it. ``None`` for anything else, whatever its ``pk`` or
    ``str()``: the same number may be somebody else's there."""
    from django.contrib.auth import get_user_model

    model = get_user_model()
    key = model._meta.pk
    if isinstance(account, model._meta.concrete_model):
        account = getattr(account, key.attname)
    if isinstance(account, bool) or not (
        isinstance(account, (str, int, uuid.UUID))
        or type(account) is type(key.to_python(expected))
    ):
        return None
    # The space around a header value is not part of the id; in a key it is.
    if str(account) != str(account).strip():
        return None
    return _account_id(account, any_spelling=True)


def enforce_expected_account(request, account, authenticator=None) -> None:
    """Refuse *request* when it names another account than *account*.

    The one line of an authentication class that does not go through
    :class:`~stapel_core.django.jwt.authentication.JWTCookieAuthentication`::

        class HostAuthentication(BaseAuthentication):
            checks_expected_account = True          # what the system checks read

            def authenticate(self, request):
                user_id = read_credential(request)  # yours; None when it names nobody
                enforce_expected_account(request, user_id, self)
                if user_id is None:
                    return None
                user, _ = get_user_model().objects.get_or_create(pk=user_id)
                return user, None

    Call it on every path, before anything is written: the id first, the row
    after. *account* is the id, or an instance of the user model, or ``None``
    for nobody; any other object names no account. *authenticator* is the
    calling class instance: with it, a request in which it recognised nobody is
    left to the later classes when each of them compares or reads the Django
    session; without it such a request is refused at once.

    Raises :class:`ExpectedAccountRefused` (409, or 400 for a value that is not
    an account id), or ``NotAuthenticated`` when nobody is recognised and the
    request carries a credential of the named account. Without the header it
    does nothing.

    A WebSocket middleware of the host's own passes its ASGI *scope* as
    *request* and closes with ``close_code`` of the exception.
    """
    socket = isinstance(request, dict)
    if socket:
        from .channels import _expected_account

        expected = _expected_account(request)
    else:
        expected = read_expected_account(request)
    if expected is None:
        return
    if not getattr(account, "is_authenticated", account is not None):
        if socket:
            raise account_mismatch()
        settle_nobody(request, authenticator, expected)
        return
    if _id_of(account, expected) != expected:
        raise account_mismatch()


def authenticator_answers(view_func) -> bool:
    """Does *view_func* declare ``JWTCookieAuthentication`` as the class that
    authenticates it first? A view that answers from its own ``dispatch`` or
    ``initial`` is not recognised."""
    from rest_framework.views import APIView

    from .authentication import JWTCookieAuthentication

    view = getattr(view_func, "cls", None)
    if not (isinstance(view, type) and issubclass(view, APIView)):
        return False
    if (
        view.get_authenticators is not APIView.get_authenticators
        or view.perform_authentication is not APIView.perform_authentication
    ):
        return False
    initkwargs = getattr(view_func, "initkwargs", None) or {}
    for entry in initkwargs.get("authentication_classes", view.authentication_classes):
        if isinstance(entry, type) and issubclass(entry, JWTCookieAuthentication):
            return entry.authenticate is JWTCookieAuthentication.authenticate
        if not _reads_the_session(entry):
            return False
    return False


def delegated_view(request, view_func) -> bool:
    """Does *request* carry a delegated token that is admitted here and now
    (accepted, valid, in scope, alone), for a view that authenticates with
    ``JWTCookieAuthentication``? The middleware does not authenticate such a
    token, so the view's authenticator has to be reached."""
    from .authentication import JWTCookieAuthentication
    from .delegation import DelegationRefused, DelegationScopeDenied, is_delegated_token

    if not is_delegated_token(_presented_tokens(request)[0]):
        return False
    if not authenticator_answers(view_func):
        return False
    try:
        return JWTCookieAuthentication()._delegated_admission(request) is not None
    except (DelegationRefused, DelegationScopeDenied):
        return False


@lru_cache(maxsize=None)
def _protected_view():
    from rest_framework.exceptions import NotAuthenticated
    from rest_framework.permissions import IsAuthenticated
    from rest_framework.views import APIView

    from .authentication import JWTCookieAuthentication

    class Protected(APIView):
        authentication_classes = [JWTCookieAuthentication]
        permission_classes = [IsAuthenticated]
        throttle_classes = []
        schema = None

        def initial(self, request, *args, **kwargs):
            super().initial(request, *args, **kwargs)
            raise NotAuthenticated()

        @property
        def default_response_headers(self):
            # The methods of the view that was asked for are not known here.
            headers = super().default_response_headers
            headers.pop("Allow", None)
            return headers

    return Protected.as_view()


def protected_view_response(request):
    """What a view requiring authentication answers to *request*, made by such
    a view, so that the key, the body and the host's exception handler are the
    usual ones."""
    return _protected_view()(request)


def without_cookie_cleanup(request) -> None:
    """A 409 does not say what became of the credential: the stale-cookie
    cleanup is left to the next request."""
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
        headers=refused.response_headers,
    )


def middleware_installed() -> bool:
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


def expected_account_enforced() -> bool:
    """Does this service understand the header? What the capability flag
    reports: the JWT middleware is installed, or the host states it with
    ``STAPEL_EXPECTED_ACCOUNT_CHECKED = True`` (default off).

    It does not say that every address compares: see
    :mod:`~stapel_core.django.jwt.expected_account_checks` for what is named.
    """
    from django.conf import settings

    return middleware_installed() or getattr(settings, STATED_SETTING, False) is True


__all__ = [
    "EXPECTED_ACCOUNT_CAPABILITY",
    "EXPECTED_ACCOUNT_HEADER",
    "EXPECTED_ACCOUNT_QUERY_PARAM",
    "ExpectedAccountRefused",
    "enforce_expected_account",
    "expected_account_enforced",
    "parse_expected_account",
    "read_expected_account",
]
