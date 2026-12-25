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
    @pytest.mark.parametrize("path, method", LOGOUT)
    def test_logout_without_a_proof_changes_nothing(self, user, path, method, proof):
        refresh = tokens(user)[1]
        response = send(path, method=method, refresh=refresh, **proof)
        assert response.status_code == 403
        assert ACCESS not in response.cookies and REFRESH not in response.cookies
        assert not jwt_provider.is_blacklisted(refresh)

    @proven
    @pytest.mark.parametrize("path, method", LOGOUT)
    def test_logout_with_a_proof_signs_out(self, user, path, method, proof):
        refresh = tokens(user)[1]
        response = send(path, method=method, refresh=refresh, **proof)
        assert response.status_code == 200
        assert response.cookies[REFRESH].value == ""
        assert jwt_provider.is_blacklisted(refresh)

    @unproven
    def test_the_admin_logout_changes_nothing_either(self, user, proof):
        refresh = tokens(user)[1]
        response = send("/admin/logout/", method="get", refresh=refresh, **proof)
        assert response.status_code == 403
        assert REFRESH not in response.cookies
        assert not jwt_provider.is_blacklisted(refresh)

    @proven
    def test_the_admin_logout_with_a_proof(self, user, proof):
        refresh = tokens(user)[1]
        response = send("/admin/logout/", method="get", refresh=refresh, **proof)
        assert response.status_code == 302
        assert response.cookies[REFRESH].value == ""
        assert jwt_provider.is_blacklisted(refresh)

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
