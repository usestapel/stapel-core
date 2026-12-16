"""Delegated tokens: read-only, scope-limited access on behalf of a user.

A third-party resource server (for example a service that answers questions
about a user's data) holds a token that speaks for a user but must not be that
user. The token is a JWT with ``token_type: "delegated"``, a ``scope``, an
actor (``act.sub``), the issuer's session (``sid``) and a short lifetime.

Where it is accepted, and where it is not:

* Every existing verifier calls ``jwt_provider.validate_token``, which reaches
  ``TokenManager.validate_access_token`` and refuses any type but ``access``.
  The JWT middleware (so no ``login()`` and no session cookie), the Django
  auth backend, channels and the claims reader therefore refuse a delegated
  token without knowing it exists.
* It is admitted in exactly one place,
  :class:`~stapel_core.django.jwt.authentication.JWTCookieAuthentication`,
  through :func:`admit`, and only when ALL of these hold:

  - the service opted in: ``STAPEL_DELEGATION["ACCEPT"] = True`` (default
    off: 401);
  - the token came in the ``Authorization`` header, with no first-party
    credential cookie beside it (otherwise 401);
  - it verifies (signature, expiry, jti blacklist, user ban), carries
    ``scope``, ``act.sub``, ``sid`` and ``user_id``, and lives no longer than
    ``MAX_LIFETIME_SECONDS`` (otherwise 401);
  - its claims carry no ``staff_roles``, every flag present (``is_staff``,
    ``is_superuser``, ``is_anonymous``, ``is_active``) is a real bool, and
    none asserts staff, superuser, anonymous or inactive (otherwise 401);
  - a local user row already exists for ``user_id`` and is not staff,
    superuser, anonymous or inactive (otherwise 401). The row is read with a
    plain lookup and never written: no claim sync, no shadow-row creation,
    no re-key, no ``staff_roles`` stamped on the request user;
  - the method is GET or HEAD and the routed path matches a rule of one of
    the token's scopes configured on this service (otherwise 403
    ``error.403.delegation_scope``).

  Success authenticates the request as ``(user, Delegation)``, so
  ``request.auth`` carries the :class:`Delegation`.

Path rules are regular expressions matched with ``re.fullmatch`` against
``request.path_info`` — the string Django's URL resolver routes on (without
``SCRIPT_NAME``, without the query string, already percent-decoded by the
server). A path longer than 2048 characters, or with an empty, ``.`` or ``..``
segment, a backslash, a literal ``%`` (double encoding) or a control character
is refused before any rule is tried. Rules are operator-trusted: nothing
detects a catastrophically backtracking expression, the length cap bounds the
input a token holder can feed one.

Request context. :func:`admit` also records the delegation in a context
variable, read with :func:`current_delegation` / :func:`is_delegated` by code
that has no request object (the workspace membership lookups in
``stapel_core.django.workspaces`` are the first consumer). It lives in a scope
of one top-level request, and narrowing is sticky:

* a ``request_started`` from a server handler (``WSGIHandler``,
  ``ASGIHandler`` and their subclasses) opens a fresh scope, dropping
  whatever the context held; that handler's ``request_finished`` ends it;
* once anything is admitted delegated inside a scope, the scope stays
  delegated until it ends: a nested request (the test client called from a
  view) inherits it, a nested first-party request does not clear it, a
  nested delegated admission replaces the identity (most recent wins). A
  first-party view that dispatches a delegated sub-request is delegated for
  the rest of its request;
* a test-client start nests into the open scope (or opens one) and stamps
  the environ / ASGI scope of the request it builds. A ``request_finished``
  with no handler is a test-client end only while a test-client start is
  open on the scope and ``close_old_connections`` is disconnected (the test
  client does both); any other (an ``HttpResponse.close()`` inside a view)
  and any signal from an unknown sender are ignored;
* an admission of a request the test client did not build pins the scope:
  a test-client end never ends it, only a server-handler start or finish, or
  the end of its thread or task context. An admission outside any request
  opens such a scope and, in a process where no server handler has started
  a request, logs one WARNING: delegated tokens must not be authenticated
  outside a request;
* a server handler called in-process from a view resets the outer scope:
  dispatch through the test client or a plain view call instead;
* on Django 5.2 the ASGI handler's signals run in a copy of the request's
  context: there the scope is opened by the admission, pinned, and bounded
  by the request's task. Background work spawned from a delegated request
  shares the scope and stays narrowed for its lifetime;
* missing context means first-party: before DRF authentication ran, in a
  thread the request started (unless it copies the context), outside a
  request.

Access records. :class:`DelegationAccessMiddleware` (in
``delegation_access``) publishes one event per admitted delegated request and
per scope refusal when ``ACCESS_TOPIC`` is set.

Settings (``STAPEL_DELEGATION``)::

    STAPEL_DELEGATION = {
        "ACCEPT": True,
        "SCOPES": {"files.read": {"paths": [r"/api/files", r"/api/files/[0-9a-f-]{36}"]}},
        "MAX_LIFETIME_SECONDS": 300,
        "ACCESS_TOPIC": None,           # bus topic for access records; None = off
        "ACCESS_QUERY_KEYS": [],        # query keys an access record may carry
    }
"""
from __future__ import annotations

