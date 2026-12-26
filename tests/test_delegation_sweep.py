"""Every credential path in the package, classified; delegated tokens refused off the one door.

(a) An AST walk over the package's own sources finds every call of a token
    verifier or decoder (``validate_token``, ``validate_access_token``,
    ``validate_refresh_token``, ``validate_delegated_token``, ``decode_token``
    and PyJWT's ``jwt.decode``). Each call site must appear in ``CLASSIFIED``
    with the number of calls it makes. A new call site fails the test until
    someone decides what a delegated token does there; a removed one fails
    until the table is pruned.

(b) Each classified path other than the DRF authentication class is exercised
    with a valid delegated token, on a service that ACCEPTS delegation (so the
    refusal is the path's own, not the opt-in's), and must refuse.

What this cannot see: verifiers outside this package (other libraries'
own ``jwt.decode`` calls) and a call made through ``getattr`` with a computed
name.
"""
import ast
from collections import Counter
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.test import RequestFactory

from stapel_core.testing import iter_own_sources

REPO = Path(__file__).resolve().parent.parent

#: Names whose call is a verification or decoding of a token.
VERIFIERS = {
    "validate_token",
    "validate_access_token",
    "validate_refresh_token",
    "validate_delegated_token",
    "decode_token",
}
#: PyJWT entry points, counted only when called on the module itself.
PYJWT_CALLS = {"decode", "decode_complete"}
PYJWT_NAMES = {"jwt", "pyjwt"}

ADMITS = "admits delegated (the one door: JWTCookieAuthentication via delegation.admit)"
ACCESS_ONLY = "access only: validate_token -> TokenManager.validate_access_token refuses the type"
REFRESH_ONLY = "refresh only: TokenManager.validate_refresh_token refuses the type"
TYPE_CHECKED = "verified decode, then the slot's own token_type is required"
PRIMITIVE = "core primitive; its callers are classified"
UNVERIFIED = "unverified read for routing, expiry or jti lookup; grants nothing"
COMPARED = "verified only to compare its account with the one the request names; admits nobody"
SIGNATURE = "asks only whether the signature verifies: is a refused handshake told why"
REVOCATION = "revocation: blacklisting a delegated token is allowed and grants nothing"

#: (path, enclosing function, callee) -> (calls, classification)
CLASSIFIED = {
    ("core/jwt_handler.py", "JWTHandler.decode_token", "decode"): (1, PRIMITIVE),
    ("core/jwt_handler.py", "JWTHandler.is_token_expired", "decode_token"): (1, UNVERIFIED),
    ("core/jwt_handler.py", "JWTHandler.get_token_expiration", "decode_token"): (1, UNVERIFIED),
    ("core/jwt_handler.py", "JWTHandler.validate_token_type", "decode_token"): (1, UNVERIFIED),
    ("core/token_manager.py", "TokenManager.get_token_jti", "decode_token"): (1, UNVERIFIED),
    ("core/token_manager.py", "TokenManager.validate_access_token", "decode_token"): (1, PRIMITIVE),
    ("core/token_manager.py", "TokenManager.validate_refresh_token", "decode_token"): (1, PRIMITIVE),
    ("core/token_manager.py", "TokenManager.validate_delegated_token", "decode_token"): (1, PRIMITIVE),
    ("core/token_manager.py", "TokenManager.refresh_access_token", "validate_refresh_token"): (1, REFRESH_ONLY),
    ("django/jwt/provider.py", "JWTProvider.validate_token", "validate_access_token"): (1, PRIMITIVE),
    ("django/jwt/provider.py", "JWTProvider.validate_delegated_token", "validate_delegated_token"): (1, PRIMITIVE),
    ("django/jwt/provider.py", "JWTProvider.refresh_access_token", "validate_refresh_token"): (1, REFRESH_ONLY),
    ("django/jwt/provider.py", "JWTProvider.refresh_access_token", "decode_token"): (2, REFRESH_ONLY),
    ("django/jwt/provider.py", "JWTProvider.blacklist_token", "decode_token"): (1, REVOCATION),
    ("django/jwt/authentication.py", "JWTCookieAuthentication._authenticate", "validate_token"): (1, ACCESS_ONLY),
    ("django/jwt/delegation.py", "admit", "validate_delegated_token"): (1, ADMITS),
    ("django/jwt/delegation.py", "is_delegated_token", "decode_token"): (1, UNVERIFIED),
    ("django/jwt/expected_account.py", "tokens_claim", "decode_token"): (1, UNVERIFIED),
    ("django/jwt/expected_account.py", "_token_is_current", "validate_token"): (1, ACCESS_ONLY),
    ("django/jwt/expected_account.py", "tokens_were_issued_to", "decode_token"): (1, COMPARED),
    ("django/jwt/middleware.py", "JWTAuthMiddleware._authenticate", "validate_token"): (2, ACCESS_ONLY),
    ("django/jwt/backends.py", "JWTAuthBackend.authenticate", "validate_token"): (1, ACCESS_ONLY),
    ("django/jwt/channels.py", "_authenticate_token", "validate_token"): (1, ACCESS_ONLY),
    ("django/jwt/channels.py", "_signed_by_the_issuer", "decode_token"): (1, SIGNATURE),
    ("django/jwt/claims.py", "_verified_claims", "validate_token"): (1, ACCESS_ONLY),
    ("django/jwt/views.py", "_usable", "decode_token"): (1, TYPE_CHECKED),
    ("django/jwt/views.py", "_bearer_of_the_same_user", "validate_token"): (1, ACCESS_ONLY),
    ("django/jwt/views.py", "_bearer_of_the_same_user", "validate_refresh_token"): (1, REFRESH_ONLY),
}


