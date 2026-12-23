"""The startup guard on signing keys (stapel_core.django.prodguard)."""
import ast
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from stapel_core import secrets
from stapel_core.django import prodguard
from stapel_core.django.prodguard import (
    SHIPPED_SECRET_KEYS,
    is_shipped_secret_key,
    verify_signing_keys,
)

# The shape startproject generates: Django's prefix and 50 random characters.
STARTPROJECT_KEY = "django-insecure-" + "k3$v" * 12 + "z9"
REAL_KEY = "Zk3v9QpL" * 8
OTHER_KEY = "p7Wm2xRt" * 8
PROTOTYPE = {"PRESET": "private_space", "OPTIONS": {"stage": "prototype"}}
LIVE = {"PRESET": "private_space", "OPTIONS": {"stage": "live"}}


@pytest.mark.parametrize("key", [k.format(slug="my-app_2") for k in SHIPPED_SECRET_KEYS])
@pytest.mark.parametrize("posture", [None, LIVE], ids=["undeclared", "live"])
def test_a_shipped_key_refuses_to_start(key, posture):
    with override_settings(SECRET_KEY=key, DEBUG=False, STAPEL_POSTURE=posture):
        with pytest.raises(ImproperlyConfigured) as refusal:
            verify_signing_keys()
    assert "shipped with the framework" in str(refusal.value)
    assert key not in str(refusal.value)


# Values as projects carry them: every key literal in the history of the core
# settings and of the stapel-tools templates.
@pytest.mark.parametrize("key", [
    "django-insecure-auth-service-change-this-in-production",
    "django-insecure-change-this-in-production",
    "django-insecure-shop-change-this",
    "django-insecure-my_shop-2-dev-only",
    "django-insecure-dev-shop-committed-local-only-never-deploy",
    "django-insecure-dev-shop-jwt-committed-local-only",
    "django-insecure-boot-smoke-only",
    "django-insecure-codegen-only",
    "shop-test-only-not-a-deployment-secret-0123456789",
    "change_me_to_a_long_random_string",
    "change_me_to_another_long_random_string",
    " change_me_to_a_long_random_string\n",
])
def test_every_key_ever_shipped_is_recognised(key):
    assert is_shipped_secret_key(key)


@pytest.mark.parametrize("key", [
    STARTPROJECT_KEY,
    REAL_KEY,
    "test-secret-key-not-for-production",
    "codegen-not-a-real-secret",
    "x" + "change_me_to_a_long_random_string",
])
def test_other_keys_are_not_taken_for_shipped_ones(key):
    assert not is_shipped_secret_key(key)


@pytest.mark.parametrize("key", [
    "test-secret-key-not-for-production", "codegen-not-a-real-secret",
])
def test_the_keys_of_library_test_suites_start(key):
    """Those suites run without DEBUG and without a posture."""
    with override_settings(SECRET_KEY=key, DEBUG=False):
        verify_signing_keys()


@pytest.mark.parametrize("key", ["", " \n"], ids=["empty", "blank"])
def test_an_empty_key_refuses_to_start(key):
    with override_settings(SECRET_KEY=key, DEBUG=False):
        with pytest.raises(ImproperlyConfigured, match="SECRET_KEY is empty.*throwaway"):
            verify_signing_keys()


@pytest.mark.parametrize("fallbacks, lines", [
    ([REAL_KEY], 0), ([REAL_KEY, SHIPPED_SECRET_KEYS[0]], 1), (["", " "], 1),
], ids=["real", "shipped", "empty"])
def test_a_public_fallback_key_is_logged_once(fallbacks, lines, caplog):
    with override_settings(
        SECRET_KEY=REAL_KEY, JWT_SECRET_KEY=OTHER_KEY,
        SECRET_KEY_FALLBACKS=fallbacks, DEBUG=False,
    ):
        with caplog.at_level(logging.WARNING, logger=prodguard.__name__):
            verify_signing_keys()
    assert len(caplog.records) == lines
    assert SHIPPED_SECRET_KEYS[0] not in caplog.text


