"""Library settings read while the host's settings modules are executing.

Import order is the subject, so each case is a real project in its own
process: a ``config.settings`` package, a library with one ``AppSettings`` per
key style, and a factory the settings module calls.
"""
import json
import logging
import os
import subprocess
import sys
import types

import pytest
from django.conf import Settings, settings
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from stapel_core import secrets, settings_loading
from stapel_core.conf import AppSettings
from stapel_core.config import resolve_settings_value
from stapel_core.settings_loading import EarlySettingsReadWarning, verify_early_reads

LIBRARY = '''
from stapel_core.conf import AppSettings

SHAPE = "library constant"

class Backend:
    pass

class Other(Backend):
    pass

class Entry:
    """A value object without ``__eq__``."""
    def __init__(self, raw):
        self.raw = raw

class Normalising(AppSettings):
    """Caches a value it built itself, the way sibling libraries do."""
    def __getattr__(self, key):
        value = super().__getattr__(key)
        if key == "ENTRIES":
            value = {k: Entry(v) for k, v in value.items()}
            self._cache[key] = value
        return value

nested = Normalising(
    "STAPEL_NESTED",
    defaults={"READ": "default", "UNREAD": "default", "ENTRIES": {},
              "BACKEND": "library.Backend", "PLANS": {}},
    import_strings=("BACKEND",),
)
flat = AppSettings("STAPEL_FLAT", defaults={"FLAT_READ": "default", "FLAT_UNREAD": "default"})
shape = AppSettings("STAPEL_SHAPE", defaults={"SHAPE": "default"})

def factory():
    return [nested.READ, flat.FLAT_READ]
'''

APPS = '''
SECRET_KEY = "x" * 60
INSTALLED_APPS = ["django.contrib.contenttypes", "django.contrib.auth", "stapel_core.django"]
'''
CALL = "from library import factory\nEARLY = factory()\n"
STAR = "from .base import *\n"
TOUCH = {
    "untouched": "",
    "settings touched": "from django.conf import settings as _s\n_s.DEBUG\n",
    "stapel_core.django imported": "import stapel_core.django\n",
}

RUN = '''
import importlib, json, sys, warnings
with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always")
    if "direct" in sys.argv:
        importlib.import_module("config.settings.stand")
    import django
    error = ""
    try:
        django.setup()
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
import library
from django.conf import settings
early = [w for w in caught if w.category.__name__ == "EarlySettingsReadWarning"]
print("@@" + json.dumps({
    "error": error,
    "early": getattr(settings, "EARLY", None),
    "final": [library.nested.READ, library.nested.UNREAD,
              library.flat.FLAT_READ, library.flat.FLAT_UNREAD],
    "warnings": [[w.filename, w.lineno, str(w.message)] for w in early],
}))
'''


def host(value):
    return (
        f'STAPEL_NESTED = {{"READ": "{value}", "UNREAD": "{value}"}}\n'
        f'FLAT_READ = FLAT_UNREAD = "{value}"\n'
    )


@pytest.fixture
def project(tmp_path):
    """``project(stand=..., base=...)`` runs a project and returns its facts."""

    def run(*args, script=RUN, env=None, package_init="", **layers):
        package = tmp_path / "config" / "settings"
        package.mkdir(parents=True)
        for directory in (tmp_path / "config", package):
            (directory / "__init__.py").write_text("")
        (tmp_path / "config" / "__init__.py").write_text(package_init)
        for name, source in layers.items():
            (package / f"{name}.py").write_text(source)
        (tmp_path / "library.py").write_text(LIBRARY)
        (tmp_path / "run.py").write_text(script)
        result = subprocess.run(
            [sys.executable, "run.py", *args],
            cwd=tmp_path, capture_output=True, text=True, timeout=120,
            env={**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings.stand",
                 **(env or {})},
        )
        lines = [ln for ln in result.stdout.splitlines() if ln.startswith("@@")]
        assert lines, result.stderr
        return {**json.loads(lines[0][2:]), "stderr": result.stderr}

    return run


