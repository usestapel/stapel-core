"""Importing ``stapel_core.django`` from a settings module builds no settings.

Each case that needs a settings module is a throwaway project in its own
process, started the way a host starts it (``manage.py check``,
``django.setup()``).
"""
import importlib
import json
import os
import subprocess
import sys

import pytest

import stapel_core.django as core_django
import stapel_core.django.openapi as core_openapi

MANAGE = '''
import os, sys
from django.core.management import execute_from_command_line
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
execute_from_command_line(sys.argv)
'''

APPS = '"django.contrib.contenttypes", "django.contrib.auth", "rest_framework"'
STAR = "from stapel_core.django.settings import *\n"
SWAGGER = (
    "from stapel_core.django.openapi.swagger import get_spectacular_settings\n"
    'SPECTACULAR_SETTINGS = get_spectacular_settings(title="t", description="d")\n'
)
GUARD = '''
import os
from django.core.exceptions import ImproperlyConfigured
DEBUG = False
if not os.environ.get("HOST_KEY"):
    raise ImproperlyConfigured("HOST_KEY is empty")
'''
#: Every policy differs from DRF's default and from core's own value.
HOST_REST_FRAMEWORK = {
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAdminUser"],
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.BasicAuthentication"],
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.UserRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {"user": "7/min"},
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.LimitOffsetPagination",
    "PAGE_SIZE": 33,
}


def body(apps=APPS):
    return (
        f'INSTALLED_APPS = [{apps}]\nROOT_URLCONF = "config.urls"\n'
        'MIDDLEWARE = []\nAUTH_USER_MODEL = "auth.User"\nALLOWED_HOSTS = ["*"]\n'
        'DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}\n'
        f"REST_FRAMEWORK = {HOST_REST_FRAMEWORK!r}\n"
    )


@pytest.fixture
def host(tmp_path):
    """``host(settings, *argv)`` runs a project; argv defaults to a check."""

    def run(settings, *argv, script=None, env=None, files=None):
        (tmp_path / "config").mkdir(exist_ok=True)
        (tmp_path / "config" / "__init__.py").write_text("")
        (tmp_path / "config" / "settings.py").write_text(settings)
        (tmp_path / "config" / "urls.py").write_text("urlpatterns = []\n")
        (tmp_path / "manage.py").write_text(script or MANAGE)
        for name, text in (files or {}).items():
            (tmp_path / name).parent.mkdir(exist_ok=True)
            (tmp_path / name).write_text(text)
        child = {k: v for k, v in os.environ.items() if k != "HOST_KEY"}
        child.update(
            DJANGO_SETTINGS_MODULE="config.settings", PYTHONPATH=str(tmp_path),
            SECRET_KEY="k" * 60, JWT_SECRET_KEY="j" * 60)
        child.update(env or {})
        return subprocess.run(
            [sys.executable, "manage.py", *(argv or ("check",))],
            cwd=tmp_path, env=child, capture_output=True, text=True, timeout=120)

    return run


FAILING = {
    "guard": (STAR + GUARD + body(), "ImproperlyConfigured: HOST_KEY is empty"),
    "guard, swagger helper": (
        STAR + SWAGGER + GUARD + body(), "ImproperlyConfigured: HOST_KEY is empty"),
    "missing import": (
        STAR + "import absent_module\n" + body(),
        "ModuleNotFoundError: No module named 'absent_module'"),
}


@pytest.mark.parametrize("argv", [
    ("check",), ("check", "--deploy"), ("makemigrations", "--check", "--dry-run"), ("test",),
], ids=" ".join)
@pytest.mark.parametrize("case", FAILING)
def test_a_failing_settings_module_fails_the_command(host, case, argv):
    settings, error = FAILING[case]
    result = host(settings, *argv)
    assert result.returncode != 0, result.stdout + result.stderr
    assert error in result.stderr


# Runs the command once per registered check, with that check first and the
# model check right behind it: Django itself takes the order of a set.
EVERY_ORDER = """
import json, os, sys
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
from django.core.checks.registry import CheckRegistry
from django.core.management import execute_from_command_line
registered, turn, first, outcomes = CheckRegistry.get_checks, 0, None, {}

def name(check):
    return f"{check.__module__}.{check.__name__}"

def ordered(self, *args):
    global first, total
    checks = sorted(
        registered(self, *args), key=lambda c: (c.__name__ != "check_all_models", name(c)))
    total = len(checks)
    checks.insert(0, checks.pop(turn))
    first = name(checks[0])
    return checks

CheckRegistry.get_checks = ordered
total = 1
while turn < total:
    first = None
    try:
        execute_from_command_line(sys.argv)
        outcome = "passed"
    except BaseException as exc:
        outcome = f"{type(exc).__name__}: {exc}"
    outcomes[first] = outcome
    turn += 1
print("@@" + json.dumps([total, outcomes]))
"""


