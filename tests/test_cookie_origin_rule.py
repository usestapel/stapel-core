"""One origin rule for every JWT cookie that authenticates a request.

Every scenario is a real request through the session, CSRF, authentication and
JWT middleware into a view. ``STAPEL_JWT_COOKIE_CSRF`` is on unless a test says
otherwise.
"""
import uuid
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory, override_settings
from rest_framework.exceptions import PermissionDenied
from rest_framework.request import Request

from stapel_core.django.jwt.provider import (
    jwt_provider,
    register_access_observer,
    unregister_access_observer,
)
from tests.cookie_origin_urls import RAN
from tests.test_guest_flag_sync import serving

User = get_user_model()
pytestmark = pytest.mark.django_db

ACCESS, REFRESH = "stapel_jwt", "stapel_refresh_jwt"
HOST = "app.example.com"
STACK = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "stapel_core.django.jwt.middleware.CsrfExemptAPIMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "stapel_core.django.jwt.middleware.JWTAuthMiddleware",
    "stapel_core.django.jwt.middleware.ServiceAPIKeyMiddleware",
]

OWN = {"HTTP_ORIGIN": f"http://{HOST}"}
TRUSTED = {"HTTP_ORIGIN": "https://studio.example.com"}
OWN_REFERER = {"HTTP_REFERER": f"http://{HOST}/page"}
XHR = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
OTHER = {"HTTP_ORIGIN": "https://other.example.net"}
OTHER_REFERER = {"HTTP_REFERER": "https://other.example.net/page"}

EVERY_PATH = [
    "/api/with-session", "/api/session-first", "/api/session-only",
    "/api/token", "/api/open", "/api/plain", "/page/with-session"]

#: What each view answers to a write that carries no user.
WITHOUT_A_USER = [
    ("/api/with-session", 401, []), ("/api/session-first", 403, []),
    ("/api/session-only", 403, []), ("/api/token", 401, []),
    ("/api/open", 200, [None]), ("/api/plain", 200, [None]),
    ("/page/with-session", 401, [])]

proven = pytest.mark.parametrize(
    "proof", [OWN, TRUSTED, OWN_REFERER, XHR],
    ids=["own-origin", "trusted-origin", "own-referer", "xhr"])
unproven = pytest.mark.parametrize(
    "proof", [OTHER, OTHER_REFERER, {}], ids=["other-origin", "other-referer", "none"])


@pytest.fixture(autouse=True)
def service():
    RAN.clear()
    with serving(
        ROOT_URLCONF="tests.cookie_origin_urls",
        MIDDLEWARE=STACK,
        ALLOWED_HOSTS=[HOST],
        CSRF_TRUSTED_ORIGINS=["https://studio.example.com"],
        JWT_CREATE_USERS_FROM_TOKEN=False,
        JWT_REFRESH_ALLOWED=True,
        STAPEL_JWT_COOKIE_CSRF=True,
    ):
        yield


@pytest.fixture
def user():
    uid = uuid.uuid4()
    return User.objects.create_user(
        pk=uid, username=f"n{uid.hex[:12]}", email=f"{uid.hex[:8]}@example.com")


@pytest.fixture
def renewing():
    """Every access token is within the renewal threshold."""
    config = jwt_provider.handler.config
    before = config.refresh_threshold
    config.refresh_threshold = timedelta(days=365)
    yield
    config.refresh_threshold = before


@pytest.fixture
def minted():
    """The access tokens minted from a refresh token."""
    seen = []

    def observer(payload, token):
        seen.append(token)

    register_access_observer(observer)
    yield seen
    unregister_access_observer(observer)


def send(path, method="post", access=None, refresh=None, **headers):
    client = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)
    if "HTTP_X_CSRFTOKEN" in headers:
        client.cookies["csrftoken"] = headers["HTTP_X_CSRFTOKEN"]
    for name, token in ((ACCESS, access), (REFRESH, refresh)):
        if token:
            client.cookies[name] = token
    return getattr(client, method)(path, **headers)


def tokens(user):
    return jwt_provider.create_tokens(user)


