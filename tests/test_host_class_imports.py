"""A class that DRF loads by name (``DEFAULT_AUTHENTICATION_CLASSES`` and its
kin) may import core at the top of its module.

DRF resolves those names while the body of ``rest_framework.views`` runs, so a
module of core that imports the views of DRF cannot be imported there. Every
case is a process of its own: the import happens once per process.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from stapel_core.testing import iter_own_sources

SETTINGS = '''
SECRET_KEY = "host-project-settings-not-for-production-0123456789abcdef"
JWT_SECRET_KEY = "host-project-jwt-not-for-production-0123456789abcdef"
ALLOWED_HOSTS = ["*"]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
INSTALLED_APPS = [
    "django.contrib.contenttypes", "django.contrib.auth", "django.contrib.sessions",
    "django.contrib.messages", "django.contrib.admin", "rest_framework",
    "stapel_core.django.apps.CommonDjangoConfig", "stapel_core.django.users",
]
AUTH_USER_MODEL = "users.User"
MIDDLEWARE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
ROOT_URLCONF = "hosturls"
STAPEL_EXPECTED_ACCOUNT_CHECKED = True
REST_FRAMEWORK = {
    "EXCEPTION_HANDLER": "stapel_core.django.api.errors.stapel_exception_handler",
    "DEFAULT_%s_CLASSES": ["hostclass.Host"],
}
'''

#: The class of the Upgrade note.
OWN_CLASS = '''
from django.contrib.auth import get_user_model
from rest_framework.authentication import BaseAuthentication
from stapel_core.django.jwt.expected_account import enforce_expected_account


class Host(BaseAuthentication):
    checks_expected_account = True

    def authenticate(self, request):
        user_id = request.headers.get("X-User")
        enforce_expected_account(request, user_id, self)
        if user_id is None:
            return None
        user, _ = get_user_model().objects.get_or_create(
            pk=user_id, defaults={"username": user_id[:8], "email": user_id[:8] + "@example.com"})
        return user, None
'''

URLS = '''
from django.urls import path
from rest_framework.response import Response
from rest_framework.views import APIView


class Me(APIView):
    def get(self, request):
        return Response({"user": str(request.user.pk)})


urlpatterns = [path("api/me", Me.as_view())]
'''

REQUEST = '''
import json, uuid
import django
django.setup()
from django.core.management import call_command
from django.test import Client
call_command("migrate", run_syncdb=True, verbosity=0)
me, other = str(uuid.uuid4()), str(uuid.uuid4())
client = Client()
answers = []
for named in (None, me, other, "not an id"):
    headers = {"X-User": me, **({"X-Stapel-Expected-Account": named} if named else {})}
    answer = client.get("/api/me", headers=headers)
    body = answer.json()
    answers.append([answer.status_code, body.get("localizable_error") or body["user"] == me])
print(json.dumps(answers))
'''


def _project(tmp_path, kind, host_class):
    (tmp_path / "hostsettings.py").write_text(SETTINGS % kind)
    (tmp_path / "hostclass.py").write_text(host_class)
    (tmp_path / "hosturls.py").write_text(URLS)

    def run(*args):
        env = {**os.environ, "DJANGO_SETTINGS_MODULE": "hostsettings", "PYTHONPATH": str(tmp_path)}
        return subprocess.run([sys.executable, *args], capture_output=True, text=True,
                              cwd=tmp_path, env=env, timeout=300)

    return run


@pytest.mark.parametrize("start", [
    ["-c", "import django; django.setup(); import rest_framework.views"],
    ["-c", "import django; django.setup(); import hostclass, rest_framework.views"],
    ["-m", "django", "check"],
], ids=["setup, views first", "setup, class first", "check"])
def test_the_documented_class_starts(tmp_path, start):
    out = _project(tmp_path, "AUTHENTICATION", OWN_CLASS)(*start)
    assert out.returncode == 0, out.stderr[-1500:]


def test_the_documented_class_answers(tmp_path):
    out = _project(tmp_path, "AUTHENTICATION", OWN_CLASS)("-c", REQUEST)
    assert out.returncode == 0, out.stderr[-1500:]
    assert json.loads(out.stdout.splitlines()[-1]) == [
        [200, True], [200, True],
        [409, "error.409.account_mismatch"], [400, "error.400.expected_account_invalid"],
    ]


#: Modules made of views, or of what DRF and drf-spectacular build on them.
#: A class that DRF loads by name imports these inside a method.
VIEW_MODULES = {
    "stapel_core.comm.http",
    "stapel_core.django.api.error_keys_view",
    "stapel_core.django.api.revision",
    "stapel_core.django.api.routers",
    "stapel_core.django.api.views",
    "stapel_core.django.jwt.views",
    "stapel_core.django.openapi.schemas",
    "stapel_core.django.sites.urls",
    "stapel_core.django.sites.views",
    "stapel_core.gateway.http",
}

BASES = {
    "AUTHENTICATION": "authentication.BaseAuthentication",
    "PERMISSION": "permissions.BasePermission",
    "THROTTLE": "throttling.BaseThrottle",
    "RENDERER": "renderers.JSONRenderer",
    "PARSER": "parsers.JSONParser",
}


def _importing(kind, modules):
    module, base = BASES[kind].split(".")
    return (f"import importlib\nfrom rest_framework.{module} import {base}\n"
            f"for name in {sorted(modules)!r}:\n"
            "    try:\n        importlib.import_module(name)\n"
            "    except Exception as error:\n        raise ImportError('CORE ' + name) from error\n"
            f"class Host({base}): pass\n")


def _public_modules():
    root = Path(__file__).resolve().parent.parent
    names = set()
    for source in iter_own_sources(root, suffix=".py"):
        parts = source.relative_to(root).with_suffix("").parts
        if parts[0] in ("tests", "docs", "lint") or {"migrations", "management"} & set(parts):
            continue
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if not any(part.startswith("_") for part in parts):
            names.add(".".join(("stapel_core", *parts)))
    return names


@pytest.mark.parametrize("first", ["rest_framework.views", "hostclass"])
@pytest.mark.parametrize("kind", sorted(BASES))
def test_a_host_class_imports_every_module_without_views(tmp_path, kind, first):
    modules = _public_modules() - VIEW_MODULES
    assert len(modules) > 300
    run = _project(tmp_path, kind, _importing(kind, modules))
    out = run("-c", f"import django; django.setup(); import {first}, rest_framework.views")
    assert out.returncode == 0, out.stderr[-1500:]


@pytest.mark.parametrize("module", sorted(VIEW_MODULES))
def test_the_list_of_view_modules_is_exact(tmp_path, module):
    assert module in _public_modules()
    run = _project(tmp_path, "AUTHENTICATION", _importing("AUTHENTICATION", [module]))
    out = run("-c", "import django; django.setup(); import hostclass")
    assert out.returncode and f"CORE {module}" in out.stderr


def test_the_error_keys_view_is_one_class_under_every_path():
    import inspect
    import pickle

    from rest_framework.views import APIView

    from stapel_core.django import errors as shim
    from stapel_core.django.api import errors
    from stapel_core.django.api.error_keys_view import ErrorKeysView

    assert errors.ErrorKeysView is shim.ErrorKeysView is ErrorKeysView
    assert issubclass(ErrorKeysView, APIView)
    assert "class ErrorKeysView(APIView):" in inspect.getsource(ErrorKeysView)
    assert pickle.loads(pickle.dumps(ErrorKeysView)) is ErrorKeysView
    # A pickle made by 0.109.6, which defined the class in the error module.
    old = b"cstapel_core.django.api.errors\nErrorKeysView\n."
    assert pickle.loads(old) is ErrorKeysView
    for module in (errors, shim):
        star = {}
        exec(f"from {module.__name__} import *", star)
        assert star["ErrorKeysView"] is ErrorKeysView
        assert star["StapelServiceError"] is errors.StapelServiceError
        assert "ErrorKeysView" in dir(module)
        with pytest.raises(AttributeError):
            module.no_such_name


#: What ``import *`` gave in 0.109.6, without ``APIView``.
API_ERRORS_STAR = """
    Any AppSettings COMMON_ERRORS CORE_OWNER CORE_TEMPLATE_LANGUAGE DRFErrorDetail
    DRFValidationError Dict ERR_400_BAD_REQUEST ERR_400_EXPECTED_ACCOUNT_INVALID
    ERR_400_EXPECTED_LIST ERR_400_INVALID_AD_ID ERR_400_TOO_MANY_IDS
    ERR_400_VALIDATION_ERROR ERR_401_UNAUTHORIZED ERR_402_PAYMENT_REQUIRED
    ERR_403_DELEGATION_SCOPE ERR_403_FORBIDDEN ERR_404_AD_NOT_FOUND ERR_404_NOT_FOUND
    ERR_405_METHOD_NOT_ALLOWED ERR_406_NOT_ACCEPTABLE ERR_408_REQUEST_TIMEOUT
    ERR_409_ACCOUNT_MISMATCH ERR_409_CONFLICT ERR_410_GONE ERR_413_PAYLOAD_TOO_LARGE
    ERR_415_UNSUPPORTED_MEDIA_TYPE ERR_422_UNPROCESSABLE_ENTITY ERR_423_LOCKED
    ERR_429_RATE_LIMIT ERR_429_TOO_MANY_REQUESTS ERR_500_INTERNAL
    ERR_503_MANDATE_UNAVAILABLE ErrorKeysView IsServiceRequest IsStaffUser Optional
    PARAM_TYPES REMEDIATION_VOCAB RETRY_PARAM_TYPES Response StapelDataclassSerializer
    StapelError StapelErrorResponse StapelErrorSerializer StapelResponse
    StapelServiceError StapelValidationError build_error_registry core_error_settings
    dataclass default_remediation error_400_bad_request error_401_unauthorized
    error_402_payment_required error_403_forbidden error_404_not_found
    error_405_method_not_allowed error_408_request_timeout error_409_conflict
    error_410_gone error_413_payload_too_large error_422_unprocessable_entity
    error_423_locked error_429_rate_limit error_429_too_many_requests error_500_internal
    error_languages error_owner error_owners error_param_types error_text_overrides
    field format_duration plain_json register_service_errors registry_language
    stapel_exception_handler