@pytest.mark.parametrize("debug", [True, False])
def test_an_empty_jwt_key_of_a_selected_provider_refuses(debug, monkeypatch):
    class Provider:
        def get(self, name):
            return None

    monkeypatch.setattr(secrets, "_resolve_provider", Provider)
    base = {"SECRET_KEY": REAL_KEY, "JWT_SECRET_KEY": "", "DEBUG": debug}
    with override_settings(**base, JWT_ALGORITHM="RS256"):
        verify_signing_keys()
    with override_settings(**base, JWT_ALGORITHM="HS256"):
        with pytest.raises(secrets.SecretUnavailable, match="JWT_SECRET_KEY"):
            verify_signing_keys()


@pytest.mark.parametrize("key", ["", SHIPPED_SECRET_KEYS[0]], ids=["empty", "shipped"])
@pytest.mark.parametrize("exempt", [
    {"DEBUG": True}, {"DEBUG": False, "STAPEL_POSTURE": PROTOTYPE},
], ids=["debug", "prototype"])
def test_debug_and_the_prototype_stage_start(key, exempt, caplog):
    with override_settings(SECRET_KEY=key, **exempt):
        verify_signing_keys()
    assert not caplog.records


def test_the_check_switch_does_not_open_the_guard():
    with override_settings(
        SECRET_KEY=SHIPPED_SECRET_KEYS[0], DEBUG=False, STAPEL_PRODGUARD="off"
    ):
        with pytest.raises(ImproperlyConfigured):
            verify_signing_keys()


@pytest.mark.parametrize("key, lines", [
    (STARTPROJECT_KEY, 1), ("short-but-unique", 1), (REAL_KEY, 0),
], ids=["startproject", "short", "real"])
def test_other_keys_start_and_weak_ones_are_logged(key, lines, caplog):
    with override_settings(SECRET_KEY=key, JWT_SECRET_KEY=OTHER_KEY, DEBUG=False):
        with caplog.at_level(logging.WARNING, logger=prodguard.__name__):
            verify_signing_keys()
    assert len(caplog.records) == lines
    assert key not in caplog.text


@pytest.mark.parametrize("secret, posture", [
    (REAL_KEY, None), (REAL_KEY, PROTOTYPE), ("", PROTOTYPE),
], ids=["undeclared", "prototype", "prototype, no SECRET_KEY"])
def test_the_jwt_key_of_generated_test_suites_is_logged_once(secret, posture, caplog):
    key = "shop-test-only-not-a-deployment-secret-0123456789"
    names = {"SECRET_KEY": secret, "JWT_SECRET_KEY": key, "STAPEL_POSTURE": posture}
    with caplog.at_level(logging.WARNING, logger=prodguard.__name__):
        with override_settings(**names, DEBUG=True):
            verify_signing_keys()
        assert not caplog.records
        with override_settings(**names, DEBUG=False):
            verify_signing_keys()
    (record,) = caplog.records
    assert "signed with a publicly known key" in record.getMessage()
    assert 'os.environ.setdefault("JWT_SECRET_KEY", os.urandom(48).hex())' in record.getMessage()
    assert "A later release refuses this key" in record.getMessage()
    assert key not in caplog.text


@pytest.mark.parametrize("key", [
    k.format(slug="app") for k in SHIPPED_SECRET_KEYS
    if k != prodguard.GENERATED_TEST_SUITE_SECRET_KEY
])
def test_a_shipped_jwt_key_starts_and_is_logged_once(key, caplog):
    with override_settings(SECRET_KEY=REAL_KEY, JWT_SECRET_KEY=key, DEBUG=False):
        with caplog.at_level(logging.WARNING, logger=prodguard.__name__):
            verify_signing_keys()
    (record,) = caplog.records
    assert "key that signs JWTs is a value shipped" in record.getMessage()
    assert "issuing or verifying a token fails until JWT_SECRET_KEY is set" in record.getMessage()
    assert "A later release will refuse to start" in record.getMessage()
    assert key not in caplog.text


@pytest.mark.parametrize("exempt", [
    {"DEBUG": True},
    {"DEBUG": False, "STAPEL_POSTURE": PROTOTYPE},
    {"DEBUG": False, "JWT_ALGORITHM": "RS256"},
], ids=["debug", "prototype", "rs256"])
def test_a_shipped_jwt_key_is_no_matter_when_exempt_or_unused(exempt, caplog):
    with override_settings(
        SECRET_KEY=REAL_KEY, JWT_SECRET_KEY=SHIPPED_SECRET_KEYS[0], **exempt
    ):
        verify_signing_keys()
    assert not caplog.records