class TestTheRefreshCookieOfAWrite:
    """Without a proof the write is handled as if the cookie were not there."""

    @unproven
    @pytest.mark.parametrize("extra", [
        {}, {"HTTP_AUTHORIZATION": "Bearer not-a-token"}, {"HTTP_X_API_KEY": "not-a-key"},
        {"HTTP_X_CSRFTOKEN": "a" * 32},
    ], ids=["alone", "authorization", "api-key", "csrf-token"])
    @pytest.mark.parametrize("path, status, ran", WITHOUT_A_USER)
    def test_without_a_proof_nobody_is_signed_in(
            self, user, minted, path, status, ran, extra, proof):
        response = send(path, refresh=tokens(user)[1], **extra, **proof)
        assert (response.status_code, RAN) == (status, ran)
        assert minted == []
        assert ACCESS not in response.cookies
        assert "sessionid" not in response.cookies

    @unproven
    @pytest.mark.parametrize("path, status, ran", WITHOUT_A_USER)
    def test_the_answer_is_the_one_without_the_cookie(self, user, path, status, ran, proof):
        with_cookie = send(path, refresh=tokens(user)[1], **proof)
        without = send(path, **proof)
        assert (with_cookie.status_code, with_cookie.content) == (
            without.status_code, without.content)

    @proven
    @pytest.mark.parametrize("path", [
        "/api/with-session", "/api/session-first", "/api/session-only", "/api/plain"])
    def test_with_a_proof_it_signs_in(self, user, minted, path, proof):
        response = send(path, refresh=tokens(user)[1], **proof)
        assert response.status_code == 200
        assert RAN == [str(user.pk)]
        assert minted == [response.cookies[ACCESS].value]

    @unproven
    @pytest.mark.parametrize("path", ["/api/with-session", "/api/session-first", "/api/plain"])
    def test_a_read_needs_no_proof(self, user, path, proof):
        response = send(path, method="get", refresh=tokens(user)[1], **proof)
        assert (response.status_code, RAN) == (200, [str(user.pk)])
        assert response.cookies[ACCESS].value

    @pytest.mark.parametrize("method", ["put", "patch", "delete"])
    def test_every_unsafe_method_is_a_write(self, user, method):
        response = send("/api/with-session", method=method, refresh=tokens(user)[1], **OTHER)
        assert (response.status_code, RAN) == (401, [])

    def test_a_valid_bearer_beside_it_authenticates(self, user):
        access, refresh = tokens(user)
        response = send("/api/with-session", refresh=refresh,
                        HTTP_AUTHORIZATION=f"Bearer {access}")
        assert (response.status_code, RAN) == (200, [str(user.pk)])

    def test_an_access_cookie_that_admits_nobody_beside_it(self, user):
        refresh = tokens(user)[1]
        assert send("/api/with-session", access="x.y.z", refresh=refresh,
                    **OTHER).status_code == 403
        assert send("/api/session-first", access="x.y.z", refresh=refresh,
                    **OTHER).status_code == 403
        assert RAN == []


class TestNoRenewalWithoutAProof:
    @pytest.mark.parametrize("path", EVERY_PATH)
    def test_a_refused_write_mints_nothing(self, user, renewing, minted, path):
        access, refresh = tokens(user)
        response = send(path, access=access, refresh=refresh, **OTHER)
        assert response.status_code == 403
        assert ACCESS not in response.cookies
        assert minted == []

    def test_a_write_with_a_proof_is_renewed(self, user, renewing):
        access, refresh = tokens(user)
        response = send("/api/with-session", access=access, refresh=refresh, **OWN)
        assert response.status_code == 200
        assert response.cookies[ACCESS].value

    def test_the_public_name_reaches_the_django_request(self):
        from stapel_core.django.jwt.utils import withhold_token_cookies

        http = RequestFactory().get("/")
        withhold_token_cookies(Request(http))
        assert http._jwt_skip_cookie_update is True