# shape -> (layers for a given preamble, value the factory gets, final value)
SHAPES = {
    "single, value above call": (
        lambda t: {"stand": t + APPS + host("host") + CALL}, "host", "host"),
    "single, call above value": (
        lambda t: {"stand": t + APPS + CALL + host("host")}, "default", "host"),
    "layered, value above call": (
        lambda t: {"base": t + APPS + host("host") + CALL, "stand": STAR}, "host", "host"),
    "layered, call above value": (
        lambda t: {"base": t + APPS + CALL + host("host"), "stand": STAR}, "default", "host"),
    "layered, leaf overrides": (
        lambda t: {"base": t + APPS + host("host") + CALL, "stand": STAR + host("leaf")},
        "host", "leaf"),
    "layered, value only in leaf": (
        lambda t: {"base": t + APPS + CALL, "stand": STAR + host("host")}, "default", "host"),
    "layered, call at the end of the leaf": (
        lambda t: {"base": t + APPS + host("host"), "stand": STAR + host("leaf") + CALL},
        "leaf", "leaf"),
}


@pytest.mark.parametrize("touch", TOUCH)
@pytest.mark.parametrize("shape", SHAPES)
def test_no_early_value_outlives_the_settings_import(project, shape, touch):
    layers, early, final = SHAPES[shape]
    facts = project(**layers(TOUCH[touch]))
    assert facts["final"] == [final] * 4
    assert facts["early"] == [early] * 2
    if early == final:
        assert facts["error"] == ""
    else:
        assert facts["error"].startswith("ImproperlyConfigured: ")
        assert "STAPEL_NESTED['READ']" in facts["error"]
        assert "STAPEL_FLAT['FLAT_READ']" in facts["error"]
        assert "UNREAD" not in facts["error"]


def test_a_directly_imported_settings_module_is_not_frozen_by_the_read(project):
    facts = project("direct", base=APPS + host("host") + CALL + "LATER = 1\n", stand=STAR)
    assert facts["error"] == ""
    assert facts["final"] == ["host"] * 4


def test_a_partial_django_settings_object_refuses_to_start(project):
    facts = project(
        "direct", stand=APPS + TOUCH["settings touched"] + 'LATER = "s3cret"\n')
    assert facts["error"].startswith("ImproperlyConfigured: django.conf.settings lacks LATER")
    assert "s3cret" not in facts["error"]


def test_the_warning_fires_once_per_call_site_and_names_it(project):
    source = APPS + "from library import nested\nX = (nested.READ, nested.READ, nested.UNREAD)\n"
    facts = project(base=source, stand=STAR)
    ((filename, line, message),) = facts["warnings"]
    assert filename.endswith("base.py")
    assert source.splitlines()[line - 1].startswith("X = ")
    assert "STAPEL_NESTED['READ']" in message


def test_an_unset_key_warns_and_starts(project):
    facts = project(base=APPS + CALL, stand=STAR)
    assert facts["error"] == ""
    assert len(facts["warnings"]) == 2  # one per namespace


def test_the_refusal_names_the_call_and_no_values(project):
    facts = project(base=APPS + host("s3cret") + CALL, stand=STAR + host("0ther"))
    assert "base.py:" in facts["error"]
    assert "library.py:" in facts["error"]
    assert "s3cret" not in facts["error"] and "0ther" not in facts["error"]


def test_the_escape_hatch_logs_and_starts(project):
    facts = project(
        base=APPS + CALL,
        stand=STAR + host("host") + 'STAPEL_CORE = {"EARLY_SETTINGS_READ": "warn"}\n')
    assert facts["error"] == ""
    assert facts["final"] == ["host"] * 4
    assert "STAPEL_NESTED['READ'] was read at" in facts["stderr"]


NORMALISED = (
    'STAPEL_NESTED = {"ENTRIES": {"a": {"id": 1}}, "BACKEND": "library.Other"}\n'
    "from library import nested\n"
    "nested.ENTRIES, nested.BACKEND\n"
)