""".split()

#: The same for ``stapel_core.django.errors``.
SHIM_STAR = """
    COMMON_ERRORS ERR_400_BAD_REQUEST ERR_400_EXPECTED_ACCOUNT_INVALID
    ERR_400_EXPECTED_LIST ERR_400_INVALID_AD_ID ERR_400_TOO_MANY_IDS
    ERR_400_VALIDATION_ERROR ERR_401_UNAUTHORIZED ERR_402_PAYMENT_REQUIRED
    ERR_403_DELEGATION_SCOPE ERR_403_FORBIDDEN ERR_404_AD_NOT_FOUND ERR_404_NOT_FOUND
    ERR_405_METHOD_NOT_ALLOWED ERR_406_NOT_ACCEPTABLE ERR_408_REQUEST_TIMEOUT
    ERR_409_ACCOUNT_MISMATCH ERR_409_CONFLICT ERR_410_GONE ERR_413_PAYLOAD_TOO_LARGE
    ERR_415_UNSUPPORTED_MEDIA_TYPE ERR_422_UNPROCESSABLE_ENTITY ERR_423_LOCKED
    ERR_429_RATE_LIMIT ERR_429_TOO_MANY_REQUESTS ERR_500_INTERNAL ErrorKeysView
    StapelError StapelErrorResponse StapelErrorSerializer StapelResponse
    StapelServiceError StapelValidationError error_400_bad_request
    error_401_unauthorized error_402_payment_required error_403_forbidden
    error_404_not_found error_405_method_not_allowed error_408_request_timeout
    error_409_conflict error_410_gone error_413_payload_too_large
    error_422_unprocessable_entity error_423_locked error_429_rate_limit
    error_429_too_many_requests error_500_internal format_duration
    register_service_errors stapel_exception_handler
