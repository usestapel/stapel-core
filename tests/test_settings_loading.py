"""Library settings read while the host's settings modules are executing.

Import order is the subject, so each case is a real project in its own
process: a ``config.settings`` package, a library with one ``AppSettings`` per
key style, and a factory the settings module calls.
"""
import json
import os
import subprocess
import sys

import pytest
from django.test import override_settings

from stapel_core.conf import AppSettings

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

    def run(*args, script=RUN, env=None, **layers):
        package = tmp_path / "config" / "settings"
        package.mkdir(parents=True)
        for directory in (tmp_path / "config", package):
            (directory / "__init__.py").write_text("")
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


def test_a_later_in_place_edit_is_a_change(project):
    facts = project(
        base=APPS + 'STAPEL_NESTED = {"PLANS": {"a": {"limit": 1}}}\n'
        "from library import nested\nnested.PLANS\n",
        stand=STAR + 'STAPEL_NESTED["PLANS"]["a"]["limit"] = 2\n')
    assert "STAPEL_NESTED['PLANS']" in facts["error"]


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
    assert "EarlySettingsReadWarning" not in facts["stderr"]


def test_declared_secret_provider_applies_after_startup(project, tmp_path):
    (tmp_path / "provider.py").write_text(PROVIDER)
    facts = project(
        script=SECRETS_RUN, base=SECRETS_BASE,
        stand=STAR + 'STAPEL_SECRETS = {"PROVIDER": "provider.Provider"}\n')
    assert facts["runtime"] == "provided"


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