def _call_sites() -> Counter:
    found: Counter = Counter()
    for source in iter_own_sources(REPO):
        rel = source.relative_to(REPO).as_posix()
        if rel.startswith("tests/"):
            continue
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=rel)
        stack: list = []

        def visit(node):
            named = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            if named:
                stack.append(node.name)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                receiver = node.func.value
                hit = attr in VERIFIERS or (
                    attr in PYJWT_CALLS
                    and isinstance(receiver, ast.Name)
                    and receiver.id in PYJWT_NAMES
                )
                if hit:
                    found[(rel, ".".join(stack) or "<module>", attr)] += 1
            for child in ast.iter_child_nodes(node):
                visit(child)
            if named:
                stack.pop()

        visit(tree)
    return found


class TestEveryCredentialPathIsClassified:
    def test_walk_saw_the_subject(self):
        found = _call_sites()
        # The walk must see the known core verifiers, or it proves nothing.
        assert sum(found.values()) >= len(CLASSIFIED), found
        assert ("django/jwt/middleware.py", "JWTAuthMiddleware._authenticate", "validate_token") in found

    def test_no_unclassified_call_site(self):
        found = _call_sites()
        expected = Counter({key: calls for key, (calls, _) in CLASSIFIED.items()})
        new = {k: v for k, v in found.items() if expected.get(k) != v}
        stale = {k: v for k, v in expected.items() if found.get(k) != v}
        assert not new and not stale, (
            "Credential call sites changed. Decide what a delegated token does at "
            f"each and update CLASSIFIED.\n  found but not classified (or count "
            f"differs): {new}\n  classified but not found: {stale}"
        )

    def test_only_the_admission_function_accepts_the_type(self):
        admitting = [k for k, (_, c) in CLASSIFIED.items() if c == ADMITS]
        assert admitting == [("django/jwt/delegation.py", "admit", "validate_delegated_token")]

    def test_mint_roster(self):
        """Inside this package only the provider mints delegated tokens."""
        callers = set()
        for source in iter_own_sources(REPO):
            rel = source.relative_to(REPO).as_posix()
            if rel.startswith("tests/"):
                continue
            for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("create_delegated_token", "generate_delegated_token")
                ):
                    callers.add((rel, node.func.attr))
        assert callers == {("django/jwt/provider.py", "generate_delegated_token")}


# ---------------------------------------------------------------------------
# (b) Every non-DRF path refuses a delegated token
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def provider():
    from stapel_core.django.jwt.provider import jwt_provider

    jwt_provider.reset()
    yield jwt_provider
    jwt_provider.reset()


@pytest.fixture(autouse=True)
def accept(settings):
    """The service opts in, so each refusal below is the path's own."""
    settings.STAPEL_DELEGATION = {
        "ACCEPT": True,
        "SCOPES": {"items.read": {"paths": [r"/api/items"]}},
    }


@pytest.fixture
def user(db):
    return get_user_model().objects.create(username="swept", email="swept@example.com")


@pytest.fixture
def token(provider, user):
    return provider.create_delegated_token(
        user, scope="items.read", actor="client-1", session_id="sess-1"
    )


def _session_request(path="/api/items", **extra):
    from django.contrib.auth.models import AnonymousUser
    from django.contrib.sessions.backends.cache import SessionStore

    req = RequestFactory().get(path, **extra)
    req.session = SessionStore()
    req.user = AnonymousUser()
    return req