""".split()


@pytest.mark.parametrize("module, names", [
    ("stapel_core.django.api.errors", API_ERRORS_STAR),
    ("stapel_core.django.errors", SHIM_STAR),
])
def test_star_import_gives_the_names_it_gave(module, names):
    star = {}
    exec(f"from {module} import *", star)
    del star["__builtins__"]
    assert sorted(star) == sorted(names)


@pytest.mark.parametrize("name", ["http", "network"])
def test_a_gateway_submodule_is_an_attribute_of_the_package(tmp_path, name):
    run = _project(tmp_path, "AUTHENTICATION", OWN_CLASS)
    out = run("-c", "import django; django.setup(); import stapel_core.gateway as g; "
              f"assert g.{name}.__name__ == 'stapel_core.gateway.{name}'; "
              f"assert '{name}' in dir(g)")
    assert out.returncode == 0, out.stderr[-1500:]


def test_the_gateway_exports_its_view_at_first_use():
    from stapel_core import gateway
    from stapel_core.gateway import http

    star = {}
    exec("from stapel_core.gateway import *", star)
    for name in ("GatewayInvokeView", "get_gateway_urls"):
        assert star[name] is getattr(gateway, name) is getattr(http, name)
        assert name in dir(gateway)
    with pytest.raises(AttributeError):
        gateway.no_such_name