def test_normalised_and_import_string_keys_are_no_mismatch(project):
    assert project(base=APPS + NORMALISED, stand=STAR)["error"] == ""


def test_normalised_and_import_string_keys_still_report_a_change(project):
    facts = project(base=APPS + NORMALISED, stand=STAR + "STAPEL_NESTED = {}\n")
    assert "['ENTRIES']" in facts["error"] and "['BACKEND']" in facts["error"]


PLANS_READ = (
    'STAPEL_NESTED = {"PLANS": {"a": {"urls": ["/x"]}}}\n'
    "from library import nested\nnested.PLANS\n"
)
PLANS_FINAL = RUN + "print('final', library.nested.PLANS, file=sys.stderr)\n"


@pytest.mark.parametrize("edit", [
    'STAPEL_NESTED["PLANS"]["a"]["urls"].append("/y")\n',
    'STAPEL_NESTED["PLANS"]["a"]["urls"] = ["/x", "/y"]\n',
])
def test_a_later_in_place_edit_is_served_and_logged(project, edit):
    facts = project(script=PLANS_FINAL, base=APPS + PLANS_READ, stand=STAR + edit)
    assert facts["error"] == ""
    assert "final {'a': {'urls': ['/x', '/y']}}" in facts["stderr"]
    assert "STAPEL_NESTED['PLANS'] was read at" in facts["stderr"]


def test_an_edited_copy_is_a_change(project):
    facts = project(
        base=APPS + PLANS_READ,
        stand=STAR + 'STAPEL_NESTED = {"PLANS": {"a": {"urls": ["/x", "/y"]}}}\n')
    assert "STAPEL_NESTED['PLANS']" in facts["error"]


ENTRYPOINT = '''
import json, os, sys, warnings
warnings.simplefilter("ignore")
try:
    if sys.argv[1] == "manage.py":
        from django.core.management import execute_from_command_line
        execute_from_command_line(["manage.py", "diffsettings"])
    elif sys.argv[1] == "celery":
        from celery import Celery
        app = Celery("config")
        app.config_from_object("django.conf:settings", namespace="CELERY")
        app.loader.import_default_modules()
    elif sys.argv[1] == "wsgi":
        from django.core.wsgi import get_wsgi_application
        get_wsgi_application()
    else:
        from django.core.asgi import get_asgi_application
        get_asgi_application()
    error = ""
except Exception as exc:
    error = f"{type(exc).__name__}: {exc}"
import library
print("\\n@@" + json.dumps({"error": error, "read": library.nested.READ}))
'''


@pytest.mark.parametrize("entry", ["wsgi", "asgi", "manage.py", "celery"])
@pytest.mark.parametrize("leaf", ["", host("leaf")], ids=["same", "overridden"])
def test_every_entry_point_gets_the_final_value_or_refuses(project, entry, leaf):
    facts = project(
        entry, script=ENTRYPOINT, env={"CELERY_SKIP_CHECKS": "1"},
        base=APPS + host("host") + CALL, stand=STAR + leaf)
    if leaf:
        assert facts["error"].startswith("ImproperlyConfigured: STAPEL_")
        assert facts["read"] == "leaf"
    else:
        assert facts == {**facts, "error": "", "read": "host"}


def test_a_library_constant_is_not_a_host_setting(project, tmp_path):
    """A library module imported from settings runs on the same stack; its
    constant SHAPE must not answer for the flat setting SHAPE."""
    package = tmp_path / "otherlib"
    package.mkdir()
    (package / "__init__.py").write_text(
        'from library import shape\nSHAPE = "constant"\nSEEN = shape.SHAPE\n')
    facts = project(
        base=APPS + "import otherlib\nEARLY = otherlib.SEEN\n", stand=STAR)
    assert facts["early"] == "default"


SECRETS_RUN = '''
import json, warnings
import django
django.setup()
from django.conf import settings
from stapel_core.secrets import get_secret
print("@@" + json.dumps({"key": settings.SECRET_KEY, "runtime": get_secret("OTHER", "none")}))
'''
SECRETS_BASE = (
    "from stapel_core.django.settings import *\n"
    'INSTALLED_APPS = [*COMMON_INSTALLED_APPS]\n'
)
PROVIDER = 'class Provider:\n    def get(self, name):\n        return "provided"\n'