@pytest.mark.django_db
class TestNonDrfPathsRefuse:
    def test_the_token_is_admissible_at_the_door(self, token, provider):
        """Control: the same token passes the one door, so refusals below are real."""
        assert provider.validate_delegated_token(token) is not None

    def test_validate_token(self, provider, token):
        assert provider.validate_token(token) is None
        assert provider.manager.validate_access_token(token) is None

    def test_middleware_header(self, token, settings):
        from stapel_core.django.jwt.middleware import JWTAuthMiddleware

        req = _session_request(HTTP_AUTHORIZATION=f"Bearer {token}")
        JWTAuthMiddleware(lambda r: HttpResponse()).process_request(req)
        assert not req.user.is_authenticated
        assert "_auth_user_id" not in req.session

    def test_middleware_cookie_and_refresh(self, token, settings):
        from stapel_core.django.jwt.middleware import JWTAuthMiddleware
        from stapel_core.django.jwt.utils import jwt_cookie_names

        settings.JWT_REFRESH_ALLOWED = True
        access_name, refresh_name = jwt_cookie_names()
        req = _session_request()
        req.COOKIES = {access_name: token, refresh_name: token}
        JWTAuthMiddleware(lambda r: HttpResponse()).process_request(req)
        assert not req.user.is_authenticated
        assert not getattr(req, "_jwt_refreshed", False)
        assert "_auth_user_id" not in req.session

    def test_refresh_mint(self, provider, token):
        assert provider.refresh_access_token(token) is None

    def test_django_backend(self, token):
        from django.contrib.auth import authenticate

        from stapel_core.django.jwt.backends import JWTAuthBackend

        assert JWTAuthBackend().authenticate(None, jwt_token=token) is None
        backends = ["stapel_core.django.jwt.backends.JWTAuthBackend"]
        from django.test import override_settings

        with override_settings(AUTHENTICATION_BACKENDS=backends):
            assert authenticate(None, jwt_token=token) is None

    def test_channels(self, token):
        from stapel_core.django.jwt.channels import _authenticate_cookie, _authenticate_token

        assert _authenticate_token(token) == (None, None)
        assert _authenticate_cookie(token, token) == (None, None, None)

    def test_claims_reader(self, token, user):
        from stapel_core.django.jwt.claims import request_session_id, request_token_claims

        req = RequestFactory().get("/api/items", HTTP_AUTHORIZATION=f"Bearer {token}")
        req.user = user
        assert request_token_claims(req) is None
        assert request_session_id(req) is None

    def test_status_view(self, token):
        """The session-status endpoint reports a delegated token as not valid."""
        import json

        from stapel_core.django.jwt.utils import jwt_cookie_names
        from stapel_core.django.jwt.views import JWTStatusView

        access_name, refresh_name = jwt_cookie_names()
        for cookies in ({access_name: token}, {access_name: token, refresh_name: token}):
            req = RequestFactory().get("/api/v1/jwt/status/")
            req.COOKIES = cookies
            from django.contrib.auth.models import AnonymousUser

            req.user = AnonymousUser()
            body = json.loads(JWTStatusView.as_view()(req).content)
            assert body["tokens"]["access_token_valid"] is False
            assert body["tokens"]["refresh_token_valid"] is False
            assert body["authenticated"] is False

        req = RequestFactory().get("/api/v1/jwt/status/", HTTP_AUTHORIZATION=f"Bearer {token}")
        from django.contrib.auth.models import AnonymousUser

        req.user = AnonymousUser()
        body = json.loads(JWTStatusView.as_view()(req).content)
        assert body["tokens"]["access_token_valid"] is False

    def test_status_view_still_reports_a_real_pair(self, provider, user):
        """Control: the type check does not refuse what it should accept."""
        import json

        from django.contrib.auth.models import AnonymousUser

        from stapel_core.django.jwt.utils import jwt_cookie_names, serialize_user_to_jwt_data
        from stapel_core.django.jwt.views import JWTStatusView

        access, refresh = provider.create_tokens_from_data(serialize_user_to_jwt_data(user))
        access_name, refresh_name = jwt_cookie_names()
        req = RequestFactory().get("/api/v1/jwt/status/")
        req.COOKIES = {access_name: access, refresh_name: refresh}
        req.user = AnonymousUser()
        body = json.loads(JWTStatusView.as_view()(req).content)
        assert body["tokens"]["access_token_valid"] is True
        assert body["tokens"]["refresh_token_valid"] is True
        # A swapped pair is not valid in either slot.
        req = RequestFactory().get("/api/v1/jwt/status/")
        req.COOKIES = {access_name: refresh, refresh_name: access}
        req.user = AnonymousUser()
        body = json.loads(JWTStatusView.as_view()(req).content)
        assert body["tokens"]["access_token_valid"] is False
        assert body["tokens"]["refresh_token_valid"] is False

    def test_revocation_accepts_it(self, provider, token):
        """Classified REVOCATION: a delegated token can be blacklisted, and then dies."""
        assert provider.blacklist_token(token) is True
        assert provider.validate_delegated_token(token) is None


