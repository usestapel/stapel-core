"""A surface axis set to a false word from the environment keeps the surface closed.

``flags_on`` decides whether a URL block exists. An environment variable is a
string, and every non-empty string is truthy, so a raw ``"false"`` reaching
the flag would MOUNT the surface the operator meant to close. These tests walk
the real paths a value takes from the environment to ``gated_urls``.

AppSettings already reads a bool-declared key from the environment as a bool
(``parse_bool_word``), and the sibling libraries close their axes to the
environment (``no_env``); those paths are guards here. The paths that reached
``flags_on`` as a raw string were a host forwarding the variable into its
``STAPEL_<MOD>`` dict or a flat setting, and an env-open key declared without
a bool default.
"""
from types import SimpleNamespace

import pytest
from django.core import checks
from django.urls import path

from stapel_core.conf import AppSettings
from stapel_core.django import surface
from stapel_core.django.surface import (
    E002_AXIS_NOT_A_BOOLEAN,
    SURFACE_REGISTRY,
    axis_on,
    axis_value,
    gated_urls,
)


def _view(request):  # pragma: no cover - never called
    raise AssertionError


PATTERNS = [path("guest/", _view, name="guest")]
OFF_WORDS = ["false", "FALSE", "0", "off", "no", "", "  ", "nope", "enabled"]


@pytest.fixture(autouse=True)
def clean_registry():
    saved = dict(SURFACE_REGISTRY)
    SURFACE_REGISTRY.clear()
    yield
    SURFACE_REGISTRY.clear()
    SURFACE_REGISTRY.update(saved)


def _axis_settings(default, **kwargs):
    return AppSettings("STAPEL_TESTAXIS", defaults={"TESTAXIS_GUEST": default}, **kwargs)


@pytest.mark.parametrize("raw", OFF_WORDS)
def test_env_word_on_an_env_open_axis_does_not_mount(monkeypatch, raw):
    monkeypatch.setenv("TESTAXIS_GUEST", raw)
    conf = _axis_settings(False)
    assert gated_urls("t.guest", ("TESTAXIS_GUEST",), PATTERNS, settings=conf) == []


@pytest.mark.parametrize("raw", OFF_WORDS)
def test_env_word_on_a_no_env_axis_does_not_mount(monkeypatch, raw):
    monkeypatch.setenv("TESTAXIS_GUEST", raw)
    conf = _axis_settings(False, no_env=("TESTAXIS_GUEST",))
    assert gated_urls("t.guest", ("TESTAXIS_GUEST",), PATTERNS, settings=conf) == []


@pytest.mark.parametrize("raw", ["false", "0", "off", "no"])
def test_false_word_closes_an_axis_that_defaults_on(monkeypatch, raw):
    monkeypatch.setenv("TESTAXIS_GUEST", raw)
    conf = _axis_settings(True)
    assert gated_urls("t.guest", ("TESTAXIS_GUEST",), PATTERNS, settings=conf) == []


@pytest.mark.parametrize("raw", OFF_WORDS)
def test_env_word_on_an_axis_without_a_bool_default_does_not_mount(monkeypatch, raw):
    monkeypatch.setenv("TESTAXIS_GUEST", raw)
    conf = _axis_settings(None)
    assert gated_urls("t.guest", ("TESTAXIS_GUEST",), PATTERNS, settings=conf) == []


@pytest.mark.parametrize("raw", OFF_WORDS)
def test_env_string_passed_through_the_settings_dict_does_not_mount(settings, raw):
    settings.STAPEL_TESTAXIS = {"TESTAXIS_GUEST": raw}
    conf = _axis_settings(False)
    assert gated_urls("t.guest", ("TESTAXIS_GUEST",), PATTERNS, settings=conf) == []


@pytest.mark.parametrize("raw", OFF_WORDS)
def test_env_string_in_a_flat_setting_does_not_mount(settings, raw):
    settings.TESTAXIS_GUEST = raw
    conf = _axis_settings(False)
    assert gated_urls("t.guest", ("TESTAXIS_GUEST",), PATTERNS, settings=conf) == []


UNRECOGNISED = ["nope", "enabled", 2, ["x"]]


@pytest.mark.parametrize("raw", ["false", "0", "off", "no", *UNRECOGNISED])
def test_unrecognised_value_keeps_a_default_on_axis_closed(settings, raw):
    # General readers get the declared default (True) for "nope"; a surface
    # reads it as off, because for a surface off is always the safe side.
    settings.STAPEL_TESTAXIS = {"TESTAXIS_GUEST": raw}
    conf = _axis_settings(True)
    assert gated_urls("t.guest", ("TESTAXIS_GUEST",), PATTERNS, settings=conf) == []


@pytest.mark.parametrize("raw", UNRECOGNISED)
def test_unrecognised_env_value_keeps_a_default_on_axis_closed(monkeypatch, raw):
    monkeypatch.setenv("TESTAXIS_GUEST", str(raw))
    conf = _axis_settings(True)
    assert gated_urls("t.guest", ("TESTAXIS_GUEST",), PATTERNS, settings=conf) == []