def test_bootstrap_secret_provider_serves_the_settings_modules(project, tmp_path):
    (tmp_path / "provider.py").write_text(PROVIDER)
    facts = project(
        script=SECRETS_RUN, env={"STAPEL_SECRETS_PROVIDER": "provider.Provider"},
        base=SECRETS_BASE, stand=STAR)
    assert facts["key"] == "provided"
    assert facts["runtime"] == "provided"
    assert "EarlySettingsReadWarning" not in facts["stderr"]


def test_declared_secret_provider_applies_after_startup(project, tmp_path):
    (tmp_path / "provider.py").write_text(PROVIDER)
    facts = project(
        script=SECRETS_RUN, env={"SECRET_KEY": "k" * 60}, base=SECRETS_BASE,
        stand=STAR + 'STAPEL_SECRETS = {"PROVIDER": "provider.Provider"}\n')
    assert facts["runtime"] == "provided"


PARTIAL_PROVIDER = '''
class Provider:
    """Fail-closed, and holds only what HELD names."""
    def get(self, name):
        import os
        return "held-" + "h" * 60 if name in os.environ["HELD"].split() else None
'''
SIGNING_RUN = '''
import json, warnings
warnings.simplefilter("ignore")
import django
try:
    django.setup()
    from django.conf import settings
    facts = {"error": "", "keys": [settings.SECRET_KEY, settings.JWT_SECRET_KEY]}
except Exception as exc:
    facts = {"error": f"{type(exc).__name__}: {exc}"}
print("@@" + json.dumps(facts))
'''
SELECTORS = {
    "env var": ({"STAPEL_SECRETS_PROVIDER": "provider.Provider"}, ""),
    "dict above the import": ({}, 'STAPEL_SECRETS = {"PROVIDER": "provider.Provider"}\n'),
}


@pytest.mark.parametrize("selector", SELECTORS)
@pytest.mark.parametrize("held, missing", [
    ("", "SECRET_KEY"), ("JWT_SECRET_KEY", "SECRET_KEY"), ("SECRET_KEY", "JWT_SECRET_KEY"),
])
def test_a_selected_provider_without_the_key_stops_the_start(
    project, tmp_path, selector, held, missing
):
    (tmp_path / "provider.py").write_text(PARTIAL_PROVIDER)
    env, preamble = SELECTORS[selector]
    facts = project(
        script=SIGNING_RUN, base=preamble + SECRETS_BASE, stand=STAR,
        env={**env, "HELD": held, "SECRET_KEY": "e" * 60, "JWT_SECRET_KEY": "j" * 60})
    assert facts["error"].startswith(f"SecretUnavailable: secret '{missing}' is unavailable")
    assert "e" * 60 not in facts["error"]


@pytest.mark.parametrize("env, below, starts", [
    ({"JWT_ALGORITHM": "RS256"}, "", True),
    ({}, 'JWT_ALGORITHM = "RS256"\n', True),
    ({}, 'JWT_SECRET_KEY = "j" * 60\n', True),
    ({"JWT_ALGORITHM": "RS256"}, 'JWT_ALGORITHM = "HS256"\n', False),
], ids=["RS256 in env", "RS256 below", "key below", "HS256 below"])
def test_the_final_algorithm_says_whether_the_jwt_key_is_needed(
    project, tmp_path, env, below, starts
):
    (tmp_path / "provider.py").write_text(PARTIAL_PROVIDER)
    facts = project(
        script=SIGNING_RUN, base=SECRETS_BASE, stand=STAR + below,
        env={**SELECTORS["env var"][0], "HELD": "SECRET_KEY", **env})
    assert (facts["error"] == "") is starts
    assert starts or "'JWT_SECRET_KEY' is unavailable" in facts["error"]