import logging
import re
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

from django.core.signals import request_finished, request_started
from rest_framework import exceptions

from stapel_core.conf import AppSettings
from stapel_core.core.jwt_handler import (
    DELEGATED_TOKEN_TYPE,
    DELEGATION_ACTOR_CLAIM,
    DELEGATION_SCOPE_CLAIM,
    SESSION_CLAIM,
)
from stapel_core.django.api.errors import ERR_403_DELEGATION_SCOPE

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_MAX_LIFETIME_SECONDS",
    "DELEGATION_SAFE_METHODS",
    "Delegation",
    "DelegationRefused",
    "DelegationScopeDenied",
    "admit",
    "current_delegation",
    "delegation_max_lifetime",
    "delegation_settings",
    "is_delegated",
    "is_read_only",
    "path_allowed",
    "privileged_reason",
    "request_delegation",
    "scope_rules",
]

DEFAULT_MAX_LIFETIME_SECONDS = 300

delegation_settings = AppSettings(
    "STAPEL_DELEGATION",
    defaults={
        # Does this service admit delegated tokens at all? Off by default:
        # a service that never opted in answers 401 to every one.
        "ACCEPT": False,
        # {scope name: {"paths": [regex, ...]}}. A rule is matched with
        # re.fullmatch against request.path_info.
        "SCOPES": {},
        # Ceiling for minting (clamp) and for verifying (exp - iat).
        "MAX_LIFETIME_SECONDS": DEFAULT_MAX_LIFETIME_SECONDS,
        # Bus topic for access records (DelegationAccessMiddleware); None
        # publishes nothing.
        "ACCESS_TOPIC": None,
        # Query keys an access record may carry (UUID or integer values only).
        "ACCESS_QUERY_KEYS": [],
    },
    # Each key decides who may read what, or what a record of it holds; none
    # of them may come from a container's environment.
    no_env=(
        "ACCEPT", "SCOPES", "MAX_LIFETIME_SECONDS",
        "ACCESS_TOPIC", "ACCESS_QUERY_KEYS",
    ),
    # Only a real True admits delegated tokens; "true" is E005, not a yes.
    literal_bools=("ACCEPT",),
)

#: The only methods a delegated token may use. OPTIONS is left out on
#: purpose: DRF's metadata answer lists the write actions the principal is
#: permitted to perform, which is more than an anonymous OPTIONS shows.
DELEGATION_SAFE_METHODS = frozenset({"GET", "HEAD"})

#: Attribute on the Django ``HttpRequest`` carrying the admitted delegation.
_REQUEST_ATTR = "_stapel_delegation"

#: Attribute on the Django ``HttpRequest`` carrying a verified delegation that
#: was refused 403 by scope (method or path). Read by the access records only;
#: nothing grants access on it.
_REFUSED_ATTR = "_stapel_delegation_refused"

#: The scope of the top-level request served in this context (see
#: :class:`_Scope`), or ``None`` outside one.
_CURRENT: ContextVar[Optional["_Scope"]] = ContextVar(
    "stapel_current_delegation", default=None
)


