"""Regression test for the drf-spectacular import-order bug.

Root cause (see ``stapel_core.django.apps._unpoison_spectacular_settings``):
importing ``stapel_core.django`` eagerly pulls in ``drf_spectacular.openapi.
AutoSchema`` (via ``openapi/schemas.py``), which cascades into importing
``drf_spectacular.settings`` — a module whose body constructs the
process-wide ``spectacular_settings`` singleton by snapshotting
``django.conf.settings.SPECTACULAR_SETTINGS`` *at import time*. Projects that
write their settings module as::

    from stapel_core.django.settings import *   # triggers the cascade above
    ...
    SPECTACULAR_SETTINGS = get_spectacular_settings(...)   # further down

end up with the singleton snapshotting an empty ``SPECTACULAR_SETTINGS``
(the project's real assignment hasn't executed yet), permanently pinning
``TITLE=''`` / ``VERSION='0.0.0'`` for the rest of the process —
drf-spectacular never re-reads the setting afterwards.

This test reproduces that exact ordering (singleton built before the real
setting is visible), then verifies ``CommonDjangoConfig.ready()``'s
``_unpoison_spectacular_settings`` patches the already-built singleton back
in line with the project's actual ``SPECTACULAR_SETTINGS`` — the same
apply_patches seam the stapel-example-monolith previously had to apply
locally in its own ``AppConfig.ready()`` before this framework-level fix.
"""
import importlib
import sys

import pytest
from django.test import override_settings

from stapel_core.django.apps import _unpoison_spectacular_settings


def _reimport_spectacular_settings_module():
    """Force a fresh import of ``drf_spectacular.settings``, snapshotting
    whatever ``SPECTACULAR_SETTINGS`` is visible on ``django.conf.settings``
    at the moment of import — exactly what happens the first time any code
    path (e.g. ``stapel_core.django.openapi.schemas``) imports it."""
    sys.modules.pop("drf_spectacular.settings", None)
    return importlib.import_module("drf_spectacular.settings")


@pytest.fixture
def broken_order_singleton():
    """Simulate 'singleton built before settings' — the exact broken order.

    Rebuilds the drf-spectacular settings singleton while
    ``SPECTACULAR_SETTINGS`` is unset (empty defaults: ``TITLE=''``,
    ``VERSION='0.0.0'``), mirroring a project settings module that imports
    ``stapel_core.django.settings`` (triggering the eager
    ``drf_spectacular.settings`` import) *before* reaching its own
    ``SPECTACULAR_SETTINGS = get_spectacular_settings(...)`` line.

    Restores the singleton to a clean, correctly-ordered state afterwards so
    this test can't leak a poisoned global into the rest of the suite.
    """
    # The ambient test settings (tests/conftest.py) never set
    # SPECTACULAR_SETTINGS, so importing fresh here reproduces exactly what
    # happens when a project's settings module hasn't reached its own
    # ``SPECTACULAR_SETTINGS = get_spectacular_settings(...)`` line yet.
    from django.conf import settings as django_settings

    assert getattr(django_settings, "SPECTACULAR_SETTINGS", None) is None

    module = _reimport_spectacular_settings_module()
    poisoned = module.spectacular_settings
    assert poisoned.TITLE == ""
    assert poisoned.VERSION == "0.0.0"

    yield poisoned

    # Cleanup: rebuild once more under real (whatever conftest configured)
    # settings so later tests in the session see a sane singleton.
    _reimport_spectacular_settings_module()


class TestSpectacularImportOrderBug:
    def test_poisoned_singleton_is_patched_from_real_settings(self, broken_order_singleton):
        real = {
            "TITLE": "My Real Project",
            "VERSION": "3.2.1",
            "DESCRIPTION": "Real description",
        }
        with override_settings(SPECTACULAR_SETTINGS=real):
            patches = _unpoison_spectacular_settings()

            assert patches == real
            assert broken_order_singleton.TITLE == "My Real Project"
            assert broken_order_singleton.VERSION == "3.2.1"
            assert broken_order_singleton.DESCRIPTION == "Real description"

    def test_revert_proof_without_patch_bug_reproduces(self, broken_order_singleton):
        """Sanity check that the fixture actually reproduces the bug: with
        no patch applied, the singleton stays pinned to the empty defaults
        even though real settings are now in effect. This is the assertion
        that goes RED if ``_unpoison_spectacular_settings`` is reverted from
        being called anywhere and nothing else fixes the singleton up."""
        real = {"TITLE": "My Real Project", "VERSION": "3.2.1"}
        with override_settings(SPECTACULAR_SETTINGS=real):
            # No call to _unpoison_spectacular_settings() here.
            assert broken_order_singleton.TITLE == ""
            assert broken_order_singleton.VERSION == "0.0.0"

    def test_idempotent_second_call_is_a_noop(self, broken_order_singleton):
        real = {"TITLE": "My Real Project", "VERSION": "3.2.1"}
        with override_settings(SPECTACULAR_SETTINGS=real):
            first = _unpoison_spectacular_settings()
            assert first == real

            second = _unpoison_spectacular_settings()
            assert second == {}
            assert broken_order_singleton.TITLE == "My Real Project"
            assert broken_order_singleton.VERSION == "3.2.1"

    def test_zero_effect_when_order_was_correct(self):
        """If the singleton is (re)built *after* SPECTACULAR_SETTINGS is
        already set — the correct order — the values already match and no
        patch is applied."""
        real = {"TITLE": "Correctly Ordered", "VERSION": "1.0.0"}
        with override_settings(SPECTACULAR_SETTINGS=real):
            module = _reimport_spectacular_settings_module()
            assert module.spectacular_settings.TITLE == "Correctly Ordered"

            patches = _unpoison_spectacular_settings()

            assert patches == {}
            assert module.spectacular_settings.TITLE == "Correctly Ordered"

        # Cleanup: rebuild once more so this test doesn't leak state either.
        _reimport_spectacular_settings_module()

    def test_missing_drf_spectacular_is_a_noop(self, monkeypatch):
        import builtins

        real_import = builtins.__import__

        def _fake_import(name, *args, **kwargs):
            if name == "drf_spectacular.settings" or name.startswith("drf_spectacular.settings."):
                raise ImportError("simulated: drf-spectacular not installed")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _fake_import)
        assert _unpoison_spectacular_settings() == {}


