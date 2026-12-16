"""Boot checks of the claim mechanism: stapel_core.cdn.E003 / E004 / E005.

Each fires on an injected defect and is silent on the healthy registry. The
defect models live in an isolated app registry so they never reach the
process-wide `manage.py check` other tests run.
"""
from __future__ import annotations

import pytest
from django.apps import apps
from django.core import checks
from django.db import models
from django.test.utils import isolate_apps

from stapel_core.django.cdn.checks import (
    E003_UNSANCTIONED_MEDIA_FIELD,
    E004_CLAIM_IDENTITY_COLLISION,
    E005_BROKEN_CLAIM,
    E006_SAVE_BASE_PATCHED,
    check_save_base_intact,
    check_claim_declarations,
    check_claim_identity_unique,
    check_media_fields_use_ref_type,
)
from stapel_core.django.cdn.claims import MEDIA_FIELD_NAMES, CdnClaim
from stapel_core.django.cdn.fields import CdnRefField, CdnRefListField
from stapel_core.django.check_guard import (
    SecurityCriticalError,
    SecurityCriticalWarning,
    is_security_critical,
)


def ids(findings):
    return [f.id for f in findings]


# ---------------------------------------------------------------------------
# E003 — a media-named column outside the type
# ---------------------------------------------------------------------------


@isolate_apps("stapel_core.django.users")
def test_e003_fires_on_a_plain_media_field_and_clears_after_the_swap():
    class PlainHolder(models.Model):
        images = models.JSONField(default=list)
        cover = models.CharField(max_length=150, blank=True)

        class Meta:
            app_label = "users"

    class FixedHolder(models.Model):
        images = CdnRefListField(blank=True)
        cover = CdnRefField(blank=True)

        class Meta:
            app_label = "users"

    findings = check_media_fields_use_ref_type(models=[PlainHolder])
    assert ids(findings) == [E003_UNSANCTIONED_MEDIA_FIELD] * 2
    assert {f.obj.name for f in findings} == {"images", "cover"}
    # Staged release: WARNING by default, still non-silenceable.
    assert all(isinstance(f, SecurityCriticalWarning) for f in findings)
    assert all(f.level == checks.WARNING for f in findings)
    assert check_media_fields_use_ref_type(models=[FixedHolder]) == []


@isolate_apps("stapel_core.django.users")
def test_e003_level_error_makes_it_an_error(settings):
    class PlainLevel(models.Model):
        images = models.JSONField(default=list)

        class Meta:
            app_label = "users"

    settings.STAPEL_CDN_CLAIMS = {"E003_LEVEL": "error"}
    findings = check_media_fields_use_ref_type(models=[PlainLevel])
    assert [type(f) for f in findings] == [SecurityCriticalError]
    assert findings[0].level == checks.ERROR
    settings.STAPEL_CDN_CLAIMS = {"E003_LEVEL": "warn"}
    assert [type(f) for f in check_media_fields_use_ref_type(models=[PlainLevel])] == [SecurityCriticalWarning]


@isolate_apps("stapel_core.django.users")
def test_e003_out_of_scope_types_and_names():
    class Other(models.Model):
        image = models.URLField(blank=True)  # URLs are out of scope by type
        photo = models.ImageField(blank=True)  # so is a FileField/ImageField
        avatar_count = models.IntegerField(default=0)  # not a text column
        title = models.CharField(max_length=10)  # not a media name

        class Meta:
            app_label = "users"

    assert check_media_fields_use_ref_type(models=[Other]) == []


@isolate_apps("stapel_core.django.users")
def test_e003_exemption_needs_a_reason():
    class Exempt(models.Model):
        image = models.CharField(max_length=200)
        icon = models.CharField(max_length=50)

        CDN_EXEMPT_FIELDS = {"image": "external catalogue URL snapshot", "icon": "  "}

        class Meta:
            app_label = "users"

    findings = check_media_fields_use_ref_type(models=[Exempt])
    assert [f.obj.name for f in findings] == ["icon"]
    assert "has no reason" in findings[0].msg


@isolate_apps("stapel_core.django.users")
def test_e003_project_level_exemption_for_a_model_it_cannot_edit(settings):
    class ThirdParty(models.Model):
        logo = models.CharField(max_length=50)

        class Meta:
            app_label = "users"

    assert ids(check_media_fields_use_ref_type(models=[ThirdParty])) == [E003_UNSANCTIONED_MEDIA_FIELD]
    settings.STAPEL_CDN_CLAIMS = {"EXEMPT_FIELDS": {"users.ThirdParty.logo": "an icon-font class name"}}
    assert check_media_fields_use_ref_type(models=[ThirdParty]) == []


def test_media_vocabulary_names_every_inventory_column():
    """The holders of the design inventory (§2) are all in the vocabulary."""
    assert {"images", "cover", "attachments", "avatar", "image", "og_image",
            "cover_media_id", "icon", "catalog_icon", "carousel_icon"} <= MEDIA_FIELD_NAMES


# ---------------------------------------------------------------------------
# E004 — identity collision
# ---------------------------------------------------------------------------