@dataclass(frozen=True)
class Delegation:
    """What an admitted delegated token allows; carried in ``request.auth``."""

    user_id: str
    scopes: Tuple[str, ...]
    actor: str
    session_id: str
    jti: str
    expires_at: int

    @property
    def read_only(self) -> bool:
        return True


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class DelegationScopeDenied(exceptions.PermissionDenied):
    """403: the token is good, the request is outside what it delegates."""

    default_detail = "This delegated access does not cover this request."
    default_code = ERR_403_DELEGATION_SCOPE


class DelegationRefused(exceptions.AuthenticationFailed):
    """401: a delegated credential this service will not authenticate."""

    default_detail = "Delegated credential refused."


def _refuse(reason: str, request=None):
    logger.warning(
        "Delegated token refused (401) - %s - path=%s",
        reason,
        getattr(request, "path", "?"),
    )
    raise DelegationRefused()


def _deny(reason: str, request=None):
    logger.warning(
        "Delegated token out of scope (403) - %s - method=%s path=%s",
        reason,
        getattr(request, "method", "?"),
        getattr(request, "path", "?"),
    )
    raise DelegationScopeDenied()


# ---------------------------------------------------------------------------
# Settings readers
# ---------------------------------------------------------------------------


def delegation_accepted() -> bool:
    """``STAPEL_DELEGATION["ACCEPT"]`` — only a real ``True`` opens it."""
    return delegation_settings.ACCEPT is True


def delegation_max_lifetime() -> int:
    """The lifetime ceiling in seconds; an unusable value means the default."""
    value = delegation_settings.MAX_LIFETIME_SECONDS
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return DEFAULT_MAX_LIFETIME_SECONDS
    return value


def scope_rules() -> Dict[str, Tuple[str, ...]]:
    """``{scope name: (path regex, ...)}`` as configured; malformed entries dropped."""
    raw = delegation_settings.SCOPES
    if not isinstance(raw, Mapping):
        return {}
    rules: Dict[str, Tuple[str, ...]] = {}
    for name, spec in raw.items():
        if not isinstance(name, str) or not isinstance(spec, Mapping):
            continue
        paths = spec.get("paths")
        if isinstance(paths, str) or not isinstance(paths, Iterable):
            continue
        rules[name] = tuple(p for p in paths if isinstance(p, str))
    return rules


_COMPILED: Dict[str, Optional[re.Pattern]] = {}


def _compiled(rule: str) -> Optional[re.Pattern]:
    if rule not in _COMPILED:
        try:
            _COMPILED[rule] = re.compile(rule)
        except re.error:
            _COMPILED[rule] = None  # E002 reports it at boot
    return _COMPILED[rule]


# ---------------------------------------------------------------------------
# Predicates
# ---------------------------------------------------------------------------


#: Flags a delegated token may carry, each only as a real bool.
PRIVILEGE_FLAGS = ("is_staff", "is_superuser", "is_anonymous", "is_active")

#: Longest routed path a delegated request may use. Rules are operator-trusted
#: regular expressions; the cap bounds what a token holder can feed them.
MAX_PATH_LENGTH = 2048


