"""Config-gated URL surface: a route that its configuration turns off does not exist."""
from types import SimpleNamespace

import pytest
from django.core import checks
from django.urls import path

from stapel_core.django import surface
from stapel_core.django.surface import SURFACE_REGISTRY, SecurityCriticalError, gated_urls


def _view(request):  # pragma: no cover - never called
    raise AssertionError


PATTERNS = [path("guest/", _view, name="guest")]


@pytest.fixture(autouse=True)
def clean_registry():
    saved = dict(SURFACE_REGISTRY)
    SURFACE_REGISTRY.clear()
    yield
    SURFACE_REGISTRY.clear()
    SURFACE_REGISTRY.update(saved)


def test_flag_on_mounts_and_flag_off_does_not():
    on = SimpleNamespace(AUTH_GUEST=True)
    off = SimpleNamespace(AUTH_GUEST=False)
    assert gated_urls("m.guest", ("AUTH_GUEST",), PATTERNS, settings=on) == PATTERNS
    assert gated_urls("m.guest", ("AUTH_GUEST",), PATTERNS, settings=off) == []


def test_registry_describes_the_full_surface_not_the_current_config():
    off = SimpleNamespace(AUTH_GUEST=False)
    gated_urls("m.guest", ("AUTH_GUEST",), PATTERNS, settings=off)
    block = SURFACE_REGISTRY["m.guest"]
    assert block.patterns == tuple(PATTERNS)
    assert block.mounted is False
    assert surface.mounted_names() == frozenset()


def test_flags_compose_with_or():
    s = SimpleNamespace(A=False, B=True)
    assert gated_urls("m.x", ("A", "B"), PATTERNS, settings=s) == PATTERNS
    s = SimpleNamespace(A=False, B=False)
    assert gated_urls("m.x", ("A", "B"), PATTERNS, settings=s) == []


def test_explicit_enabled_overrides_the_flags():
    off = SimpleNamespace(AUTH_GUEST=False)
    assert gated_urls("m.g", ("AUTH_GUEST",), PATTERNS, settings=off, enabled=True) == PATTERNS
    on = SimpleNamespace(AUTH_GUEST=True)
    assert gated_urls("m.g", ("AUTH_GUEST",), PATTERNS, settings=on, enabled=False) == []


def test_always_on_block_must_say_why():
    s = SimpleNamespace()
    with pytest.raises(ValueError, match="say why"):
        gated_urls("m.always", (), PATTERNS, settings=s)
    assert gated_urls("m.always", (), PATTERNS, settings=s, reason="sessions plumbing") == PATTERNS


def _check():
    return surface.check_surface()


def test_check_is_silent_when_the_config_and_the_mount_agree():
    gated_urls("m.guest", ("F",), PATTERNS, settings=SimpleNamespace(F=True))
    gated_urls("m.admin", ("G",), PATTERNS, settings=SimpleNamespace(G=False))
    assert _check() == []


def test_check_warns_for_a_block_forced_on_against_its_flags():
    gated_urls("m.pw", ("F",), PATTERNS, settings=SimpleNamespace(F=False), enabled=True)
    found = _check()
    assert [f.id for f in found] == [surface.W001_BLOCK_MOUNTED_OFF]
    assert isinstance(found[0], checks.Warning)


def test_check_is_an_unsilenceable_error_for_a_sensitive_block():
    gated_urls(
        "m.keys", ("F",), PATTERNS, settings=SimpleNamespace(F=False),
        enabled=True, sensitive=True,
    )
    found = _check()
    assert [f.id for f in found] == [surface.E001_SENSITIVE_BLOCK_MOUNTED_OFF]
    assert isinstance(found[0], SecurityCriticalError)
