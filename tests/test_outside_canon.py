"""``gated_urls(..., outside_canon=...)``: the one declared exemption from
``stapel_core.mounts.E004`` (module surface containment), listed as I001."""
import itertools
import sys
import types
from types import SimpleNamespace

import pytest
from django.core import checks
from django.http import HttpResponse
from django.urls import include, path

from stapel_core.django.checks import (
    E004_MODULE_OUTSIDE_CANON,
    I001_DECLARED_OUTSIDE_CANON,
    check_module_surface_containment,
)
from stapel_core.django.surface import SURFACE_REGISTRY, gated_urls

REASON = "OAuth 2.1 fixes /o/ and /.well-known/ at the root"
ON = SimpleNamespace(OAUTH_SERVER=True)
OFF = SimpleNamespace(OAUTH_SERVER=False)
_counter = itertools.count()


def _owned_by(module_name):
    def _v(request, *args, **kwargs):  # pragma: no cover - never called
        return HttpResponse("ok")

    _v.__module__ = module_name
    return _v


def _oauth_patterns():
    view = _owned_by("stapel_oauthsrv.views")
    return [
        path("o/authorize/", view, name="authorize"),
        path(".well-known/oauth-authorization-server", view, name="metadata"),
    ]


@pytest.fixture(autouse=True)
def clean_registry():
    saved = dict(SURFACE_REGISTRY)
    SURFACE_REGISTRY.clear()
    yield
    SURFACE_REGISTRY.clear()
    SURFACE_REGISTRY.update(saved)


@pytest.fixture
def urlconf(settings, monkeypatch):
    """Install *patterns* as a fresh ROOT_URLCONF module."""

    def _set(patterns):
        name = f"tests._outside_canon_urls_{next(_counter)}"
        module = types.ModuleType(name)
        module.urlpatterns = patterns
        monkeypatch.setitem(sys.modules, name, module)
        settings.ROOT_URLCONF = name

    return _set


@pytest.fixture(autouse=True)
def stapel_app(monkeypatch):
    import django.apps

    app = SimpleNamespace(name="stapel_oauthsrv", label="oauthsrv")
    monkeypatch.setattr(django.apps.apps, "get_app_configs", lambda: [app])


def _ids(findings):
    return sorted(f.id for f in findings)


def test_exempt_block_passes_e004_and_is_listed(urlconf):
    block = gated_urls("oauthsrv.server", ("OAUTH_SERVER",), _oauth_patterns(),
                       settings=ON, outside_canon=REASON)
    urlconf(block)
    findings = check_module_surface_containment()
    assert _ids(findings) == [I001_DECLARED_OUTSIDE_CANON] * 2
    for finding in findings:
        assert finding.level == checks.INFO and not finding.is_serious()
        assert "'oauthsrv.server'" in finding.msg and REASON in finding.msg
    assert {f.msg.split("'")[3] for f in findings} == {
        "o/authorize/", ".well-known/oauth-authorization-server"}


def test_same_block_without_the_declaration_is_e004(urlconf):
    urlconf(gated_urls("oauthsrv.server", ("OAUTH_SERVER",), _oauth_patterns(),
                       settings=ON))
    assert _ids(check_module_surface_containment()) == [E004_MODULE_OUTSIDE_CANON] * 2


def test_other_patterns_of_the_same_module_are_still_checked(urlconf):
    stray = path("oauthsrv/dashboard/", _owned_by("stapel_oauthsrv.views"))
    canonical = path("oauthsrv/api/v1/clients/", _owned_by("stapel_oauthsrv.views"))
    urlconf([
        *gated_urls("oauthsrv.server", ("OAUTH_SERVER",), _oauth_patterns(),
                    settings=ON, outside_canon=REASON),
        stray,
        canonical,
    ])
    findings = check_module_surface_containment()
    errors = [f for f in findings if f.id == E004_MODULE_OUTSIDE_CANON]
    assert len(errors) == 1 and "oauthsrv/dashboard/" in errors[0].msg
    assert _ids(findings).count(I001_DECLARED_OUTSIDE_CANON) == 2