def claims_refusal(claims: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Why these claims may not be delegated, or ``None``.

    A ``staff_roles`` claim of any value, a flag that is present but not a
    bool, or a privileged/anonymous/inactive flag refuses.
    """
    if not claims:
        return None
    if "staff_roles" in claims:
        return "staff_roles claim"
    for flag in PRIVILEGE_FLAGS:
        if flag in claims and not isinstance(claims[flag], bool):
            return f"non-bool {flag} claim"
    return privileged_reason(claims)


def privileged_reason(claims: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Which privilege these claims or this user row assert, or ``None``.

    Plain truthiness, so a non-bool truthy value counts as asserted.
    """
    if not claims:
        return None
    get = claims.get if isinstance(claims, Mapping) else (
        lambda key, default=None: getattr(claims, key, default)
    )
    if get("is_superuser", False):
        return "superuser"
    if get("is_staff", False):
        return "staff"
    if get("is_anonymous", False):
        return "anonymous"
    if not get("is_active", True):
        return "inactive"
    return None


def _stored_user(uid) -> Tuple[Optional[Any], Optional[str]]:
    """The existing local row for *uid*, read and never written.

    The first-party resolver (``get_or_create_user_from_jwt``) also syncs the
    row from the claims and may re-key it; neither may happen on behalf of a
    delegated token. No row is a refusal in both modes: a delegated request
    does not create users.
    """
    from .utils import _create_users_from_token, _deactivated, _get_user_model, _tombstoned

    if _create_users_from_token():
        if _tombstoned(uid):
            return None, "deleted at the issuer"
        if _deactivated(uid):
            return None, "deactivated at the issuer"
    try:
        user = _get_user_model().objects.filter(pk=uid).first()
    except Exception as exc:  # a malformed id for this primary key type
        return None, f"user id unreadable ({type(exc).__name__})"
    if user is None:
        return None, "no local user row (a delegated request creates none)"
    reason = privileged_reason(user)
    if reason:
        return None, f"{reason} principal in the local user row"
    return user, None


def _canonical(path: str) -> bool:
    """Is *path* free of the shapes a rule could be fooled by?"""
    if not isinstance(path, str) or not path.startswith("/"):
        return False
    if len(path) > MAX_PATH_LENGTH:
        return False
    if "\\" in path or "%" in path:
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path):
        return False
    segments = path.split("/")[1:]
    # An empty segment anywhere but the very end is a "//".
    for index, segment in enumerate(segments):
        if segment in (".", ".."):
            return False
        if segment == "" and index != len(segments) - 1:
            return False
    return True


def path_allowed(path: str, scopes: Iterable[str]) -> bool:
    """Does *path* fully match a configured rule of one of *scopes*?"""
    if not _canonical(path):
        return False
    rules = scope_rules()
    for name in scopes:
        for rule in rules.get(name, ()):
            pattern = _compiled(rule)
            if pattern is not None and pattern.fullmatch(path):
                return True
    return False


def _scopes_of(claim: Any) -> Tuple[str, ...]:
    if not isinstance(claim, str):
        return ()
    return tuple(sorted({s for s in claim.split() if s}))


def _routed_path(http_request) -> str:
    """The string Django's resolver routes on."""
    return getattr(http_request, "path_info", None) or ""


# ---------------------------------------------------------------------------
# Admission
# ---------------------------------------------------------------------------


def admit(request, token: str):
    """Admit *token* from the Authorization header, or raise.

    Returns ``(user, Delegation)``. Raises ``DelegationRefused`` (401) or
    ``DelegationScopeDenied`` (403). Called only by
    ``JWTCookieAuthentication.authenticate``.
    """
    from .provider import jwt_provider

    http = getattr(request, "_request", request)

    if not delegation_accepted():
        _refuse("service does not accept delegated tokens", http)

    payload = jwt_provider.validate_delegated_token(token)
    if not payload:
        _refuse("token invalid, expired, revoked or user banned", http)

    scopes = _scopes_of(payload.get(DELEGATION_SCOPE_CLAIM))
    actor = payload.get(DELEGATION_ACTOR_CLAIM)
    actor_sub = actor.get("sub") if isinstance(actor, Mapping) else None
    sid = payload.get(SESSION_CLAIM)
    user_id = payload.get("user_id")
    if not scopes:
        _refuse("no scope claim", http)
    if not isinstance(actor_sub, str) or not actor_sub.strip():
        _refuse("no act.sub claim", http)
    if not isinstance(sid, str) or not sid.strip():
        _refuse("no sid claim", http)
    if not user_id:
        _refuse("no user_id claim", http)

    try:
        lifetime = int(payload["exp"]) - int(payload["iat"])
    except (TypeError, ValueError, KeyError):
        _refuse("unreadable exp/iat", http)
    if lifetime <= 0 or lifetime > delegation_max_lifetime():
        _refuse(f"lifetime {lifetime}s exceeds this service's ceiling", http)

    reason = claims_refusal(payload)
    if reason:
        _refuse(f"{reason}", http)

    delegation = Delegation(
        user_id=str(user_id),
        scopes=scopes,
        actor=actor_sub.strip(),
        session_id=sid.strip(),
        jti=str(payload["jti"]),
        expires_at=int(payload["exp"]),
    )

    if http.method not in DELEGATION_SAFE_METHODS:
        _mark(http, _REFUSED_ATTR, delegation)
        _deny(f"method {http.method} is not read-only", http)
    if not path_allowed(_routed_path(http), scopes):
        _mark(http, _REFUSED_ATTR, delegation)
        _deny(f"path outside scopes {list(scopes)}", http)

    user, reason = _stored_user(user_id)
    if user is None:
        _refuse(reason, http)
    if str(user.pk) != str(user_id):
        # The primary key field coerced another spelling of the id (no dashes,
        # upper case, braces) onto this row; only the canonical form is admitted.
        _refuse("user_id claim is not the row's canonical id", http)

    _mark(http, _REQUEST_ATTR, delegation)
    _admitted(delegation, http)
    return user, delegation