@pytest.mark.parametrize("case", FAILING)
def test_the_settings_error_is_reported_whichever_check_runs_first(host, case):
    settings, error = FAILING[case]
    result = host(settings, "makemigrations", "--check", "--dry-run", script=EVERY_ORDER)
    assert "@@" in result.stdout, result.stderr
    total, outcomes = json.loads(result.stdout.split("@@", 1)[1])
    assert "django.core.checks.model_checks.check_all_models" in outcomes
    assert len(outcomes) == total > 15
    assert outcomes == dict.fromkeys(outcomes, error)


def test_models_read_too_early_are_still_reported_as_not_loaded(host):
    """Healthy settings: Django's own error, and no settings are built from a
    settings module that is still executing."""
    early = (
        "from django.apps import apps as _apps\nfrom django.conf import settings as _s\n"
        "from django.core.exceptions import AppRegistryNotReady as _NotReady\n"
        "try:\n    _apps.get_models()\nexcept _NotReady as _exc:\n"
        '    print("@@ settings:", _exc, _s.configured)\n')
    script = (
        "import stapel_core.django\nfrom django.apps import apps\n"
        "from django.core.exceptions import AppRegistryNotReady\n"
        "try:\n    apps.get_models()\nexcept AppRegistryNotReady as exc:\n"
        '    print("@@ script:", exc)\n'
        'import django\ndjango.setup()\nprint("@@ ready:", len(apps.get_models()) > 0)\n')
    result = host(STAR + early + body(), script=script)
    assert sorted(line for line in result.stdout.splitlines() if line.startswith("@@")) == [
        "@@ ready: True",
        "@@ script: Models aren't loaded yet.",
        "@@ settings: Models aren't loaded yet. False",
    ], result.stderr


def test_shell_stops_with_the_settings_error(host):
    result = host(*FAILING["guard"][:1], "shell", "-c", "print('@@ open')")
    assert result.returncode != 0
    assert FAILING["guard"][1] in result.stderr
    assert "@@ open" not in result.stdout


SWALLOW = """
from django.apps import apps as _apps
from django.core.exceptions import AppRegistryNotReady as _NotReady
try:
    _apps.get_models()
except _NotReady:
    print("@@ not ready")
"""


def test_a_settings_package_that_reads_models_keeps_its_settings(host):
    result = host(
        "", env={"DJANGO_SETTINGS_MODULE": "layers.stand"},
        files={
            "layers/__init__.py": "from .base import *\n",
            "layers/base.py": (
                "import stapel_core.django\n" + SWALLOW + 'MARK = "set"\n' + body()),
            "layers/stand.py": "from .base import *\n",
        },
        script=(
            "import django\ndjango.setup()\nfrom django.conf import settings\n"
            'print("@@", settings.MARK, len(settings.INSTALLED_APPS))\n'))
    assert "@@ set 3" in result.stdout, result.stdout + result.stderr


@pytest.mark.parametrize("named", ["config.settings", ""], ids=["named", "no settings module"])
def test_a_script_may_configure_after_reading_models_too_early(host, named):
    result = host(
        STAR + body(), env={"DJANGO_SETTINGS_MODULE": named},
        script="import stapel_core.django\n" + SWALLOW + (
            "from django.conf import settings\nsettings.configure(DEBUG=True)\n"
            'print("@@ configured")\n'))
    assert result.returncode == 0, result.stderr
    assert "@@ not ready" in result.stdout and "@@ configured" in result.stdout


def test_a_thread_that_reads_models_does_not_wait_for_the_settings(host):
    result = host(
        STAR + "import threading as _t\nfrom django.apps import apps as _apps\n"
        "def _read():\n    try:\n        _apps.get_models()\n    except Exception:\n        pass\n"
        "_thread = _t.Thread(target=_read, daemon=True)\n_thread.start()\n_thread.join(5)\n"
        'print("@@ waiting:", _thread.is_alive())\n' + body(),
        script="import django\ndjango.setup()\n")
    assert "@@ waiting: False" in result.stdout, result.stderr