def test_a_second_non_exempt_block_of_the_module_is_still_checked(urlconf):
    urlconf([
        *gated_urls("oauthsrv.server", ("OAUTH_SERVER",), _oauth_patterns(),
                    settings=ON, outside_canon=REASON),
        *gated_urls("oauthsrv.extra", ("OAUTH_SERVER",),
                    [path("oauthsrv/consent/", _owned_by("stapel_oauthsrv.views"))],
                    settings=ON),
    ])
    errors = [f for f in check_module_surface_containment()
              if f.id == E004_MODULE_OUTSIDE_CANON]
    assert len(errors) == 1 and "oauthsrv/consent/" in errors[0].msg


@pytest.mark.parametrize("blank", [" ", "\t\n  "])
def test_blank_reason_is_rejected(blank):
    with pytest.raises(ValueError, match="outside_canon"):
        gated_urls("oauthsrv.server", ("OAUTH_SERVER",), _oauth_patterns(),
                   settings=ON, outside_canon=blank)
    assert "oauthsrv.server" not in SURFACE_REGISTRY


def test_non_string_reason_is_rejected():
    with pytest.raises(TypeError, match="outside_canon"):
        gated_urls("oauthsrv.server", ("OAUTH_SERVER",), _oauth_patterns(),
                   settings=ON, outside_canon=True)


@pytest.mark.parametrize("kwargs", [{"settings": OFF}, {"settings": ON, "enabled": False}])
def test_unmounted_block_yields_nothing(urlconf, kwargs):
    urlconf(gated_urls("oauthsrv.server", ("OAUTH_SERVER",), _oauth_patterns(),
                       outside_canon=REASON, **kwargs))
    assert check_module_surface_containment() == []


def test_declaration_survives_include_and_prefix(urlconf, monkeypatch):
    inner = types.ModuleType("tests._outside_canon_included")
    inner.urlpatterns = gated_urls(
        "oauthsrv.server", ("OAUTH_SERVER",),
        [path("srv/", include(_oauth_patterns()))],
        settings=ON, outside_canon=REASON)
    monkeypatch.setitem(sys.modules, inner.__name__, inner)
    urlconf([
        path("auth/", include((inner.__name__, "oauthsrv"), namespace="oauthsrv")),
        path("edge/", include(inner.urlpatterns)),
    ])
    findings = check_module_surface_containment()
    assert _ids(findings) == [I001_DECLARED_OUTSIDE_CANON] * 4
    paths = {f.msg.split("'")[3] for f in findings}
    assert paths == {
        "auth/srv/o/authorize/", "auth/srv/.well-known/oauth-authorization-server",
        "edge/srv/o/authorize/", "edge/srv/.well-known/oauth-authorization-server",
    }


def test_reason_is_in_the_registry():
    gated_urls("oauthsrv.server", ("OAUTH_SERVER",), _oauth_patterns(),
               settings=ON, outside_canon=f"  {REASON}  ")
    gated_urls("oauthsrv.api", ("OAUTH_SERVER",), _oauth_patterns(), settings=ON)
    assert SURFACE_REGISTRY["oauthsrv.server"].outside_canon == REASON
    assert SURFACE_REGISTRY["oauthsrv.api"].outside_canon == ""


def test_exemption_follows_the_mounted_block_not_the_pattern_objects(urlconf):
    """Only a MOUNTED block exempts: the same patterns served by hand while
    the block is off are an ordinary module route again."""
    patterns = _oauth_patterns()
    assert gated_urls("oauthsrv.server", ("OAUTH_SERVER",), patterns,
                      settings=OFF, outside_canon=REASON) == []
    urlconf(list(patterns))
    assert _ids(check_module_surface_containment()) == [E004_MODULE_OUTSIDE_CANON] * 2