class TestTheRefreshAndLogoutViews:
    LOGOUT = [("/api/logout/", "post"), ("/api/logout/", "get"), ("/page/end-session/", "get")]

    @unproven
    def test_refresh_without_a_proof_issues_nothing(self, user, minted, proof):
        response = send("/api/refresh/", refresh=tokens(user)[1], **proof)
        assert response.status_code == 403
        assert minted == []
        assert ACCESS not in response.cookies

    @proven
    def test_refresh_with_a_proof_issues_a_token(self, user, proof):
        response = send("/api/refresh/", refresh=tokens(user)[1], **proof)
        assert response.status_code == 200
        assert response.json()["access_token"]
        assert response.cookies[ACCESS].value

    @unproven
    @pytest.mark.parametrize("path", ["/api/logout/", "/admin/logout/"])
    def test_a_logout_write_without_a_proof_changes_nothing(self, user, path, proof):
        refresh = tokens(user)[1]
        response = send(path, refresh=refresh, **proof)
        assert response.status_code == 403
        assert ACCESS not in response.cookies and REFRESH not in response.cookies
        assert not jwt_provider.is_blacklisted(refresh)

    @proven
    def test_a_logout_write_with_a_proof_signs_out(self, user, proof):
        refresh = tokens(user)[1]
        response = send("/api/logout/", refresh=refresh, **proof)
        assert response.status_code == 200
        assert response.cookies[REFRESH].value == ""
        assert jwt_provider.is_blacklisted(refresh)

    @unproven
    @pytest.mark.parametrize("path, status", [
        ("/api/logout/", 200), ("/page/end-session/", 200), ("/admin/logout/", 302)])
    def test_logout_by_get_asks_for_no_proof(self, user, path, status, proof):
        refresh = tokens(user)[1]
        response = send(path, method="get", refresh=refresh, **proof)
        assert response.status_code == status
        assert response.cookies[REFRESH].value == ""
        assert jwt_provider.is_blacklisted(refresh)

    def test_refresh_has_no_get_form(self, user):
        assert send("/api/refresh/", method="get", refresh=tokens(user)[1]).status_code == 405

    def test_logout_by_a_bearer_alone_needs_no_proof(self, user):
        access = tokens(user)[0]
        response = send("/api/logout/", HTTP_AUTHORIZATION=f"Bearer {access}")
        assert response.status_code == 200
        assert jwt_provider.is_blacklisted(access)

    def test_a_token_in_the_body_is_not_read(self, user):
        response = send("/api/refresh/", data={"refresh": tokens(user)[1]})
        assert response.status_code == 400

    @unproven
    def test_with_the_setting_off_no_proof_is_asked(self, user, proof):
        with override_settings(STAPEL_JWT_COOKIE_CSRF=False):
            assert send("/api/refresh/", refresh=tokens(user)[1], **proof).status_code == 200
            for path, method in self.LOGOUT:
                refresh = tokens(user)[1]
                assert send(path, method=method, refresh=refresh, **proof).status_code == 200
                assert jwt_provider.is_blacklisted(refresh)


def another_user():
    uid = uuid.uuid4()
    return User.objects.create_user(
        pk=uid, username=f"n{uid.hex[:12]}", email=f"{uid.hex[:8]}@example.com")


def bearer(token):
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def expired_access(user):
    config = jwt_provider.handler.config
    before = config.access_token_lifetime
    config.access_token_lifetime = timedelta(days=-1)
    try:
        return tokens(user)[0]
    finally:
        config.access_token_lifetime = before


CSRF = {"HTTP_X_CSRFTOKEN": "a" * 32}
unproven_twice = pytest.mark.parametrize(
    "proof", [{}, OTHER], ids=["no-origin", "other-origin"])


def token_cookies(response):
    return {name for name in (ACCESS, REFRESH) if name in response.cookies}


