"""A signed-in resident on /admin/ gets a sentence and a way out; a session
admin is not displaced by a resident's JWT cookies.

The second half is a defect a client project hit and worked around: ``JWTAuthMiddleware`` called
``login()`` for the cookie's user on the next request, so an admin who signed
in over a resident's cookies landed back on the resident.
"""
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory, override_settings
from django.utils import translation

from stapel_core.django.admin import access
from stapel_core.django.admin.checks import (
    E003_SESSION_AUTH_WITH_EXTERNAL_AUTH,
    check_session_auth_is_monolith_only,
)

pytestmark = pytest.mark.django_db

URLCONF = "tests.session_admin_urls"
ADMIN_ENV = {"STAPEL_ADMIN": {"SESSION_AUTH": True}}
APPS = [
    "django.contrib.admin",
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",
    "django.contrib.messages",
    "rest_framework",
    "stapel_core.django.apps.CommonDjangoConfig",
    "stapel_core.django.users",
    "stapel_core.django.outbox",
    "stapel_core.django.taskstore",
    "stapel_core.django.eventstore",
    "stapel_core.django.gateway",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
MIDDLEWARE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "stapel_core.django.jwt.middleware.JWTAuthMiddleware",
    "stapel_core.django.admin.redirect.AdminLoginRedirectMiddleware",
    "stapel_core.django.admin.access.AdminAccessMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]


def _user(username, **flags):
    return get_user_model().objects.create_user(
        username=username, email=f"{username}@example.test", password="x" * 12, **flags
    )


def _mw(user, path):
    request = RequestFactory().get(path)
    request.user = user
    return access.AdminAccessMiddleware(lambda r: "passed")(request)


@pytest.fixture
def urlconf():
    with override_settings(
        INSTALLED_APPS=APPS,
        ROOT_URLCONF=URLCONF,
        MIDDLEWARE=MIDDLEWARE,
        TEMPLATES=TEMPLATES,
        SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies",
        MESSAGE_STORAGE="django.contrib.messages.storage.cookie.CookieStorage",
        STATIC_URL="/static/",
        AUTHENTICATION_BACKENDS=["django.contrib.auth.backends.ModelBackend"],
    ):
        yield


def test_resident_on_the_admin_gets_403_with_sign_out(urlconf):
    resident = _user("resident")
    response = _mw(resident, "/admin/")
    assert response.status_code == 403
    body = response.content.decode()
    assert "resident" in body
    assert 'action="/admin/logout/"' in body
    assert 'method="post"' in body
    assert "csrfmiddlewaretoken" in body


def test_the_sentence_follows_the_language(urlconf):
    resident = _user("resident")
    with translation.override("ru"):
        body = _mw(resident, "/admin/").content.decode()
    assert "Нет доступа в администрирование" in body


def test_staff_anonymous_login_logout_and_other_paths_pass(urlconf):
    resident = _user("resident")
    assert _mw(_user("boss", is_staff=True), "/admin/") == "passed"
    assert _mw(_user("root", is_superuser=True), "/admin/") == "passed"
    assert _mw(SimpleNamespace(is_authenticated=False), "/admin/") == "passed"
    assert _mw(resident, "/admin/login/") == "passed"
    assert _mw(resident, "/admin/logout/") == "passed"
    assert _mw(resident, "/api/whoami/") == "passed"


def _jwt_cookie_for(user):
    """Patch the JWT layer so a request carries `user`'s cookie."""
    return (
        patch("stapel_core.django.jwt.middleware.extract_jwt_from_request", return_value=("tok", None)),
        patch("stapel_core.django.jwt.middleware.jwt_provider.is_blacklisted", return_value=False),
        patch("stapel_core.django.jwt.middleware.jwt_provider.validate_token", return_value={"user_id": str(user.pk)}),
        patch("stapel_core.django.jwt.middleware.get_or_create_user_from_jwt", return_value=user),
        patch("stapel_core.django.jwt.authentication.is_user_blacklisted", return_value=False),
    )


def test_jwt_mode_resident_cookie_logs_into_the_session_as_before(urlconf):
    resident = _user("resident")
    patches = _jwt_cookie_for(resident)
    for p in patches:
        p.start()
    try:
        data = Client().get("/api/whoami/").json()
    finally:
        for p in patches:
            p.stop()
    assert data == {"user": "resident", "session_user": str(resident.pk)}


@override_settings(**ADMIN_ENV)
def test_session_mode_resident_cookie_never_displaces_the_session_admin(urlconf):
    admin_user = _user("boss", is_staff=True, is_superuser=True)
    resident = _user("resident")
    client = Client()
    client.force_login(admin_user)
    patches = _jwt_cookie_for(resident)
    for p in patches:
        p.start()
    try:
        data = client.get("/api/whoami/").json()
    finally:
        for p in patches:
            p.stop()
    # The API call sees the cookie's identity, per request only...
    assert data["user"] == "resident"
    # ...and the admin's session was not touched, so the admin is still in.
    assert data["session_user"] == str(admin_user.pk)
    assert client.get("/api/whoami/").json()["session_user"] == str(admin_user.pk)


@override_settings(**ADMIN_ENV)
def test_session_mode_admin_paths_ignore_jwt_and_show_djangos_login(urlconf):
    resident = _user("resident")
    patches = _jwt_cookie_for(resident)
    for p in patches:
        p.start()
    try:
        response = Client().get("/admin/", follow=False)
    finally:
        for p in patches:
            p.stop()
    # Not signed in as the resident, not bounced to a central auth login:
    # Django's own admin login.
    assert response.status_code == 302
    assert response["Location"].startswith("/admin/login/")


@override_settings(**ADMIN_ENV, STAPEL_AUTH_SERVICE_PREFIX="auth")
def test_session_mode_with_an_external_auth_service_is_refused():
    found = check_session_auth_is_monolith_only()
    assert [f.id for f in found] == [E003_SESSION_AUTH_WITH_EXTERNAL_AUTH]


@override_settings(**ADMIN_ENV, STAPEL_AUTH_SERVICE_PREFIX="")
def test_session_mode_in_a_monolith_is_allowed():
    assert check_session_auth_is_monolith_only() == []


@override_settings(STAPEL_AUTH_SERVICE_PREFIX="auth")
def test_the_default_mode_is_never_refused():
    assert check_session_auth_is_monolith_only() == []
