"""Installed libraries contribute check tags to the worker boot roster.

``register_boot_gate_tag(tag, owner=...)`` adds a library's settings-only
checks to what ``BootGateMiddleware`` runs. A contribution only adds; tags
core keeps off on purpose cannot be contributed; a contributed check that
queries the database is reported as ``stapel_core.boot.E001``.
"""
import pytest
from django.contrib.auth import get_user_model
from django.core import checks
from django.core.exceptions import ImproperlyConfigured

from stapel_core.django import boot
from stapel_core.django.boot import (
    BOOT_GATE_TAGS,
    E001_BOOT_CHECK_TOUCHED_DATABASE,
    BootGateMiddleware,
    boot_gate_tags,
    contributed_boot_gate_tags,
    register_boot_gate_tag,
    run_boot_gates,
)

TAG = "acme_auth_boot"
LIB_E = "acme_auth.E001"


@pytest.fixture
def registry():
    """Register checks for one test and take them (and contributions) away after."""
    added = []

    def add(func, *tags):
        checks.register(func, *tags)
        added.append(func)
        return func

    saved = {k: set(v) for k, v in boot._contributed.items()}
    yield add
    for func in added:
        checks.registry.registry.registered_checks.discard(func)
    boot._contributed.clear()
    boot._contributed.update(saved)


def _lib_error(app_configs=None, **kwargs):
    return [checks.Error("acme auth is misconfigured", id=LIB_E)]


def _ids(findings):
    return [f.id for f in findings]


class TestContribution:
    def test_unregistered_tag_does_not_run(self, registry):
        registry(_lib_error, TAG)
        assert LIB_E not in _ids(run_boot_gates())

    def test_registered_tag_runs_and_refuses_the_worker(self, registry, settings):
        registry(_lib_error, TAG)
        register_boot_gate_tag(TAG, owner="acme-auth")
        settings.STAPEL_BOOT_GATES = "enforce"

        assert LIB_E in _ids(run_boot_gates())
        assert boot_gate_tags() == BOOT_GATE_TAGS + (TAG,)
        assert contributed_boot_gate_tags() == {TAG: ("acme-auth",)}
        with pytest.raises(ImproperlyConfigured, match=LIB_E):
            BootGateMiddleware(lambda r: None)

    def test_core_tags_stay_on_the_roster(self, registry, settings):
        from stapel_core.django import blacklist_checks  # noqa: F401  registers delegation checks

        registry(_lib_error, TAG)
        register_boot_gate_tag(TAG, owner="acme-auth")
        settings.STAPEL_DELEGATION = {"ACCEPT": True}

        found = _ids(run_boot_gates())
        assert "stapel_core.delegation.E001" in found and LIB_E in found
        assert boot_gate_tags()[: len(BOOT_GATE_TAGS)] == BOOT_GATE_TAGS

    def test_idempotent_and_multi_owner(self, registry):
        register_boot_gate_tag(TAG, owner="acme-auth")
        register_boot_gate_tag(TAG, owner="acme-auth")
        register_boot_gate_tag(TAG, owner="nord-sso")
        assert contributed_boot_gate_tags() == {TAG: ("acme-auth", "nord-sso")}

    def test_core_tag_is_a_noop(self, registry):
        register_boot_gate_tag("stapel_cors", owner="acme-auth")
        assert contributed_boot_gate_tags() == {}
        assert boot_gate_tags() == BOOT_GATE_TAGS

    @pytest.mark.parametrize("tag", sorted(boot.CORE_EXCLUDED_TAGS) + ["database", "urls", "models"])
    def test_excluded_and_django_tags_refused(self, registry, tag):
        with pytest.raises(ValueError):
            register_boot_gate_tag(tag, owner="acme-auth")
        assert tag not in boot_gate_tags()

    @pytest.mark.parametrize("tag, owner", [("", "x"), (" a", "x"), (None, "x"), (TAG, ""), (TAG, None)])
    def test_bad_arguments(self, registry, tag, owner):
        with pytest.raises(ValueError):
            register_boot_gate_tag(tag, owner=owner)

    def test_a_check_on_a_core_and_a_contributed_tag_runs_once(self, registry):
        calls = []

        def both(app_configs=None, **kwargs):
            calls.append(1)
            return []

        registry(both, "stapel_cors", TAG)
        register_boot_gate_tag(TAG, owner="acme-auth")
        run_boot_gates()
        assert len(calls) == 1

    def test_silenced_contributed_finding_not_reported(self, registry, settings):
        registry(_lib_error, TAG)
        register_boot_gate_tag(TAG, owner="acme-auth")
        settings.SILENCED_SYSTEM_CHECKS = [LIB_E]
        assert LIB_E not in _ids(run_boot_gates())

    def test_core_run_is_unchanged_without_contributions(self, monkeypatch):
        seen = []

        def spy(*args, **kwargs):
            seen.append(kwargs.get("tags"))
            return []

        boot._contributed.clear()
        monkeypatch.setattr("django.core.checks.run_checks", spy)
        run_boot_gates()
        assert seen == [list(BOOT_GATE_TAGS)]


@pytest.mark.django_db
class TestDatabaseFree:
    def test_a_query_is_refused_and_reported(self, registry):
        def reads_users(app_configs=None, **kwargs):
            get_user_model().objects.exists()
            return []

        registry(reads_users, TAG)
        register_boot_gate_tag(TAG, owner="acme-auth")
        findings = [f for f in run_boot_gates() if f.id == E001_BOOT_CHECK_TOUCHED_DATABASE]
        assert len(findings) == 1
        assert "reads_users" in findings[0].msg and "acme-auth" in findings[0].msg

    def test_a_swallowed_query_is_still_reported(self, registry):
        def hides_it(app_configs=None, **kwargs):
            try:
                get_user_model().objects.exists()
            except Exception:
                pass
            return [checks.Warning("looked fine", id="acme_auth.W001")]

        registry(hides_it, TAG)
        register_boot_gate_tag(TAG, owner="acme-auth")
        found = _ids(run_boot_gates())
        assert E001_BOOT_CHECK_TOUCHED_DATABASE in found

    def test_settings_only_check_passes(self, registry):
        def settings_only(app_configs=None, **kwargs):
            from django.conf import settings

            getattr(settings, "ACME_AUTH", None)
            return []

        registry(settings_only, TAG)
        register_boot_gate_tag(TAG, owner="acme-auth")
        assert E001_BOOT_CHECK_TOUCHED_DATABASE not in _ids(run_boot_gates())