class TestABearerAtTheRefreshAndLogoutViews:
    """A valid bearer stands for the proof when every JWT cookie of the request
    holds a valid token of the same user; nothing else the request carries does."""

    @unproven_twice
    def test_logout_signs_out_both_tokens(self, user, proof):
        access, refresh = tokens(user)
        response = send("/api/logout/", refresh=refresh, **bearer(access), **proof)
        assert response.status_code == 200
        assert response.cookies[ACCESS].value == response.cookies[REFRESH].value == ""
        assert jwt_provider.is_blacklisted(access)
        assert jwt_provider.is_blacklisted(refresh)

    @unproven_twice
    def test_refresh_issues_a_token(self, user, minted, proof):
        access, refresh = tokens(user)
        response = send("/api/refresh/", refresh=refresh, **bearer(access), **proof)
        assert response.status_code == 200
        assert minted == [response.json()["access_token"]] == [response.cookies[ACCESS].value]

    @unproven_twice
    @pytest.mark.parametrize("path", ["/api/refresh/", "/api/logout/", "/admin/logout/"])
    def test_a_bearer_of_another_user_changes_nothing(self, user, minted, path, proof):
        access = tokens(user)[0]
        refresh = tokens(another_user())[1]
        response = send(path, refresh=refresh, **bearer(access), **proof)
        assert response.status_code == 403
        assert token_cookies(response) == set()
        assert minted == []
        assert send("/api/token", **bearer(access)).status_code == 200
        assert send("/api/refresh/", refresh=refresh, **OWN).status_code == 200

    def test_a_bearer_of_another_user_with_a_proof(self, user):
        access = tokens(user)[0]
        other = another_user()
        refresh = tokens(other)[1]
        response = send("/api/refresh/", refresh=refresh, **bearer(access), **OWN)
        assert response.status_code == 200
        assert jwt_provider.validate_token(
            response.json()["access_token"])["user_id"] == str(other.pk)
        assert send("/api/logout/", refresh=refresh, **bearer(access), **OWN).status_code == 200
        assert jwt_provider.is_blacklisted(access)
        assert jwt_provider.is_blacklisted(refresh)

    @unproven_twice
    @pytest.mark.parametrize("path", ["/api/refresh/", "/api/logout/"])
    def test_a_cookie_that_is_not_a_valid_refresh_token(self, user, minted, path, proof):
        access, refresh = tokens(user)
        for value in ("x.y.z", access):
            response = send(path, refresh=value, **bearer(access), **proof)
            assert response.status_code == 403
            assert token_cookies(response) == set()
        assert minted == []
        assert not jwt_provider.is_blacklisted(access)

    @unproven_twice
    @pytest.mark.parametrize("path", ["/api/refresh/", "/api/logout/"])
    @pytest.mark.parametrize("credential", [
        "junk", "expired", "refresh-token", "delegated", "other-scheme", "api-key"])
    def test_what_is_not_a_valid_bearer_does_not_count(
            self, user, minted, path, credential, proof):
        access, refresh = tokens(user)
        headers = {
            "junk": lambda: bearer("not-a-token"),
            "expired": lambda: bearer(expired_access(user)),
            "refresh-token": lambda: bearer(refresh),
            "delegated": lambda: bearer(jwt_provider.create_delegated_token(
                user, scope="items.read", actor="client-1", session_id="sess-1")),
            "other-scheme": lambda: {"HTTP_AUTHORIZATION": f"Basic {access}"},
            "api-key": lambda: {"HTTP_X_API_KEY": "a-key"},
        }[credential]()
        response = send(path, refresh=refresh, **headers, **proof)
        assert response.status_code == 403
        assert token_cookies(response) == set()
        assert minted == []
        assert not jwt_provider.is_blacklisted(refresh)

    @unproven_twice
    @pytest.mark.parametrize("path, removed", [
        # The middleware removes the cookies of a request with a revoked token;
        # it does not run for the path of the logout view.
        ("/api/refresh/", {ACCESS, REFRESH}), ("/api/logout/", set())])
    def test_a_revoked_bearer_does_not_count(self, user, minted, path, removed, proof):
        access, refresh = tokens(user)
        jwt_provider.blacklist_token(access)
        response = send(path, refresh=refresh, **bearer(access), **proof)
        assert response.status_code == 403
        assert token_cookies(response) == removed
        assert minted == []
        assert not jwt_provider.is_blacklisted(refresh)

    @pytest.mark.parametrize("path", ["/api/refresh/", "/api/logout/", "/admin/logout/"])
    @pytest.mark.parametrize("extra", [
        CSRF, {**CSRF, **bearer("not-a-token")}, {**CSRF, "HTTP_X_API_KEY": "a-key"},
    ], ids=["csrf-token", "junk-bearer", "api-key"])
    def test_beside_both_cookies_the_proof_is_asked(self, user, minted, path, extra):
        access, refresh = tokens(user)
        response = send(path, access=access, refresh=refresh, **extra)
        assert response.status_code == 403
        assert token_cookies(response) == set()
        assert minted == []
        assert not jwt_provider.is_blacklisted(access)
        assert not jwt_provider.is_blacklisted(refresh)

    @unproven_twice
    def test_logout_with_both_cookies_of_the_bearers_user(self, user, proof):
        # The cookies are read first: their tokens are revoked, as with a proof.
        for headers in (proof, OWN):
            header = tokens(user)[0]
            access, refresh = tokens(user)
            response = send("/api/logout/", access=access, refresh=refresh,
                            **bearer(header), **headers)
            assert response.status_code == 200
            assert response.cookies[ACCESS].value == response.cookies[REFRESH].value == ""
            assert jwt_provider.is_blacklisted(access)
            assert jwt_provider.is_blacklisted(refresh)
            assert not jwt_provider.is_blacklisted(header)

    @unproven_twice
    def test_refresh_with_both_cookies_of_the_bearers_user(self, user, minted, proof):
        access, refresh = tokens(user)
        response = send("/api/refresh/", access=access, refresh=refresh,
                        **bearer(access), **proof)
        assert response.status_code == 200
        assert minted == [response.json()["access_token"]] == [response.cookies[ACCESS].value]
        assert jwt_provider.validate_token(minted[0])["user_id"] == str(user.pk)

    def test_the_admin_logout_with_both_cookies_of_the_bearers_user(self, user):
        access, refresh = tokens(user)
        response = send("/admin/logout/", access=access, refresh=refresh,
                        **bearer(access), **CSRF)
        assert response.status_code == 302
        assert jwt_provider.is_blacklisted(access)
        assert jwt_provider.is_blacklisted(refresh)

    @unproven_twice
    @pytest.mark.parametrize("path", ["/api/refresh/", "/api/logout/", "/admin/logout/"])
    @pytest.mark.parametrize("foreign", ["access", "refresh", "both", "bearer"])
    def test_credentials_of_two_users_change_nothing(self, user, minted, path, foreign, proof):
        header = tokens(user)[0]
        access, refresh = tokens(user)
        other_access, other_refresh = tokens(another_user())
        if foreign in ("access", "both"):
            access = other_access
        if foreign in ("refresh", "both"):
            refresh = other_refresh
        if foreign == "bearer":
            header = other_access
        response = send(path, access=access, refresh=refresh,
                        **bearer(header), **CSRF, **proof)
        assert response.status_code == 403
        assert token_cookies(response) == set()
        assert minted == []
        for token in (header, access):
            assert send("/api/token", **bearer(token)).status_code == 200
        assert send("/api/refresh/", refresh=refresh, **OWN).status_code == 200

    @unproven_twice
    @pytest.mark.parametrize("path, removed", [
        ("/api/refresh/", {ACCESS, REFRESH}), ("/api/logout/", set())])
    @pytest.mark.parametrize("state", ["junk", "expired", "refresh-token", "revoked"])
    def test_an_access_cookie_that_is_not_valid(
            self, user, minted, path, removed, state, proof):
        header, refresh = tokens(user)
        access = {"junk": lambda: "x.y.z", "expired": lambda: expired_access(user),
                  "refresh-token": lambda: refresh,
                  "revoked": lambda: tokens(user)[0]}[state]()
        if state == "revoked":
            jwt_provider.blacklist_token(access)
        response = send(path, access=access, refresh=refresh, **bearer(header), **proof)
        assert response.status_code == 403
        # The middleware removes the cookies of a request with a revoked token.
        assert token_cookies(response) == (removed if state == "revoked" else set())
        assert minted == []
        assert not jwt_provider.is_blacklisted(header)
        assert not jwt_provider.is_blacklisted(refresh)

    def test_an_account_that_may_not_act_is_issued_nothing(self, user, minted):
        access, refresh = tokens(user)
        User.objects.filter(pk=user.pk).update(is_active=False)
        response = send("/api/refresh/", refresh=refresh, **bearer(access))
        assert response.status_code == 401
        assert minted == []
        assert not response.cookies[ACCESS].value

    def test_a_bearer_alone(self, user):
        access = tokens(user)[0]
        assert send("/api/refresh/", **bearer(access)).status_code == 400
        assert send("/api/logout/", **bearer(access), **OTHER).status_code == 200
        assert jwt_provider.is_blacklisted(access)

    def test_the_admin_logout_asks_for_the_csrf_token_first(self, user):
        access, refresh = tokens(user)
        assert send("/admin/logout/", refresh=refresh, **bearer(access)).status_code == 403
        assert not jwt_provider.is_blacklisted(refresh)
        assert send("/admin/logout/", refresh=refresh, **CSRF).status_code == 403
        assert not jwt_provider.is_blacklisted(refresh)
        response = send("/admin/logout/", refresh=refresh, **bearer(access), **CSRF)
        assert response.status_code == 302
        assert jwt_provider.is_blacklisted(access)
        assert jwt_provider.is_blacklisted(refresh)

    @unproven_twice
    def test_with_the_setting_off_the_bearer_is_not_compared(self, user, proof):
        with override_settings(STAPEL_JWT_COOKIE_CSRF=False):
            access = tokens(user)[0]
            for owner in (user, another_user()):
                refresh = tokens(owner)[1]
                response = send("/api/refresh/", refresh=refresh, **bearer(access), **proof)
                assert response.status_code == 200
            response = send("/api/logout/", refresh=refresh, **bearer(access), **proof)
            assert response.status_code == 200
            assert jwt_provider.is_blacklisted(access)
            assert jwt_provider.is_blacklisted(refresh)