@pytest.mark.parametrize("raw", [None, "", "  "])
def test_none_and_blank_in_settings_close_an_axis(settings, raw):
    # As bool() always read them: a host forwarding os.environ.get("X", "")
    # does not open a default-on surface.
    settings.STAPEL_TESTAXIS = {"TESTAXIS_GUEST": raw}
    on = _axis_settings(True)
    assert gated_urls("t.on", ("TESTAXIS_GUEST",), PATTERNS, settings=on) == []
    off = _axis_settings(False)
    assert gated_urls("t.off", ("TESTAXIS_GUEST",), PATTERNS, settings=off) == []


@pytest.mark.parametrize("raw", ["", "  "])
def test_blank_in_the_environment_is_unset(monkeypatch, raw):
    monkeypatch.setenv("TESTAXIS_GUEST", raw)
    on = _axis_settings(True)
    assert gated_urls("t.on", ("TESTAXIS_GUEST",), PATTERNS, settings=on) == PATTERNS


@pytest.mark.parametrize("raw", UNRECOGNISED)
def test_attribute_and_axis_on_agree_on_a_rejected_value(settings, raw):
    # The URLconf and a view's `if conf.FLAG:` give one answer.
    settings.STAPEL_TESTAXIS = {"TESTAXIS_GUEST": raw}
    conf = _axis_settings(True)
    assert conf.TESTAXIS_GUEST is True  # a general bool key: declared default
    assert gated_urls("t.guest", ("TESTAXIS_GUEST",), PATTERNS, settings=conf) == []
    assert conf.TESTAXIS_GUEST is False
    assert axis_on(conf, "TESTAXIS_GUEST") is False


class _TwoNames(AppSettings):
    def env_var_names(self, key):
        return ("P_A", "P_B")


def test_rejection_on_a_later_env_name_keeps_the_axis_closed(monkeypatch):
    monkeypatch.setenv("P_A", "")
    monkeypatch.setenv("P_B", "nope")
    conf = _TwoNames("STAPEL_TESTTWO", defaults={"GATE": True})
    assert axis_on(conf, "GATE") is False
    assert gated_urls("t.two", ("GATE",), PATTERNS, settings=conf) == []
    assert conf.GATE is False


@pytest.mark.parametrize("value", [True, 1, "true", "TRUE", " yes ", "on", "1"])
def test_true_values_mount(settings, value):
    settings.STAPEL_TESTAXIS = {"TESTAXIS_GUEST": value}
    conf = _axis_settings(False)
    assert gated_urls("t.guest", ("TESTAXIS_GUEST",), PATTERNS, settings=conf) == PATTERNS


@pytest.mark.parametrize("value,expected", [
    (True, True), (False, False), (None, False), (1, True), (0, False),
    ("true", True), ("Off", False), ("", False), ("  ", False), ("nope", None),
    (2, None), ([], None), ("enabled", None),
])
def test_axis_value(value, expected):
    assert axis_value(value) is expected


def test_enabled_override_must_be_a_bool():
    with pytest.raises(TypeError, match="enabled="):
        gated_urls("t.guest", ("F",), PATTERNS, settings=SimpleNamespace(F=False), enabled="false")


# E002: a flag that is not a boolean is named at check time.

def _e002():
    return [f for f in surface.check_surface() if f.id == E002_AXIS_NOT_A_BOOLEAN]


@pytest.mark.parametrize("value", ["nope", "enabled", 2, "redis://u:secret@h/0"])
def test_e002_names_the_setting(settings, value):
    # A key without a bool default is not coerced by AppSettings: E002's case.
    settings.STAPEL_TESTAXIS = {"TESTAXIS_GUEST": value}
    gated_urls("t.guest", ("TESTAXIS_GUEST",), PATTERNS, settings=_axis_settings(None))
    gated_urls("t.guest2", ("TESTAXIS_GUEST",), PATTERNS, settings=_axis_settings(None))
    findings = _e002()
    assert len(findings) == 1
    assert findings[0].level == checks.ERROR
    assert "STAPEL_TESTAXIS.TESTAXIS_GUEST" in findings[0].msg
    assert type(value).__name__ in findings[0].msg
    assert repr(value) not in findings[0].msg


@pytest.mark.parametrize("value", [True, False, None, 0, 1, "false", "on", "", " "])
def test_e002_is_silent_on_answers(settings, value):
    settings.STAPEL_TESTAXIS = {"TESTAXIS_GUEST": value}
    gated_urls("t.guest", ("TESTAXIS_GUEST",), PATTERNS, settings=_axis_settings(None))
    assert _e002() == []


def test_e002_sees_a_block_that_is_not_mounted():
    gated_urls("t.guest", ("F",), PATTERNS, settings=SimpleNamespace(F="nope"))
    assert SURFACE_REGISTRY["t.guest"].mounted is False
    [finding] = _e002()
    assert "SimpleNamespace.F" in finding.msg