def test_a_provider_that_may_miss_gets_no_default_either(monkeypatch):
    class Lenient:
        fail_closed = False

        def get(self, name):
            return None

    monkeypatch.setattr(secrets, "_provider_instance", Lenient())
    with pytest.raises(secrets.SecretUnavailable):
        secrets.get_signing_secret("ABSENT_KEY", "development default")


def test_a_subclass_of_the_env_provider_gets_no_default_either(monkeypatch):
    class Prefixed(secrets.EnvSecretProvider):
        def get(self, name):
            return None

    monkeypatch.setattr(secrets, "_provider_instance", Prefixed())
    with pytest.raises(secrets.SecretUnavailable):
        secrets.get_signing_secret("ABSENT_KEY", "development default")


def test_a_settings_package_importing_its_layer_is_named(project):
    facts = project(**{"__init__": STAR}, base=APPS + CALL, stand=STAR)
    warned = [w for w in facts["warnings"] if "config.settings.stand may stay" in w[2]]
    ((filename, line, _message),) = warned
    assert filename.endswith("settings/__init__.py") and line == 1


def test_a_package_importing_other_code_is_not_named(project):
    facts = project(
        package_init="from library import nested\nnested.READ\n",
        stand=APPS + host("host"))
    assert facts["warnings"] == [] and facts["error"] == ""
    assert facts["final"] == ["host"] * 4


@pytest.mark.parametrize("app, cached", [("stapel_core.django", True), ("", True)],
                         ids=["core app", "no core app"])
def test_a_settings_module_that_never_leaves_the_stack(project, app, cached):
    """``DJANGO_SETTINGS_MODULE=__main__``: a script that is its own settings."""
    script = f'''
SECRET_KEY = "k" * 60
INSTALLED_APPS = [a for a in ("django.contrib.contenttypes", "django.contrib.auth", "{app}") if a]
import json, warnings
import django
django.setup()
from library import nested
with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always")
    nested.READ
print("@@" + json.dumps({{"cached": "READ" in nested._cache, "warnings": len(caught)}}))
'''
    facts = project(script=script, stand="", env={"DJANGO_SETTINGS_MODULE": "__main__"})
    assert facts["cached"] is cached and facts["warnings"] == 0


def test_config_manifest_reads_the_executing_layers(project):
    facts = project(
        base=APPS + host("host")
        + "from stapel_core.config import resolve_settings_value\n"
        'EARLY = resolve_settings_value("READ", "stapel-nested")\n',
        stand=STAR)
    assert facts["early"] == [True, "host"]


def test_runtime_reads_are_cached_and_setting_changed_still_reloads():
    ours = AppSettings("STAPEL_LOADINGTEST", defaults={"LOADINGTEST_KEY": "default"})
    assert ours.LOADINGTEST_KEY == "default"
    assert "LOADINGTEST_KEY" in ours._cache
    with override_settings(STAPEL_LOADINGTEST={"LOADINGTEST_KEY": "host"}):
        assert ours.LOADINGTEST_KEY == "host"
    assert ours.LOADINGTEST_KEY == "default"


# ── the same rules in this process, on a module executed by hand ────


@pytest.fixture
def execute(monkeypatch):
    """``execute(source, **names)`` runs *source* as the settings module."""
    module = types.ModuleType("hand_settings")
    module.__package__ = ""
    monkeypatch.setitem(sys.modules, "hand_settings", module)
    monkeypatch.setenv("DJANGO_SETTINGS_MODULE", "hand_settings")
    monkeypatch.setattr(settings_loading, "_reads", [])
    monkeypatch.setattr(settings_loading, "_warned", set())
    monkeypatch.setattr(settings_loading, "_finished", False)
    monkeypatch.setattr(
        settings_loading, "_loading_over", lambda: settings_loading._finished)

    def run(source, **names):
        settings_loading._finished = False
        vars(module).update(names)
        exec(compile(source, "hand_settings.py", "exec"), vars(module))
        return module

    return run


@pytest.fixture
def ours():
    return AppSettings("STAPEL_HAND", defaults={"HAND_KEY": "default", "HAND_MAP": {}})