def test_unpoisoning_does_not_rebind_drf_base_apiview():
    """The fix must not leak past drf-spectacular's own views.

    `drf_spectacular.views` does `from rest_framework.views import APIView`,
    so a naive `inspect.getmembers(..., isclass)` walk yields DRF's BASE class
    alongside SpectacularAPIView. Rebinding `permission_classes` there changes
    the default for every view in the process that does not declare its own —
    which took passkey and TOTP endpoints staff-only at runtime in every
    service declaring SPECTACULAR_SETTINGS, i.e. it locked ordinary users out
    of logging in. The schema being staff-only must cost exactly the schema.
    """
    from rest_framework.views import APIView

    from stapel_core.django.apps import _unpoison_serve_permissions

    before = list(getattr(APIView, "permission_classes", ()) or ())

    class _Settings:
        SERVE_PERMISSIONS = None

    _unpoison_serve_permissions(
        _Settings(), ["rest_framework.permissions.IsAdminUser"]
    )

    assert list(getattr(APIView, "permission_classes", ()) or ()) == before, (
        "stapel rebound rest_framework.views.APIView.permission_classes — "
        "every view relying on DRF defaults just changed permission"
    )


def host_postprocessing_hook(result, generator, request, public):
    result["info"]["x-host-hook"] = True
    return result


class TestHostKeysSurviveUnpoisoning:
    """Every key a host puts in SPECTACULAR_SETTINGS must reach the singleton
    drf-spectacular's generator actually uses, and be effective in the schema
    it emits — not merely present in a dict."""

    HOOK = f"{__name__}.host_postprocessing_hook"
    ENUM_HOOK = "drf_spectacular.hooks.postprocess_schema_enums"
    CORE_HOOK = "stapel_core.django.openapi.extensions.stapel_postprocessing_hook"
    TAGS_HOOK = "stapel_core.django.openapi.schemas.postprocess_schema_tags"

    @pytest.fixture
    def live_singleton(self, monkeypatch):
        """One singleton shared by every drf-spectacular module.

        Earlier tests in this file re-import ``drf_spectacular.settings``, which
        leaves modules imported before and after that holding different
        singleton objects. Point them all at one, so the schema generated here
        reads exactly the object ``_unpoison_spectacular_settings`` patched.
        """
        import drf_spectacular.generators  # noqa: F401
        import drf_spectacular.hooks  # noqa: F401
        from drf_spectacular import plumbing

        live = sys.modules["drf_spectacular.settings"].spectacular_settings
        for name, module in list(sys.modules.items()):
            if name.startswith("drf_spectacular") and hasattr(module, "spectacular_settings"):
                monkeypatch.setattr(module, "spectacular_settings", live)
        live.clear_patches()
        plumbing._load_enum_name_overrides.cache_clear()
        yield live
        live.clear_patches()
        plumbing._load_enum_name_overrides.cache_clear()

    @staticmethod
    def _schema():
        from django.urls import path
        from drf_spectacular.generators import SchemaGenerator
        from rest_framework import serializers
        from rest_framework.response import Response
        from rest_framework.views import APIView

        class PaintSerializer(serializers.Serializer):
            shade = serializers.ChoiceField(choices=["r", "g"])

        class PaintView(APIView):
            serializer_class = PaintSerializer

            def get(self, request):
                return Response(PaintSerializer({"shade": "r"}).data)

        return SchemaGenerator(patterns=[path("api/paint/", PaintView.as_view())]).get_schema(
            request=None, public=True
        )

    def test_enum_overrides_and_custom_hook_are_effective(self, live_singleton):
        real = {
            "TITLE": "Host",
            "VERSION": "1.2.3",
            "ENUM_NAME_OVERRIDES": {"ColourEnum": ["r", "g"]},
            "POSTPROCESSING_HOOKS": [self.ENUM_HOOK, self.HOOK],
        }
        with override_settings(SPECTACULAR_SETTINGS=real):
            _unpoison_spectacular_settings()
            schema = self._schema()

        schemas = schema["components"]["schemas"]
        assert "ColourEnum" in schemas and "ShadeEnum" not in schemas
        assert schema["info"]["x-host-hook"] is True
        assert schema["info"]["title"] == "Host"

    def test_hooks_merge_host_first_then_core_without_duplicates(self, live_singleton):
        real = {
            "POSTPROCESSING_HOOKS": [self.HOOK, self.ENUM_HOOK, self.TAGS_HOOK],
        }
        with override_settings(SPECTACULAR_SETTINGS=real):
            patches = _unpoison_spectacular_settings()
            names = [h.__module__ + "." + h.__name__ for h in live_singleton.POSTPROCESSING_HOOKS]
            second = _unpoison_spectacular_settings()

        assert [h.rsplit(".", 1)[-1] for h in patches["POSTPROCESSING_HOOKS"]] == [
            "host_postprocessing_hook",
            "postprocess_schema_enums",
            "postprocess_schema_tags",
            "postprocess_fix_polymorphic_discriminators",
            "stapel_postprocessing_hook",
        ]
        assert len(names) == len(set(names)) == 5
        assert names[-1].endswith("stapel_postprocessing_hook")
        assert second == {}