def test_the_registry_is_changed_once_and_only_while_it_is_not_ready(host):
    """``runserver`` declares an empty registry ready after a failed import,
    so that it can start and print the error later."""
    result = host(
        STAR + "import importlib as _i\nfrom django.apps import apps as _apps\n"
        "import stapel_core.django.settings_checks as _checks\n"
        "_first = _apps.check_models_ready\n_i.reload(_checks)\n"
        'print("@@ once:", _apps.check_models_ready is _first, "check_models_ready" in vars(_apps))\n'
        + GUARD + body(),
        script=(
            "from django.conf import settings\nfrom django.apps import apps\n"
            "try:\n    settings.DEBUG\nexcept Exception as exc:\n    print('@@', exc)\n"
            "apps.apps_ready = apps.models_ready = apps.ready = True\n"
            "apps.check_models_ready()\nprint('@@ ready')\n"))
    assert [line for line in result.stdout.splitlines() if line.startswith("@@")] == [
        "@@ once: True True", "@@ HOST_KEY is empty", "@@ ready"], result.stderr


def test_the_guarded_host_passes_with_its_key(host):
    result = host(
        STAR + SWAGGER + GUARD
        + body(APPS + ', "stapel_core.django.apps.CommonDjangoConfig"'),
        env={"HOST_KEY": "set"})
    assert result.returncode == 0, result.stderr


FACTS = '''
import json, sys
from django.conf import LazySettings
build, depth, deepest = LazySettings._setup, 0, 0

def counted(self, *args):
    global depth, deepest
    depth += 1
    deepest = max(deepest, depth)
    try:
        return build(self, *args)
    finally:
        depth -= 1

LazySettings._setup = counted
import django
django.setup()
from django.conf import settings
from rest_framework.generics import GenericAPIView
from rest_framework.settings import api_settings
from rest_framework.throttling import SimpleRateThrottle

def names(value):
    if isinstance(value, (list, tuple)):
        return [names(v) for v in value]
    return f"{value.__module__}.{value.__name__}" if isinstance(value, type) else value

print("@@" + json.dumps({
    "depth": deepest,
    "drf_at_settings_time": settings.DRF_AT_SETTINGS_TIME,
    "api_settings": {k: names(getattr(api_settings, k)) for k in settings.REST_FRAMEWORK},
    "views": {
        "DEFAULT_PERMISSION_CLASSES": names(GenericAPIView.permission_classes),
        "DEFAULT_AUTHENTICATION_CLASSES": names(GenericAPIView.authentication_classes),
        "DEFAULT_THROTTLE_CLASSES": names(GenericAPIView.throttle_classes),
        "DEFAULT_THROTTLE_RATES": SimpleRateThrottle.THROTTLE_RATES,
        "DEFAULT_PAGINATION_CLASS": names(GenericAPIView.pagination_class),
        "PAGE_SIZE": GenericAPIView.pagination_class.default_limit,
    },
}))
'''
DRF_SEEN = 'import sys\nDRF_AT_SETTINGS_TIME = "rest_framework" in sys.modules\n'


@pytest.mark.parametrize("app", ["", ', "stapel_core.django"'], ids=["no core app", "core app"])
@pytest.mark.parametrize("imports", [STAR, STAR + SWAGGER], ids=["star", "star, swagger"])
def test_a_healthy_host_gets_the_rest_framework_it_declares(host, imports, app):
    """Without the core app nothing repairs DRF's class attributes, so the
    declared values must be the ones DRF read in the first place."""
    result = host(imports + DRF_SEEN + body(APPS + app), script=FACTS)
    assert result.returncode == 0, result.stderr
    facts = json.loads(result.stdout.split("@@", 1)[1])
    assert facts["depth"] == 1
    assert facts["drf_at_settings_time"] is False
    assert facts["api_settings"] == HOST_REST_FRAMEWORK
    assert facts["views"] == HOST_REST_FRAMEWORK


NESTED = "from django.conf import settings as _s\n_s.DEBUG\n"


@pytest.mark.parametrize("nested", [
    NESTED, "from rest_framework import pagination\n",
], ids=["settings used", "DRF imported"])
@pytest.mark.parametrize("argv", [
    ("check",), ("makemigrations", "--check", "--dry-run"), ("test",),
], ids=" ".join)
def test_a_host_that_uses_settings_in_its_settings_module_fails_too(host, nested, argv):
    """E002: here Django does keep a settings object, holding its defaults."""
    result = host(STAR + nested + GUARD + body(), *argv)
    assert result.returncode != 0, result.stdout
    assert "stapel_core.settings.E002" in result.stderr
    assert "ImproperlyConfigured: HOST_KEY is empty" in result.stderr


