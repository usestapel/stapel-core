"""``stapel_core.jwt.W005``: JWT sessions in cookies, the origin check off."""
from contextlib import nullcontext
from io import StringIO

import pytest
from django.core.checks import WARNING, registry
from django.core.management import call_command
from django.core.management.base import SystemCheckError
from django.test import override_settings

from stapel_core.django import check_guard  # noqa: F401  registers its check
from stapel_core.django.jwt.authentication import JWTCookieAuthentication
from stapel_core.django.jwt.cookie_checks import W005_COOKIE_CSRF_OFF, check_cookie_csrf
from stapel_core.django.jwt.middleware import JWTAuthMiddleware

MIDDLEWARE = ["stapel_core.django.jwt.middleware.JWTAuthMiddleware"]
COOKIE_CLASS = {"DEFAULT_AUTHENTICATION_CLASSES": [
    "stapel_core.django.jwt.authentication.JWTCookieAuthentication"]}
SESSION_CLASS = {"DEFAULT_AUTHENTICATION_CLASSES": [
    "rest_framework.authentication.SessionAuthentication"]}
NO_COOKIES = {"MIDDLEWARE": [], "REST_FRAMEWORK": SESSION_CLASS, "JWT_REFRESH_ALLOWED": False}


class HostMiddleware(JWTAuthMiddleware):
    pass


class HostAuthentication(JWTCookieAuthentication):
    pass


in_cookies = pytest.mark.parametrize("transport", [
    {"MIDDLEWARE": MIDDLEWARE},
    {"MIDDLEWARE": ["no.such.Middleware", f"{__name__}.HostMiddleware"]},
    {"REST_FRAMEWORK": COOKIE_CLASS},
    {"REST_FRAMEWORK": {"DEFAULT_AUTHENTICATION_CLASSES": [HostAuthentication]}},
    {"MIDDLEWARE": MIDDLEWARE, "JWT_COOKIE_NAME": "", "JWT_REFRESH_ALLOWED": True},
], ids=["middleware", "middleware-subclass", "class", "class-subclass", "refresh-cookie-only"])


def found(**settings):
    with override_settings(**{**NO_COOKIES, **settings}):
        return check_cookie_csrf()


@in_cookies
def test_raised_while_the_check_is_off(transport):
    (finding,) = found(**transport, STAPEL_JWT_COOKIE_CSRF=False)
    assert finding.id == W005_COOKIE_CSRF_OFF == "stapel_core.jwt.W005"
    assert finding.level == WARNING
    assert "STAPEL_JWT_COOKIE_CSRF" in finding.msg
    assert "SILENCED_SYSTEM_CHECKS" in finding.hint


@in_cookies
def test_not_raised_with_the_check_on(transport):
    assert found(**transport, STAPEL_JWT_COOKIE_CSRF=True) == []


@pytest.mark.parametrize("settings", [
    {},
    {"JWT_REFRESH_ALLOWED": True},
    {"MIDDLEWARE": ["no.such.Middleware", None], "REST_FRAMEWORK": None},
    {"MIDDLEWARE": MIDDLEWARE, "JWT_COOKIE_NAME": "", "JWT_REFRESH_COOKIE_NAME": "",
     "JWT_REFRESH_ALLOWED": True},
    {"MIDDLEWARE": MIDDLEWARE, "JWT_COOKIE_NAME": ""},
], ids=["no-jwt-class", "refresh-allowed-alone", "unresolvable", "no-names", "refresh-not-allowed"])
def test_not_raised_where_no_cookie_is_read(settings):
    assert found(**settings, STAPEL_JWT_COOKIE_CSRF=False) == []


@pytest.mark.parametrize("silenced, green", [
    ([], False),
    (["stapel_core.jwt.W005"], False),
    (["stapel_core.jwt.W005", "stapel_core.check_guard.W001"], True),
], ids=["nothing", "this-id", "both-ids"])
def test_what_keeps_a_build_that_fails_on_warnings_green(silenced, green):
    outcome = nullcontext() if green else pytest.raises(SystemCheckError)
    with override_settings(**NO_COOKIES), override_settings(
        MIDDLEWARE=MIDDLEWARE, STAPEL_JWT_COOKIE_CSRF=False, SILENCED_SYSTEM_CHECKS=silenced
    ), outcome:
        call_command(
            "check", tags=["stapel_jwt_cookie", "stapel_check_guard"],
            fail_level="WARNING", stdout=StringIO(), stderr=StringIO())


def test_it_is_registered():
    assert check_cookie_csrf in registry.registry.get_checks()
