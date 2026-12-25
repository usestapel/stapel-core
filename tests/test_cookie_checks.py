"""``stapel_core.jwt.W005``: JWT sessions in cookies, the origin check off."""
import pytest
from django.core.checks import WARNING, registry
from django.test import override_settings

from stapel_core.django.jwt.cookie_checks import W005_COOKIE_CSRF_OFF, check_cookie_csrf

MIDDLEWARE = ["stapel_core.django.jwt.middleware.JWTAuthMiddleware"]
COOKIE_CLASS = {"DEFAULT_AUTHENTICATION_CLASSES": [
    "stapel_core.django.jwt.authentication.JWTCookieAuthentication"]}
SESSION_CLASS = {"DEFAULT_AUTHENTICATION_CLASSES": [
    "rest_framework.authentication.SessionAuthentication"]}
NO_COOKIES = {"MIDDLEWARE": [], "REST_FRAMEWORK": SESSION_CLASS, "JWT_REFRESH_ALLOWED": False}

in_cookies = pytest.mark.parametrize("transport", [
    {"MIDDLEWARE": MIDDLEWARE},
    {"REST_FRAMEWORK": COOKIE_CLASS},
    {"JWT_REFRESH_ALLOWED": True},
], ids=["middleware", "authentication-class", "issues-them"])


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


@pytest.mark.parametrize("switch", [True, False])
def test_not_raised_without_cookies(switch):
    assert found(STAPEL_JWT_COOKIE_CSRF=switch) == []


def test_the_ordinary_setting_silences_it():
    (finding,) = found(JWT_REFRESH_ALLOWED=True, STAPEL_JWT_COOKIE_CSRF=False)
    with override_settings(SILENCED_SYSTEM_CHECKS=["stapel_core.jwt.W005"]):
        assert finding.is_silenced()


def test_it_is_registered():
    assert check_cookie_csrf in registry.registry.get_checks()