@isolate_apps("stapel_core.django.users")
def test_e004_two_models_one_key():
    class First(models.Model):
        cover = CdnRefField(blank=True)
        cdn_claim = CdnClaim(service="shop", entity_type="item")

        class Meta:
            app_label = "users"

    class Second(models.Model):
        cover = CdnRefField(blank=True)
        cdn_claim = CdnClaim(service="shop", entity_type="item")

        class Meta:
            app_label = "users"

    class Third(models.Model):
        cover = CdnRefField(blank=True)
        cdn_claim = CdnClaim(service="shop", entity_type="other")

        class Meta:
            app_label = "users"

    findings = check_claim_identity_unique(models=[First, Second, Third])
    assert ids(findings) == [E004_CLAIM_IDENTITY_COLLISION]
    assert "users.First, users.Second" in findings[0].msg
    assert check_claim_identity_unique(models=[First, Third]) == []


# ---------------------------------------------------------------------------
# E005 — a broken declaration
# ---------------------------------------------------------------------------


@isolate_apps("stapel_core.django.users")
def test_e005_names_each_broken_part():
    class Broken(models.Model):
        cover = CdnRefField(blank=True)
        cdn_claim = CdnClaim(
            watch=("statsu",), entity_id="owner", live="status != deleted", extra_refs=42,
        )

        class Meta:
            app_label = "users"

    class Healthy(models.Model):
        cover = CdnRefField(blank=True)
        status = models.CharField(max_length=10)
        owner_id = models.IntegerField()
        cdn_claim = CdnClaim(watch=("status",), entity_id="owner_id",
                             live=lambda o: o.status != "deleted")

        class Meta:
            app_label = "users"

    findings = check_claim_declarations(models=[Broken])
    assert set(ids(findings)) == {E005_BROKEN_CLAIM}
    text = " ".join(f.msg for f in findings)
    for part in ("'statsu'", "'owner'", "live must be a callable", "extra_refs must be a callable"):
        assert part in text
    assert check_claim_declarations(models=[Healthy]) == []


@isolate_apps("stapel_core.django.users")
def test_e005_refs_from_must_be_callable():
    class BadField(models.Model):
        images = CdnRefListField(blank=True)

        class Meta:
            app_label = "users"

    BadField._meta.get_field("images").refs_from = "nope"
    assert ids(check_claim_declarations(models=[BadField])) == [E005_BROKEN_CLAIM]


# ---------------------------------------------------------------------------
# The healthy registry, and the checks cannot be blanket-silenced
# ---------------------------------------------------------------------------


def test_healthy_installed_registry_is_silent():
    """Core's own models and the suite's claim models raise none of E003-E005."""
    found = (check_media_fields_use_ref_type() + check_claim_identity_unique()
             + check_claim_declarations())
    assert found == [], [f.msg for f in found]


def test_the_ids_are_security_critical():
    for check_id in (E003_UNSANCTIONED_MEDIA_FIELD, E004_CLAIM_IDENTITY_COLLISION, E005_BROKEN_CLAIM):
        assert is_security_critical(check_id)


@pytest.fixture
def plain_media_model():
    """A plain media column on an INSTALLED model, removed afterwards."""

    class ClaimPlainGallery(models.Model):
        images = models.JSONField(default=list)

        class Meta:
            app_label = "users"

    yield ClaimPlainGallery
    apps.all_models["users"].pop("claimplaingallery", None)
    apps.clear_cache()


def test_manage_py_check_reports_a_plain_field_and_silencing_does_not_mute_it(plain_media_model, settings):
    found = [m for m in checks.run_checks(tags=["stapel_cdn"]) if m.id == E003_UNSANCTIONED_MEDIA_FIELD]
    assert [m.obj.model for m in found] == [plain_media_model]
    settings.SILENCED_SYSTEM_CHECKS = [E003_UNSANCTIONED_MEDIA_FIELD]
    for level, severity in (("warn", checks.WARNING), ("error", checks.ERROR)):
        settings.STAPEL_CDN_CLAIMS = {"E003_LEVEL": level}
        found = [m for m in checks.run_checks(tags=["stapel_cdn"]) if m.id == E003_UNSANCTIONED_MEDIA_FIELD]
        assert found and found[0].level == severity and not found[0].is_silenced()


@isolate_apps("stapel_core.django.users")
def test_e005_reports_a_watch_field_that_lives_on_an_mti_parent():
    class MtiBase(models.Model):
        status = models.CharField(max_length=10, default="live")

        class Meta:
            app_label = "users"

    class MtiHolder(MtiBase):
        cover = CdnRefField(blank=True, default="")
        mine = models.CharField(max_length=10, default="")

        cdn_claim = CdnClaim(watch=("status",))

        class Meta:
            app_label = "users"

    class MtiOk(MtiBase):
        cover = CdnRefField(blank=True, default="")
        mine = models.CharField(max_length=10, default="")

        cdn_claim = CdnClaim(watch=("mine",), entity_id="id")

        class Meta:
            app_label = "users"

    found = check_claim_declarations(models=[MtiHolder])
    assert ids(found) == [E005_BROKEN_CLAIM]
    assert "multi-table-inheritance" in found[0].msg
    assert check_claim_declarations(models=[MtiOk]) == []


def test_e006_fires_when_save_base_is_wrapped(monkeypatch):
    from django.db.models.base import Model

    assert check_save_base_intact() == []
    original = Model.save_base

    def wrapper(self, *a, **kw):
        return original(self, *a, **kw)

    monkeypatch.setattr(Model, "save_base", wrapper)
    assert ids(check_save_base_intact()) == [E006_SAVE_BASE_PATCHED]
    assert is_security_critical(E006_SAVE_BASE_PATCHED)