class TestTheRuleOnAnyMethod:
    @unproven
    def test_a_get_without_a_proof_is_refused(self, user, renewing, proof):
        access, refresh = tokens(user)
        response = send("/api/changes-on-get", method="get",
                        access=access, refresh=refresh, **proof)
        assert response.status_code == 403
        assert RAN == []
        assert ACCESS not in response.cookies

    @proven
    def test_a_get_with_a_proof_passes(self, user, proof):
        response = send("/api/changes-on-get", method="get", access=tokens(user)[0], **proof)
        assert response.status_code == 200
        assert RAN == [str(user.pk)]

    @unproven
    def test_the_other_function_lets_a_get_pass(self, user, proof):
        response = send("/api/reads-on-get", method="get", access=tokens(user)[0], **proof)
        assert response.status_code == 200

    def test_it_does_not_depend_on_the_setting(self, user):
        with override_settings(STAPEL_JWT_COOKIE_CSRF=False):
            response = send("/api/changes-on-get", method="get",
                            access=tokens(user)[0], **OTHER)
        assert response.status_code == 403

    def test_an_unsafe_method_gets_the_same_answer_from_both(self):
        from stapel_core.django.jwt.authentication import (
            enforce_cookie_csrf,
            enforce_cookie_origin,
        )

        answers = []
        for enforce in (enforce_cookie_csrf, enforce_cookie_origin):
            with pytest.raises(PermissionDenied) as refused:
                enforce(RequestFactory().post("/", HTTP_HOST=HOST, **OTHER))
            answers.append(str(refused.value.detail))
        assert answers[0] == answers[1]