def _mark(http, attr: str, delegation: Delegation) -> None:
    try:
        setattr(http, attr, delegation)
    except AttributeError:  # a request object that refuses attributes
        pass


def is_delegated_token(token: Optional[str]) -> bool:
    """Does *token* claim to be delegated? Unverified: routing only, never trust."""
    if not token:
        return False
    from .provider import jwt_provider

    payload = jwt_provider.handler.decode_token(token, verify=False)
    return bool(payload) and payload.get("token_type") == DELEGATED_TOKEN_TYPE


# ---------------------------------------------------------------------------
# Readers
# ---------------------------------------------------------------------------


def request_delegation(request) -> Optional[Delegation]:
    """The :class:`Delegation` this request was admitted under, or ``None``.

    Accepts a DRF ``Request`` (authentication runs if it has not yet) or the
    Django ``HttpRequest`` behind it.
    """
    if request is None:
        return None
    http = getattr(request, "_request", None)
    if http is not None:
        try:
            auth = request.auth
        except Exception:
            return None
        if isinstance(auth, Delegation):
            return auth
        request = http
    found = getattr(request, _REQUEST_ATTR, None)
    return found if isinstance(found, Delegation) else None


def is_read_only(request) -> bool:
    """True when the request is served under a delegated token.

    Library code with a side effect on a read path (a lazy "ensure exists"
    on a list endpoint) checks this and skips the write.
    """
    return request_delegation(request) is not None


def current_delegation() -> Optional[Delegation]:
    """The :class:`Delegation` the request being served was admitted under.

    Read from a context variable, so it needs no request object: code deep
    in a call chain (a membership lookup, a library helper) asks it directly.
    ``None`` outside a request, for a first-party request, before DRF
    authentication has run for this request, and in a thread the request
    started without copying its context.
    """
    frame = _CURRENT.get()
    return frame.delegation if frame is not None else None


def is_delegated() -> bool:
    """True while the request being served is admitted under a delegated token.

    The request-free form of :func:`is_read_only`: a library that must skip a
    write, or narrow an answer, for a delegated principal asks this instead of
    depending on which view class it runs under.
    """
    return current_delegation() is not None


# ---------------------------------------------------------------------------
# Context lifetime: one scope per top-level request, narrowing is sticky
# ---------------------------------------------------------------------------


@dataclass
class _Scope:
    """The delegation context of one top-level request.

    ``delegation`` is the most recent admission inside the scope; once set,
    nothing inside the scope clears it. ``clients`` counts the test-client
    requests seen starting inside it and not yet closed. A scope opened by a
    server handler (``server``) or holding an admission the test client did
    not build (``pinned``) is never ended by a test-client close; otherwise
    the close of its last test-client request ends it.
    """

    delegation: Optional[Delegation] = None
    clients: int = 0
    server: bool = False
    pinned: bool = False


_SERVER, _CLIENT, _UNKNOWN = "server", "client", "unknown"

#: Key stamped into the WSGI environ / ASGI scope of every request the test
#: client builds. No HTTP header maps to it.
_CLIENT_MARK = "stapel.delegation.test_client"

#: Has a server handler started a request in this process?
_server_seen = False

#: Has the "admitted outside any request" warning been logged?
_outside_warned = False


def _handler_kind(sender) -> str:
    """Who sent a request signal: a server handler, the test client, or unknown."""
    from django.core.handlers.base import BaseHandler

    if not isinstance(sender, type) or not issubclass(sender, BaseHandler):
        return _UNKNOWN
    if any(cls.__module__ == "django.test.client" for cls in sender.__mro__):
        return _CLIENT
    return _SERVER