def test_a_hand_mounted_route_at_an_exempt_path_is_still_e004(urlconf):
    """Exemption is per pattern object, not per path string."""
    urlconf([
        *gated_urls("oauthsrv.server", ("OAUTH_SERVER",), _oauth_patterns(),
                    settings=ON, outside_canon=REASON),
        path("o/authorize/", _owned_by("stapel_oauthsrv.views")),
    ])
    errors = [f for f in check_module_surface_containment()
              if f.id == E004_MODULE_OUTSIDE_CANON]
    assert len(errors) == 1 and "'o/authorize/'" in errors[0].msg


def test_same_pattern_objects_in_a_second_undeclared_block_stay_exempt(urlconf):
    """Documented: the exemption follows the pattern objects, wherever they
    are mounted, and I001 names the declaring block."""
    patterns = _oauth_patterns()
    urlconf([
        *gated_urls("oauthsrv.server", ("OAUTH_SERVER",), patterns,
                    settings=ON, outside_canon=REASON),
        path("again/", include(gated_urls("oauthsrv.again", ("OAUTH_SERVER",),
                                          patterns, settings=ON))),
    ])
    findings = check_module_surface_containment()
    assert _ids(findings) == [I001_DECLARED_OUTSIDE_CANON] * 4
    assert all("'oauthsrv.server'" in f.msg for f in findings)


def test_an_included_module_block_exempts_every_leaf_of_that_module(urlconf, monkeypatch):
    """Documented reach: include("<module>") inside a declared block exempts
    all of that module's leaves, another library's views included."""
    inner = types.ModuleType("tests._outside_canon_whole_module")
    inner.urlpatterns = [
        *_oauth_patterns(),
        path("foreign/page/", _owned_by("stapel_foreign.views")),
    ]
    monkeypatch.setitem(sys.modules, inner.__name__, inner)
    import django.apps

    apps = [SimpleNamespace(name="stapel_oauthsrv", label="oauthsrv"),
            SimpleNamespace(name="stapel_foreign", label="foreign")]
    monkeypatch.setattr(django.apps.apps, "get_app_configs", lambda: apps)
    urlconf(gated_urls("oauthsrv.server", ("OAUTH_SERVER",),
                       [path("", include(inner.__name__))],
                       settings=ON, outside_canon=REASON))
    findings = check_module_surface_containment()
    assert _ids(findings) == [I001_DECLARED_OUTSIDE_CANON] * 3
    assert any("'foreign'" in f.msg and "foreign/page/" in f.msg for f in findings)


def test_the_exemption_holds_when_this_check_is_the_first_to_load_the_urlconf(
    tmp_path, monkeypatch, settings
):
    """Django does not fix the order of checks. A URLconf registers its blocks
    when it is first imported; this check must not read the registry before
    that import (the exemption was lost whenever it ran first)."""
    from django.urls import clear_url_caches

    name = f"_outside_canon_lazy_urls_{next(_counter)}"
    (tmp_path / f"{name}.py").write_text(
        "from types import SimpleNamespace\n"
        "from django.http import HttpResponse\n"
        "from django.urls import path\n"
        "from stapel_core.django.surface import gated_urls\n"
        "def view(request):\n    return HttpResponse('ok')\n"
        "view.__module__ = 'stapel_oauthsrv.views'\n"
        "urlpatterns = gated_urls('oauthsrv.server', ('OAUTH_SERVER',),\n"
        "    [path('o/authorize/', view)], settings=SimpleNamespace(OAUTH_SERVER=True),\n"
        f"    outside_canon={REASON!r})\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    settings.ROOT_URLCONF = name
    clear_url_caches()
    try:
        assert not SURFACE_REGISTRY
        assert _ids(check_module_surface_containment()) == [I001_DECLARED_OUTSIDE_CANON]
    finally:
        clear_url_caches()
        sys.modules.pop(name, None)
