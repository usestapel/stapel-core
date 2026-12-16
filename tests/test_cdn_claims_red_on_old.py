"""Red on 0.104.0, green now: the typed CDN fields claim, refuse, and E003 fires.

Uses only API that existed in stapel-core 0.104.0 (no import from
``claims``), so this module runs unchanged against the previous release and
fails there 6/6: ``CdnImageField`` registered nothing, ``QuerySet.update``
wrote silently, and no check looked at a plain media column.
"""
import pytest
from django.core import checks
from django.apps import apps
from django.db import connection, models

from stapel_core.comm.registry import function_registry
from stapel_core.django.cdn.fields import CdnImageField, CdnImageListField

P, Q = "avatar/" + "a" * 64, "avatar/" + "b" * 64


class RedOnOldTyped(models.Model):
    photo = CdnImageField(image_type="avatar", blank=True, default="")
    gallery = CdnImageListField(image_type="avatar")

    class Meta:
        app_label = "users"


@pytest.fixture
def cdn(transactional_db, monkeypatch):
    with connection.schema_editor() as e:
        e.create_model(RedOnOldTyped)
    calls = []
    monkeypatch.setitem(function_registry._providers, "cdn.refs_sync",
                        lambda p: calls.append(p) or {"added": 1, "removed": 0, "errors": []})
    yield calls
    with connection.schema_editor() as e:
        e.delete_model(RedOnOldTyped)


def test_create_claims(cdn):
    obj = RedOnOldTyped.objects.create(photo=P, gallery=[Q])
    assert [(c["entity_id"], c["new_hashes"]) for c in cdn] == [(str(obj.pk), [P, Q])]


def test_update_diff_publishes(cdn):
    obj = RedOnOldTyped.objects.create(photo=P)
    obj.photo = Q
    obj.save()
    assert cdn[-1]["old_hashes"] == [P] and cdn[-1]["new_hashes"] == [Q]


def test_delete_releases(cdn):
    obj = RedOnOldTyped.objects.create(photo=P)
    obj.delete()
    assert cdn and cdn[-1]["new_hashes"] == [] and cdn[-1]["old_hashes"] == [P]


def test_bulk_create_claims(cdn):
    RedOnOldTyped.objects.bulk_create([RedOnOldTyped(photo=P)])
    assert [c["new_hashes"] for c in cdn] == [[P]]


def test_queryset_update_is_refused(cdn):
    RedOnOldTyped.objects.create(photo=P)
    with pytest.raises(Exception) as info:
        RedOnOldTyped.objects.update(photo=Q)
    assert type(info.value).__name__ == "UntrackedCdnRefWrite"


def test_check_is_red_on_a_plain_media_field(settings):
    class RedOnOldPlain(models.Model):
        images = models.JSONField(default=list)

        class Meta:
            app_label = "users"
    # A service registers it in CommonDjangoConfig.ready(); this suite does not install that app.
    import stapel_core.django.cdn.checks  # noqa: F401
    try:
        found = [m for m in checks.run_checks(tags=["stapel_cdn"]) if m.id == "stapel_core.cdn.E003"]
        assert found
        settings.SILENCED_SYSTEM_CHECKS = ["stapel_core.cdn.E003"]
        assert not [m for m in checks.run_checks(tags=["stapel_cdn"]) if m.id == "stapel_core.cdn.E003"][0].is_silenced()
    finally:
        apps.all_models["users"].pop("redonoldplain", None)
        apps.clear_cache()