def test_in_process_read_is_answered_uncached_and_checked(execute, ours):
    with pytest.warns(EarlySettingsReadWarning, match="HAND_KEY") as caught:
        module = execute(
            'STAPEL_HAND = {"HAND_KEY": "host"}\nSEEN = [ours.HAND_KEY, ours.HAND_KEY]\n',
            ours=ours)
    assert module.SEEN == ["host", "host"]
    assert [(w.filename, w.lineno) for w in caught] == [("hand_settings.py", 2)]
    assert not ours._cache
    with override_settings(STAPEL_HAND={"HAND_KEY": "other"}):
        with pytest.raises(ImproperlyConfigured, match=r"STAPEL_HAND\['HAND_KEY'\]"):
            verify_early_reads()
        verify_early_reads()  # the records are spent


def test_in_process_equal_value_passes_and_hatch_logs(execute, ours, caplog):
    source = 'STAPEL_HAND = {"HAND_KEY": "host"}\nours.HAND_KEY\n'
    with pytest.warns(EarlySettingsReadWarning):
        execute(source, ours=ours)
    with override_settings(STAPEL_HAND={"HAND_KEY": "host"}):
        verify_early_reads()
    execute(source, ours=ours)
    with override_settings(STAPEL_CORE={"EARLY_SETTINGS_READ": "warn"}):
        with caplog.at_level(logging.ERROR, logger=settings_loading.__name__):
            verify_early_reads()
    assert "STAPEL_HAND['HAND_KEY']" in caplog.text


def test_in_process_edit_in_place_is_logged(execute, ours, caplog):
    declared = {"HAND_MAP": {"a": [1, {2}]}}
    with pytest.warns(EarlySettingsReadWarning):
        execute("ours.HAND_MAP\n", ours=ours, STAPEL_HAND=declared)
    declared["HAND_MAP"]["a"].append(3)
    with override_settings(STAPEL_HAND=declared):
        with caplog.at_level(logging.WARNING, logger=settings_loading.__name__):
            verify_early_reads()
    assert "edited in place" in caplog.text


def test_in_process_partial_django_settings(execute, monkeypatch):
    frozen = Settings("hand_settings")
    execute("HAND_LATER = 1\n")
    monkeypatch.setattr(settings, "_wrapped", frozen)
    with pytest.raises(ImproperlyConfigured, match="lacks HAND_LATER"):
        verify_early_reads()


def test_in_process_replaced_settings_object_is_not_asked(execute, monkeypatch):
    """dynaconf puts its own object behind ``django.conf.settings``; its
    ``is_overridden`` answers False for every name."""

    class Replacement:
        SETTINGS_MODULE = "hand_settings"
        INSTALLED_APPS = []

        def is_overridden(self, name):
            return False

    execute("INSTALLED_APPS = []\n")
    monkeypatch.setattr(settings, "_wrapped", Replacement())
    verify_early_reads()


def test_in_process_subclass_may_cache_a_key_of_its_own(execute):
    class Deriving(AppSettings):
        def derived(self):
            self._cache["DERIVED"] = "value"
            return "value"

    deriving = Deriving("STAPEL_DERIVING", defaults={})
    module = execute("SEEN = deriving.derived()\n", deriving=deriving)
    assert module.SEEN == "value" and not deriving._cache


def test_in_process_seams_read_the_executing_module(execute, monkeypatch):
    monkeypatch.setenv(secrets.BOOTSTRAP_PROVIDER_ENV, "boot.Provider")
    module = execute(
        "SEEN = [spec(), ttl(), resolve('HAND_FLAT'), resolve('HAND_ABSENT'), resolve('hand')]\n"
        "STAPEL_SECRETS = {'PROVIDER': 'declared.Provider'}\n"
        "SEEN.append(spec())\n",
        spec=secrets._provider_spec, ttl=secrets._cache_ttl,
        resolve=resolve_settings_value, HAND_FLAT=1, hand=1)
    assert module.SEEN == [
        "boot.Provider", 300.0, (True, 1), (False, None), (False, None), "declared.Provider"]