class TestOnlyOneModuleImportsPyJWT:
    def test_only_jwt_handler_imports_jwt(self):
        """A bare-name decode needs the module; only the handler may import it."""
        importers = set()
        for source in iter_own_sources(REPO):
            rel = source.relative_to(REPO).as_posix()
            if rel.startswith("tests/"):
                continue
            for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    if any(a.name == "jwt" or a.name.startswith("jwt.") for a in node.names):
                        importers.add(rel)
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    if node.module == "jwt" or node.module.startswith("jwt."):
                        importers.add(rel)
        assert importers == {"core/jwt_handler.py"}, importers


# ---------------------------------------------------------------------------
# HTTP-level: refresh, logout and the middleware's refresh path
# ---------------------------------------------------------------------------

pytest_urls = pytest.mark.urls("tests.delegation_urls")


@pytest.mark.django_db
@pytest_urls
class TestRefreshAndLogoutViews:
    def test_refresh_view_mints_nothing(self, settings, token):
        from django.test import Client

        from stapel_core.django.jwt.utils import jwt_cookie_names

        settings.JWT_REFRESH_ALLOWED = True
        client = Client()
        client.cookies[jwt_cookie_names()[1]] = token
        resp = client.post("/auth/refresh")
        assert resp.status_code == 401
        assert "access_token" not in resp.json()
        assert not set(jwt_cookie_names()) & set(resp.cookies)

    def test_logout_view_only_blacklists_that_token(self, provider, token, user):
        from django.test import Client

        from stapel_core.django.jwt.utils import jwt_cookie_names, serialize_user_to_jwt_data

        access, refresh = provider.create_tokens_from_data(serialize_user_to_jwt_data(user))
        other = provider.create_delegated_token(
            user, scope="items.read", actor="client-2", session_id="sess-2"
        )
        from django.test import override_settings

        with override_settings(
            SESSION_ENGINE="django.contrib.sessions.backends.cache",
            MIDDLEWARE=[
                "django.contrib.sessions.middleware.SessionMiddleware",
                "django.contrib.auth.middleware.AuthenticationMiddleware",
                "stapel_core.django.jwt.middleware.JWTAuthMiddleware",
                "django.middleware.common.CommonMiddleware",
            ],
        ):
            resp = Client().post("/auth/logout", HTTP_AUTHORIZATION=f"Bearer {token}")
        assert resp.status_code == 200
        assert "access_token" not in resp.json()
        for name in jwt_cookie_names():
            if name in resp.cookies:  # only deletions, never a value
                assert resp.cookies[name].value == ""
        assert provider.validate_delegated_token(token) is None
        assert provider.validate_delegated_token(other) is not None
        assert provider.validate_token(access) is not None
        assert provider.refresh_access_token(refresh) is not None


@pytest.mark.django_db
@pytest_urls
class TestMiddlewareWithRefreshAllowed:
    STACK = dict(
        SESSION_ENGINE="django.contrib.sessions.backends.cache",
        MIDDLEWARE=[
            "django.contrib.sessions.middleware.SessionMiddleware",
            "django.contrib.auth.middleware.AuthenticationMiddleware",
            "stapel_core.django.jwt.middleware.JWTAuthMiddleware",
            "django.middleware.common.CommonMiddleware",
        ],
    )

    def _assert_anonymous_no_cookies(self, resp, settings):
        from stapel_core.django.jwt.utils import jwt_cookie_names

        assert resp.status_code == 200
        assert resp.json() == {"authenticated": False}
        set_cookies = {k for k, v in resp.cookies.items() if v.value}
        assert not set_cookies & (set(jwt_cookie_names()) | {settings.SESSION_COOKIE_NAME})

    def test_header(self, settings, token):
        from django.test import Client, override_settings

        settings.JWT_REFRESH_ALLOWED = True
        with override_settings(**self.STACK):
            resp = Client().get("/plain/whoami", HTTP_AUTHORIZATION=f"Bearer {token}")
            self._assert_anonymous_no_cookies(resp, settings)

    def test_cookies(self, settings, token):
        from django.test import Client, override_settings

        from stapel_core.django.jwt.utils import jwt_cookie_names

        settings.JWT_REFRESH_ALLOWED = True
        with override_settings(**self.STACK):
            client = Client()
            access_name, refresh_name = jwt_cookie_names()
            client.cookies[access_name] = token
            client.cookies[refresh_name] = token
            self._assert_anonymous_no_cookies(client.get("/plain/whoami"), settings)

    def test_control_access_token_is_authenticated(self, settings, provider, user):
        """Control: the same stack authenticates a first-party token."""
        from django.test import Client, override_settings

        from stapel_core.django.jwt.utils import serialize_user_to_jwt_data

        access, _ = provider.create_tokens_from_data(serialize_user_to_jwt_data(user))
        settings.JWT_REFRESH_ALLOWED = True
        with override_settings(**self.STACK):
            resp = Client().get("/plain/whoami", HTTP_AUTHORIZATION=f"Bearer {access}")
            assert resp.json() == {"authenticated": True}