class TestWithTheSettingOff:
    @pytest.fixture(autouse=True)
    def off(self, service):
        with override_settings(STAPEL_JWT_COOKIE_CSRF=False):
            yield

    @unproven
    @pytest.mark.parametrize("path", [
        "/api/with-session", "/api/session-first", "/api/session-only", "/api/plain"])
    def test_the_refresh_cookie_needs_no_proof(self, user, path, proof):
        response = send(path, refresh=tokens(user)[1], **proof)
        assert response.status_code == 200
        assert response.cookies[ACCESS].value


class TestBearerAndCookieTogether:
    """What a request with both credentials gets; the cookie is read first."""

    def test_the_bearer_alone_needs_no_proof(self, user):
        response = send("/api/token", HTTP_AUTHORIZATION=f"Bearer {tokens(user)[0]}")
        assert (response.status_code, RAN) == (200, [str(user.pk)])

    def test_the_cookie_decides_and_is_asked_for_a_proof(self, user):
        response = send("/api/token", access=tokens(user)[0],
                        HTTP_AUTHORIZATION=f"Bearer {tokens(user)[0]}")
        assert (response.status_code, RAN) == (403, [])

    def test_with_a_proof_the_request_is_the_cookies_user(self, user):
        uid = uuid.uuid4()
        other = User.objects.create_user(
            pk=uid, username=f"n{uid.hex[:12]}", email=f"{uid.hex[:8]}@example.com")
        response = send("/api/token", access=tokens(user)[0],
                        HTTP_AUTHORIZATION=f"Bearer {tokens(other)[0]}", **OWN)
        assert (response.status_code, RAN) == (200, [str(user.pk)])