def _test_client_closing() -> bool:
    """Is a bare ``request_finished`` the test client closing its own response?

    The test client sends it with ``sender=None`` (it never sets the
    response's handler class) and disconnects ``close_old_connections`` from
    ``request_finished`` around exactly that ``close()``. Necessary, not
    sufficient: a host may disconnect it too, and the receiver list is
    process-wide.
    """
    from django.db import close_old_connections
    from django.dispatch.dispatcher import _make_id

    key = _make_id(close_old_connections)
    try:
        connected = any(entry[0][0] == key for entry in request_finished.receivers)
    except Exception:  # an unknown receiver layout: not provably the test client
        return False
    return not connected


def _stamp(*carriers) -> None:
    for carrier in carriers:
        if isinstance(carrier, dict):
            carrier[_CLIENT_MARK] = True


def _built_by_test_client(http) -> bool:
    """Was *http* built by a test-client request (its start stamped it)?"""
    for attr in ("environ", "scope"):
        carrier = getattr(http, attr, None)
        if isinstance(carrier, Mapping) and carrier.get(_CLIENT_MARK) is True:
            return True
    return False


def _on_request_started(sender=None, **kwargs) -> None:
    global _server_seen
    kind = _handler_kind(sender)
    if kind == _SERVER:
        # A new top-level request: whatever this context held is over.
        _server_seen = True
        _CURRENT.set(_Scope(server=True))
        return
    if kind == _CLIENT:
        _stamp(kwargs.get("environ"), kwargs.get("scope"))
        scope = _CURRENT.get()
        if scope is None:
            _CURRENT.set(_Scope(clients=1))
        else:
            # Nested inside an open scope: it inherits the scope's narrowing.
            scope.clients += 1
    # An unknown sender cannot be matched to a finish: it changes nothing.


def _on_request_finished(sender=None, **kwargs) -> None:
    kind = _handler_kind(sender)
    if kind == _SERVER:
        _CURRENT.set(None)
        return
    if kind == _UNKNOWN and sender is not None:
        return
    scope = _CURRENT.get()
    # A bare finish is a test-client end only while a test-client start is
    # open on this scope; any other (a response a view made and closed) is
    # ignored.
    if scope is None or scope.clients <= 0:
        return
    if kind == _UNKNOWN and not _test_client_closing():
        return
    scope.clients -= 1
    if scope.clients == 0 and not (scope.server or scope.pinned):
        _CURRENT.set(None)


def _warn_outside_request() -> None:
    global _outside_warned
    if _outside_warned:
        return
    _outside_warned = True
    logger.warning(
        "A delegated token was admitted outside any request (no server handler "
        "has started a request in this process): its delegation stays in effect "
        "in this thread or task until the next server-handler request starts, "
        "for the life of the thread if none ever does. Delegated tokens must not "
        "be authenticated outside a request; stapel_core.testing.delegated_context() "
        "is for tests only."
    )


def _admitted(delegation: Delegation, http=None) -> None:
    """Record an admission in the current scope (opening one if none is open).

    An admission of a request the test client did not build pins the scope.
    """
    from_client = http is not None and _built_by_test_client(http)
    scope = _CURRENT.get()
    if scope is None:
        if from_client:
            # The client's start did not reach this context (Django 5.2 runs
            # async start receivers in a copy); its stamp stands for it.
            _CURRENT.set(_Scope(delegation=delegation, clients=1))
            return
        if not _server_seen:
            _warn_outside_request()
        _CURRENT.set(_Scope(delegation=delegation, pinned=True))
        return
    scope.delegation = delegation
    if not from_client:
        scope.pinned = True


# Connected at import: the variable is set only by admit() in this module, so
# the receivers exist before any request can set it.
request_started.connect(_on_request_started, dispatch_uid="stapel_delegation_clear_started")
request_finished.connect(_on_request_finished, dispatch_uid="stapel_delegation_clear_finished")


def __getattr__(name: str):
    if name == "DelegationAccessMiddleware":
        from .delegation_access import DelegationAccessMiddleware

        return DelegationAccessMiddleware
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