@pytest.mark.parametrize("declared", [True, False], ids=["same value", "fallback"])
def test_a_jwt_key_shared_with_secret_key_is_logged_once(declared, caplog):
    with override_settings(SECRET_KEY=REAL_KEY, JWT_SECRET_KEY=REAL_KEY, DEBUG=False):
        if not declared:
            from django.conf import settings
            del settings.JWT_SECRET_KEY
        with caplog.at_level(logging.WARNING, logger=prodguard.__name__):
            verify_signing_keys()
    (record,) = caplog.records
    assert "JWTs are signed with SECRET_KEY" in record.getMessage()
    assert REAL_KEY not in caplog.text


def documented_check():
    changelog = Path(__file__).parents[1] / "CHANGELOG.md"
    (check,) = re.findall(
        r"```python\n(import re\nfrom django\.conf import settings as s\n.*?)```",
        changelog.read_text(encoding="utf-8"), re.S)
    return check


def test_the_documented_check_knows_every_shipped_key():
    patterns = re.search(r"^P = (\[.*?^\])", documented_check(), re.S | re.M)[1]
    assert ast.literal_eval(patterns) == [
        *(key.replace("{slug}", ".+") for key in SHIPPED_SECRET_KEYS), ""]


@pytest.mark.parametrize("values, found", [
    ({"SECRET_KEY": REAL_KEY, "JWT_SECRET_KEY": OTHER_KEY}, (False, False, False)),
    ({"SECRET_KEY": REAL_KEY, "JWT_SECRET_KEY": "django-insecure-shop-dev-only"}, (False, True, False)),
    ({"SECRET_KEY": REAL_KEY,
      "JWT_SECRET_KEY": "shop-test-only-not-a-deployment-secret-0123456789"}, (False, False, True)),
    ({"SECRET_KEY": " change_me_to_a_long_random_string", "JWT_SECRET_KEY": REAL_KEY}, (True, False, False)),
    ({"SECRET_KEY": "", "JWT_SECRET_KEY": ""}, (True, True, False)),
    ({"SECRET_KEY": REAL_KEY, "JWT_SECRET_KEY": "", "JWT_ALGORITHM": "RS256"}, (False, False, False)),
], ids=["own", "shipped jwt", "test jwt", "shipped secret", "empty", "rs256"])
def test_the_documented_check_prints_only_booleans(values, found, capsys):
    with override_settings(**values, DEBUG=False):
        exec(documented_check(), {})
    assert capsys.readouterr().out == (
        f"SECRET_KEY empty or shipped: {found[0]}\n"
        f"JWT key stops tokens: {found[1]}\n"
        f"JWT key is the public test value, only logged: {found[2]}\n"
        "DEBUG: False\n")


def test_the_defaults_of_the_core_settings_are_listed():
    """A key default in the shipped settings is a listed literal, or another
    setting that is checked itself."""
    source = Path(prodguard.__file__).with_name("settings.py").read_text(encoding="utf-8")
    defaults = [
        (node.targets[0].id, node.value.args[1])
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
        and getattr(node.targets[0], "id", "") in ("SECRET_KEY", "JWT_SECRET_KEY")
    ]
    assert {name for name, _default in defaults} == {"SECRET_KEY", "JWT_SECRET_KEY"}
    for name, default in defaults:
        if name == "JWT_SECRET_KEY" and getattr(default, "id", None) == "SECRET_KEY":
            continue
        assert is_shipped_secret_key(default.value)


@pytest.mark.parametrize("key, starts", [("", False), (REAL_KEY, True)], ids=["empty", "real"])
def test_the_guard_runs_at_startup(tmp_path, key, starts):
    """Out of process: ``ready()`` is what a WSGI/ASGI server executes."""
    (tmp_path / "guard_settings.py").write_text(
        f"SECRET_KEY = {key!r}\n"
        'INSTALLED_APPS = ["django.contrib.contenttypes", "django.contrib.auth",'
        ' "stapel_core.django"]\n')
    result = subprocess.run(
        [sys.executable, "-c",
         "from django.core.wsgi import get_wsgi_application; get_wsgi_application()"],
        cwd=tmp_path, capture_output=True, text=True, timeout=120,
        env={**os.environ, "DJANGO_SETTINGS_MODULE": "guard_settings"})
    assert (result.returncode == 0) is starts, result.stderr
    assert ("SECRET_KEY is empty" in result.stderr) is not starts
