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

from stapel_core.django.jwt.provider import jwt_provider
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


def send(path, method="post", access=None, refresh=None, **headers):
    client = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)
    for name, token in ((ACCESS, access), (REFRESH, refresh)):
        if token:
            client.cookies[name] = token
    return getattr(client, method)(path, **headers)


def tokens(user):
    return jwt_provider.create_tokens(user)


class TestTheRefreshCookieFollowsTheRule:
    @unproven
    @pytest.mark.parametrize("path", EVERY_PATH)
    def test_without_a_proof_the_view_does_not_run(self, user, path, proof):
        response = send(path, refresh=tokens(user)[1], **proof)
        assert response.status_code == 403
        assert RAN == []

    @proven
    @pytest.mark.parametrize("path", [
        "/api/with-session", "/api/session-first", "/api/session-only", "/api/plain"])
    def test_with_a_proof_it_authenticates(self, user, path, proof):
        response = send(path, refresh=tokens(user)[1], **proof)
        assert response.status_code == 200
        assert RAN == [str(user.pk)]
        assert response.cookies[ACCESS].value

    @pytest.mark.parametrize("path", ["/api/with-session", "/api/session-first"])
    def test_a_safe_method_needs_no_proof(self, user, path):
        response = send(path, method="get", refresh=tokens(user)[1], **OTHER)
        assert response.status_code == 200
        assert response.cookies[ACCESS].value

    @pytest.mark.parametrize("method", ["put", "patch", "delete"])
    def test_every_unsafe_method_is_asked(self, user, method):
        response = send("/api/with-session", method=method, refresh=tokens(user)[1], **OTHER)
        assert response.status_code == 403

    def test_beside_an_authorization_header_that_admits_nobody(self, user):
        response = send("/api/with-session", refresh=tokens(user)[1],
                        HTTP_AUTHORIZATION="Bearer not-a-token", **OTHER)
        assert response.status_code == 403
        assert RAN == []

    def test_a_valid_bearer_beside_it_needs_no_proof(self, user):
        access, refresh = tokens(user)
        response = send("/api/with-session", refresh=refresh,
                        HTTP_AUTHORIZATION=f"Bearer {access}")
        assert response.status_code == 200

    def test_a_refresh_cookie_this_service_does_not_exchange_is_no_credential(self, user):
        with override_settings(JWT_REFRESH_ALLOWED=False):
            assert send("/api/plain", refresh=tokens(user)[1], **OTHER).status_code == 200
        assert RAN == [None]

    @unproven
    def test_the_access_cookie_answers_the_same(self, user, proof):
        assert send("/api/with-session", access=tokens(user)[0], **proof).status_code == 403


class TestARefusedResponseCarriesNoRenewedCookie:
    @pytest.mark.parametrize("path", EVERY_PATH)
    def test_refused_by_the_access_cookie(self, user, renewing, path):
        access, refresh = tokens(user)
        response = send(path, access=access, refresh=refresh, **OTHER)
        assert response.status_code == 403
        assert ACCESS not in response.cookies

    @pytest.mark.parametrize("path", EVERY_PATH)
    def test_refused_by_the_refresh_cookie(self, user, path):
        response = send(path, refresh=tokens(user)[1], **OTHER)
        assert response.status_code == 403
        assert ACCESS not in response.cookies

    def test_an_accepted_one_does(self, user, renewing):
        access, refresh = tokens(user)
        response = send("/api/with-session", access=access, refresh=refresh, **OWN)
        assert response.status_code == 200
        assert response.cookies[ACCESS].value

    def test_the_public_name_reaches_the_django_request(self):
        from stapel_core.django.jwt.utils import withhold_token_cookies

        http = RequestFactory().get("/")
        withhold_token_cookies(Request(http))
        assert http._jwt_skip_cookie_update is True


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

    def test_a_host_that_calls_the_guard_itself_keeps_the_renewed_cookie(self, user, renewing):
        from stapel_core.django.jwt.authentication import enforce_cookie_csrf

        request = RequestFactory().post("/", HTTP_HOST=HOST, **OTHER)
        with pytest.raises(PermissionDenied):
            enforce_cookie_csrf(request)
        assert not hasattr(request, "_jwt_skip_cookie_update")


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