def test_a_healthy_host_that_uses_settings_early_has_no_e002(host):
    result = host(
        STAR + body(APPS + ', "stapel_core.django"') + NESTED)
    assert "stapel_core.settings.E002" not in result.stderr
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("helper", [
    STAR,
    "from stapel_core.django.settings import get_common_templates\n",
    SWAGGER,
], ids=["star", "one name", "swagger helper"])
@pytest.mark.parametrize("command", ["check", "migrate"])
def test_core_settings_without_the_core_app_is_a_warning(host, helper, command):
    result = host(helper + 'SECRET_KEY = "k" * 60\n' + body(), command)
    assert result.returncode == 0, result.stderr
    assert "stapel_core.settings.W001" in result.stderr
    assert "stapel_core.django.apps.CommonDjangoConfig" in result.stderr


@pytest.mark.parametrize("settings", [
    STAR + body(APPS + ', "stapel_core.django"'),
    STAR + body(APPS + ', "stapel_core.django.apps.CommonDjangoConfig"'),
    'SECRET_KEY = "k" * 60\nimport stapel_core.django\n' + body(),
], ids=["app package", "app config", "core settings not imported"])
def test_the_core_app_check_is_silent(host, settings):
    result = host(settings)
    assert result.returncode == 0, result.stderr
    assert "stapel_core.settings" not in result.stderr


def test_core_settings_imported_after_startup_are_no_finding(host):
    script = (
        "import django\ndjango.setup()\nimport stapel_core.django.settings\n"
        "from django.core.checks import run_checks\n"
        'print("@@", [m.id for m in run_checks(tags=["stapel_settings"])])\n')
    result = host('SECRET_KEY = "k" * 60\n' + body(), script=script)
    assert "@@ []" in result.stdout, result.stderr


# The public names, as released in 0.107.1.
PACKAGES = {
    core_django: """
        JWTAuthMiddleware load_user_by_uid setup_centralized_admin_login
        get_admin_logout_urlpattern build_mcp_schema_view
        convert_openapi_to_openrpc convert_openapi_to_tools_schema
        get_health_urls register_metrics_exporter get_version_urls
        installed_libraries build_info CdnImageField CdnImageListField
        CdnRefField CdnRefListField CdnClaim UntrackedCdnRefWrite FieldSpec
        FieldSpecError AnchorPagination AnchorPaginationSerializer
        CreatedAtAnchorPagination UpdatedAtAnchorPagination IDAnchorPagination
    """.split(),
    core_openapi: ["StapelErrorSerializer", "extend_schema", "get_error_responses"],
}


@pytest.mark.parametrize("package", PACKAGES, ids=lambda p: p.__name__)
def test_every_public_name_resolves_to_its_definition(package):
    names = PACKAGES[package]
    assert sorted(package.__all__) == sorted(names)
    assert set(names) <= set(dir(package))
    for name in names:
        source = importlib.import_module(package._LAZY_EXPORTS[name], package.__name__)
        assert getattr(package, name) is getattr(source, name)
    namespace = {}
    exec(f"from {package.__name__} import *", namespace)
    assert set(names) <= set(namespace)


@pytest.mark.parametrize("package", PACKAGES, ids=lambda p: p.__name__)
def test_an_unknown_name_raises(package):
    with pytest.raises(AttributeError, match="no_such_name"):
        package.no_such_name
    with pytest.raises(ImportError):
        exec(f"from {package.__name__} import no_such_name", {})


IMPORT_ONLY = '''
import importlib, sys
from django.conf import settings
importlib.import_module(sys.argv[1])
loaded = [m for m in sys.modules if m.split(".")[0] in ("rest_framework", "drf_spectacular")]
print("@@", settings.configured, loaded)
'''


@pytest.mark.parametrize("module", [
    "stapel_core.django", "stapel_core.django.openapi", "stapel_core.django.openapi.swagger",
    "stapel_core.django.presets", "stapel_core.django.prodguard", "stapel_core.django.hosts",
    "stapel_core.django.mounts", "stapel_core.django.db",
])
def test_settings_time_modules_import_no_drf_and_read_no_settings(host, module):
    result = host(body(), module, script=IMPORT_ONLY)
    assert "@@ False []" in result.stdout, result.stdout + result.stderr
