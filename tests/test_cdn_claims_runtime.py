"""CDN claims by construction — one test per write path (cdn-refs-by-construction §3.3).

Every test asserts what was PUBLISHED, through the real path: the field and
the signal receivers call ``sync_cdn_refs``, the in-process bus has no
consumer, so the claim reaches the ``cdn.refs_sync`` Function — here a fake
CDN that keeps the ref -> claim-keys table the real one keeps
(``stapel_cdn.services.apply_ref_sync``).
"""
from __future__ import annotations

import json
import logging
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, models, transaction
from django.db.models import F
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from stapel_core.comm.registry import function_registry
from stapel_core.django.cdn import claims
from stapel_core.django.cdn.claims import (
    CdnClaim,
    UntrackedCdnRefWrite,
    claim_for,
    claim_key,
    claim_refs,
    force_untracked_write_mode,
)
from stapel_core.django.management.commands import cdn_claims_audit, cdn_claims_sync
from stapel_core.django.cdn.fields import (
    CdnImageField,
    CdnImageListField,
    CdnRefField,
    CdnRefListField,
)


def ref(kind: str, digit: str) -> str:
    return f"{kind}/{digit * 64}"


A, B, C, D = ref("post", "a"), ref("post", "b"), ref("post", "c"), ref("post", "d")


# ---------------------------------------------------------------------------
# The throwaway holders
# ---------------------------------------------------------------------------


class ClaimSingle(models.Model):
    cover = CdnRefField(blank=True, default="")
    title = models.CharField(max_length=50, blank=True, default="")

    class Meta:
        app_label = "users"


class ClaimSingleProxy(ClaimSingle):
    class Meta:
        app_label = "users"
        proxy = True


class ClaimList(models.Model):
    images = CdnRefListField(blank=True)
    cover = CdnRefField(blank=True, default="")

    class Meta:
        app_label = "users"


class ClaimDictItems(models.Model):
    attachments = CdnRefListField(item_key="key", blank=True)

    class Meta:
        app_label = "users"


def _soft_live(obj) -> bool:
    return obj.status != "deleted"


class ClaimSoft(models.Model):
    images = CdnRefListField(blank=True)
    status = models.CharField(max_length=20, default="live")
    note = models.CharField(max_length=100, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    cdn_claim = CdnClaim(service="claimtest", entity_type="soft", live=_soft_live, watch=("status",))

    class Meta:
        app_label = "users"


class ClaimParent(models.Model):
    name = models.CharField(max_length=20, default="")

    class Meta:
        app_label = "users"


class ClaimChild(models.Model):
    parent = models.ForeignKey(ClaimParent, on_delete=models.CASCADE)
    photo = CdnRefField(blank=True, default="")

    class Meta:
        app_label = "users"


class ClaimOwned(models.Model):
    owner_id = models.IntegerField()
    avatar = CdnRefField(blank=True, default="")

    cdn_claim = CdnClaim(service="claimtest", entity_type="profile", entity_id="owner_id")

    class Meta:
        app_label = "users"


class ClaimTyped(models.Model):
    """The pre-existing typed fields: now claiming too."""

    photo = CdnImageField(image_type="avatar", blank=True, default="")
    gallery = CdnImageListField(image_type="avatar")

    class Meta:
        app_label = "users"


class ClaimBody(models.Model):
    """No ref field of its own: refs live in a JSON body (extra_refs)."""

    blocks = models.JSONField(default=list, blank=True)

    cdn_claim = CdnClaim(
        service="claimtest", entity_type="body",
        extra_refs=lambda obj: [b.get("media") for b in obj.blocks if isinstance(b, dict)],
        watch=("blocks",),
    )

    class Meta:
        app_label = "users"


class ClaimMtiChild(ClaimList):
    """Multi-table child of a holder: a second identity for the same refs."""

    extra = models.CharField(max_length=10, blank=True, default="")

    class Meta:
        app_label = "users"


class ClaimCounter(models.Model):
    cover = CdnRefField(blank=True, default="")
    counter = models.IntegerField(default=0)

    cdn_claim = CdnClaim(service="claimtest", entity_type="counter", watch=("counter",))

    class Meta:
        app_label = "users"


class ClaimFkInputs(models.Model):
    """FKs a claim reads, whose on_delete writes the column through the collector."""

    cover = CdnRefField(blank=True, default="")
    owner = models.ForeignKey(ClaimParent, on_delete=models.SET_DEFAULT, default=0,
                              db_constraint=False, related_name="+")
    group = models.ForeignKey(ClaimParent, on_delete=models.SET(lambda: 0),
                              db_constraint=False, related_name="+")

    cdn_claim = CdnClaim(service="claimtest", entity_type="fkinputs", entity_id="owner",
                         watch=("group",))

    class Meta:
        app_label = "users"


MODELS = [ClaimSingle, ClaimList, ClaimDictItems, ClaimSoft, ClaimParent,
          ClaimChild, ClaimOwned, ClaimTyped, ClaimBody, ClaimMtiChild,
          ClaimCounter, ClaimFkInputs]


@pytest.fixture
def tables(transactional_db):
    with connection.schema_editor() as editor:
        for model in MODELS:
            editor.create_model(model)
    yield
    with connection.schema_editor() as editor:
        for model in reversed(MODELS):
            editor.delete_model(model)


class FakeCdn:
    """The ref -> claim-keys table of ``apply_ref_sync``, in memory."""

    def __init__(self):
        self.calls: list[dict] = []
        self.holders: dict[str, set] = {}
        self.missing: set[str] = set()

    def __call__(self, payload: dict) -> dict:
        self.calls.append(payload)
        key = f"{payload['service']}/{payload['entity_type']}/{payload['entity_id']}"
        old = set(payload.get("old_hashes") or [])
        new = set(payload.get("new_hashes") or [])
        added = removed = 0
        errors = []
        for r in sorted(old - new):
            if r in self.missing:
                errors.append(r)
                continue
            if key in self.holders.get(r, set()):
                self.holders[r].discard(key)
                removed += 1
        for r in sorted(new - old):
            if r in self.missing:
                errors.append(r)
                continue
            if key not in self.holders.setdefault(r, set()):
                self.holders[r].add(key)
                added += 1
        return {"added": added, "removed": removed, "errors": errors}

    def published(self):
        return [
            (f"{p['service']}/{p['entity_type']}/{p['entity_id']}",
             sorted(p.get("old_hashes") or []), sorted(p.get("new_hashes") or []))
            for p in self.calls
        ]

    def held(self, r: str) -> set:
        return set(self.holders.get(r, set()))

    def reset_calls(self):
        self.calls = []


@pytest.fixture
def cdn(monkeypatch, tables):
    fake = FakeCdn()
    monkeypatch.setitem(function_registry._providers, "cdn.refs_sync", fake)
    monkeypatch.setitem(function_registry._schemas, "cdn.refs_sync", None)
    return fake


def key(model, pk) -> str:
    return f"users/{model._meta.model_name}/{pk}"


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_registry_holds_concrete_holders_with_derived_identity():
    claim = claim_for(ClaimList)
    assert claim is not None
    assert (claim.service, claim.entity_type) == ("users", "claimlist")
    assert [f.name for f in claim.ref_fields] == ["images", "cover"]
    assert claim_for(ClaimSingleProxy) is claim_for(ClaimSingle)
    assert claim_for(ClaimParent) is None


def test_historical_model_is_not_registered():
    from django.db.migrations.state import ModelState, ProjectState

    state = ProjectState()
    state.add_model(ModelState.from_model(ClaimList))
    historical = state.apps.get_model("users", "ClaimList")
    assert historical is not ClaimList
    assert claim_for(historical) is None
    assert historical not in {c.model for c in claims.registered_claims()}


# ---------------------------------------------------------------------------
# save() and everything ending in it
# ---------------------------------------------------------------------------


def test_create_publishes_the_claim(cdn):
    obj = ClaimList.objects.create(images=[A, B])
    assert cdn.published() == [(key(ClaimList, obj.pk), [], [A, B])]


def test_update_publishes_the_diff(cdn):
    obj = ClaimList.objects.create(images=[A, B])
    cdn.reset_calls()
    obj.images = [B, C]
    obj.save()
    # old = stored - new, new = the full current set: every save re-asserts.
    assert cdn.published() == [(key(ClaimList, obj.pk), [A], [B, C])]
    assert cdn.held(A) == set() and cdn.held(C) == {key(ClaimList, obj.pk)}


def test_no_op_save_re_asserts_the_claim(cdn):
    obj = ClaimList.objects.create(images=[A])
    cdn.reset_calls()
    obj.save()
    assert cdn.published() == [(key(ClaimList, obj.pk), [], [A])]


def test_save_of_an_empty_holder_publishes_nothing(cdn):
    obj = ClaimList.objects.create(images=[])
    obj.save()
    assert cdn.published() == []


def test_update_fields_without_ref_fields_publishes_nothing_and_reads_nothing(cdn):
    obj = ClaimSingle.objects.create(cover=A)
    cdn.reset_calls()
    obj.title = "renamed"
    with CaptureQueriesContext(connection) as ctx:
        obj.save(update_fields=["title"])
    assert len(ctx.captured_queries) == 1, [q["sql"] for q in ctx.captured_queries]
    assert ctx.captured_queries[0]["sql"].lstrip().upper().startswith("UPDATE")
    assert cdn.published() == []


def test_soft_delete_through_watch_releases(cdn):
    obj = ClaimSoft.objects.create(images=[A])
    cdn.reset_calls()
    obj.status = "deleted"
    obj.save(update_fields=["status"])
    assert cdn.published() == [("claimtest/soft/%s" % obj.pk, [A], [])]
    assert cdn.held(A) == set()


def test_restore_reclaims(cdn):
    obj = ClaimSoft.objects.create(images=[A], status="deleted")
    assert cdn.published() == []
    obj.status = "live"
    obj.save(update_fields=["status"])
    assert cdn.published() == [("claimtest/soft/%s" % obj.pk, [], [A])]


def test_update_fields_naming_an_unwatched_field_on_soft_model_reads_nothing(cdn):
    obj = ClaimSoft.objects.create(images=[A])
    cdn.reset_calls()
    obj.note = "x"
    with CaptureQueriesContext(connection) as ctx:
        obj.save(update_fields=["note"])
    assert len(ctx.captured_queries) == 1
    assert cdn.published() == []


def test_instance_delete_releases(cdn):
    obj = ClaimList.objects.create(images=[A], cover=B)
    pk = obj.pk
    cdn.reset_calls()
    obj.delete()
    assert cdn.published() == [(key(ClaimList, pk), [A, B], [])]


def test_queryset_delete_releases(cdn):
    one = ClaimList.objects.create(images=[A])
    two = ClaimList.objects.create(images=[B])
    cdn.reset_calls()
    ClaimList.objects.all().delete()
    assert sorted(cdn.published()) == sorted([
        (key(ClaimList, one.pk), [A], []),
        (key(ClaimList, two.pk), [B], []),
    ])


def test_fk_cascade_releases(cdn):
    parent = ClaimParent.objects.create(name="p")
    child = ClaimChild.objects.create(parent=parent, photo=A)
    cdn.reset_calls()
    parent.delete()
    assert cdn.published() == [(key(ClaimChild, child.pk), [A], [])]
    assert cdn.held(A) == set()


def test_bulk_create_claims(cdn):
    objs = ClaimList.objects.bulk_create([ClaimList(images=[A], cover=B), ClaimList(images=[C])])
    assert sorted(cdn.published()) == sorted([
        (key(ClaimList, objs[0].pk), [], [A, B]),
        (key(ClaimList, objs[1].pk), [], [C]),
    ])


def test_bulk_create_inside_a_transaction_claims_on_commit(cdn):
    with transaction.atomic():
        objs = ClaimList.objects.bulk_create([ClaimList(images=[A])])
        assert cdn.published() == []
    assert cdn.published() == [(key(ClaimList, objs[0].pk), [], [A])]


def test_bulk_create_rolled_back_claims_nothing(cdn):
    with pytest.raises(RuntimeError):
        with transaction.atomic():
            ClaimList.objects.bulk_create([ClaimList(images=[A])])
            raise RuntimeError("roll back")
    assert cdn.published() == []


def test_proxy_save_claims_under_the_concrete_identity(cdn):
    obj = ClaimSingleProxy.objects.create(cover=A)
    assert cdn.published() == [(key(ClaimSingle, obj.pk), [], [A])]


def test_fixture_load_raw_save_is_tracked_and_claims(cdn):
    obj = ClaimSingle(pk=4242, cover=A)
    obj.save_base(raw=True)
    assert cdn.published() == [(key(ClaimSingle, 4242), [], [A])]


def _failing_receiver(sender, instance, **kwargs):
    raise RuntimeError("save fails after the claim receiver ran")


def test_failed_raw_save_does_not_unguard_the_model(cdn):
    from django.db.models.signals import pre_save

    pre_save.connect(_failing_receiver, sender=ClaimSingle, dispatch_uid="claims-test-fail")
    try:
        with pytest.raises(RuntimeError):
            ClaimSingle(pk=5, cover=A).save_base(raw=True)
    finally:
        pre_save.disconnect(sender=ClaimSingle, dispatch_uid="claims-test-fail")
    ClaimSingle.objects.create(cover=A)
    with pytest.raises(UntrackedCdnRefWrite):
        ClaimSingle.objects.update(cover=B)


def test_failed_save_does_not_stop_a_later_bulk_create_claiming(cdn):
    from django.db.models.signals import pre_save

    obj = ClaimSingle(cover=A)
    pre_save.connect(_failing_receiver, sender=ClaimSingle, dispatch_uid="claims-test-fail")
    try:
        with pytest.raises(RuntimeError):
            obj.save()
    finally:
        pre_save.disconnect(sender=ClaimSingle, dispatch_uid="claims-test-fail")
    ClaimSingle.objects.bulk_create([obj])
    assert cdn.published() == [(key(ClaimSingle, obj.pk), [], [A])]


# ---------------------------------------------------------------------------
# Untracked writes and the sanctioned helpers
# ---------------------------------------------------------------------------


def test_queryset_update_of_a_ref_field_raises(cdn):
    ClaimSingle.objects.create(cover=A)
    with pytest.raises(UntrackedCdnRefWrite, match="claims.update"):
        ClaimSingle.objects.update(cover=B)
    assert ClaimSingle.objects.get().cover == A


def test_queryset_update_of_other_fields_is_allowed(cdn):
    ClaimSingle.objects.create(cover=A)
    assert ClaimSingle.objects.update(title="t") == 1


def test_bulk_update_of_a_ref_field_raises(cdn):
    obj = ClaimSingle.objects.create(cover=A)
    obj.cover = B
    with pytest.raises(UntrackedCdnRefWrite):
        ClaimSingle.objects.bulk_update([obj], ["cover"])


def test_typed_cdn_image_field_is_guarded_too(cdn):
    ClaimTyped.objects.create(photo=ref("avatar", "1"))
    with pytest.raises(UntrackedCdnRefWrite):
        ClaimTyped.objects.update(photo=ref("avatar", "2"))


def test_f_expression_update_is_not_seen_at_runtime(cdn):
    """Named residual (§8): F() reaches no Field hook; lint + reconcile cover it."""
    ClaimList.objects.create(images=[A], cover=B)
    ClaimList.objects.update(cover=F("cover"))
    assert len(cdn.published()) == 1


def test_warn_mode_writes_and_logs(cdn, caplog):
    ClaimSingle.objects.create(cover=A)
    with force_untracked_write_mode("warn"), caplog.at_level(logging.WARNING):
        ClaimSingle.objects.update(cover=B)
    assert ClaimSingle.objects.get().cover == B
    assert "written without Field.pre_save" in caplog.text


def test_settings_warn_mode_is_overridden_by_the_test_gate(cdn, settings):
    settings.STAPEL_CDN_CLAIMS = {"UNTRACKED_WRITE": "warn"}
    ClaimSingle.objects.create(cover=A)
    with pytest.raises(UntrackedCdnRefWrite):
        ClaimSingle.objects.update(cover=B)


def test_settings_warn_mode_applies_without_the_gate(cdn, settings, caplog):
    settings.STAPEL_CDN_CLAIMS = {"UNTRACKED_WRITE": "warn"}
    ClaimSingle.objects.create(cover=A)
    with force_untracked_write_mode(None), caplog.at_level(logging.WARNING):
        ClaimSingle.objects.update(cover=B)
    assert ClaimSingle.objects.get().cover == B


def test_queryset_update_of_a_watch_field_raises(cdn):
    """Restoring through update() would revive refs nobody claims."""
    obj = ClaimSoft.objects.create(images=[A], status="deleted")
    with pytest.raises(UntrackedCdnRefWrite, match="status"):
        ClaimSoft.objects.update(status="live")
    assert ClaimSoft.objects.get(pk=obj.pk).status == "deleted"


def test_queryset_update_of_the_entity_id_field_raises(cdn):
    ClaimOwned.objects.create(owner_id=77, avatar=A)
    with pytest.raises(UntrackedCdnRefWrite, match="owner_id"):
        ClaimOwned.objects.update(owner_id=78)


def test_bulk_update_of_a_watch_field_raises(cdn):
    obj = ClaimSoft.objects.create(images=[A], status="deleted")
    obj.status = "live"
    with pytest.raises(UntrackedCdnRefWrite):
        ClaimSoft.objects.bulk_update([obj], ["status"])


def test_unwatched_fields_of_a_holder_stay_free(cdn):
    ClaimSoft.objects.create(images=[A])
    assert ClaimSoft.objects.update(note="n") == 1


def test_guarded_watch_field_keeps_its_deconstruct_path():
    field = ClaimSoft._meta.get_field("status")
    assert field.deconstruct()[1] == "django.db.models.CharField"
    assert isinstance(field, models.CharField)


def test_claims_update_of_a_watch_field_restores_the_claim(cdn):
    obj = ClaimSoft.objects.create(images=[A], status="deleted")
    assert claims.update(ClaimSoft.objects.filter(pk=obj.pk), status="live") == 1
    assert cdn.published() == [("claimtest/soft/%s" % obj.pk, [], [A])]


def test_claims_update_publishes_the_diffs(cdn):
    one = ClaimSingle.objects.create(cover=A)
    two = ClaimSingle.objects.create(cover=B)
    cdn.reset_calls()
    assert claims.update(ClaimSingle.objects.all(), cover=C) == 2
    assert sorted(cdn.published()) == sorted([
        (key(ClaimSingle, one.pk), [A], [C]),
        (key(ClaimSingle, two.pk), [B], [C]),
    ])
    assert cdn.held(C) == {key(ClaimSingle, one.pk), key(ClaimSingle, two.pk)}


def test_claims_bulk_update_publishes_the_diffs(cdn):
    one = ClaimList.objects.create(images=[A])
    two = ClaimList.objects.create(images=[B])
    cdn.reset_calls()
    one.images = [A, C]
    two.images = []
    assert claims.bulk_update([one, two], ["images"]) == 2
    assert sorted(cdn.published()) == sorted([
        (key(ClaimList, one.pk), [], [A, C]),
        (key(ClaimList, two.pk), [B], []),
    ])


# ---------------------------------------------------------------------------
# Semantics (§3.4)
# ---------------------------------------------------------------------------


def test_rollback_publishes_nothing(cdn):
    with pytest.raises(RuntimeError):
        with transaction.atomic():
            ClaimList.objects.create(images=[A])
            raise RuntimeError("roll back")
    assert cdn.published() == []


def test_publish_waits_for_the_outer_commit(cdn):
    with transaction.atomic():
        obj = ClaimList.objects.create(images=[A])
        assert cdn.published() == []
    assert cdn.published() == [(key(ClaimList, obj.pk), [], [A])]


def test_stale_copy_write_reclaims(cdn):
    obj = ClaimList.objects.create(images=[A])
    writer_a = ClaimList.objects.get(pk=obj.pk)
    writer_b = ClaimList.objects.get(pk=obj.pk)
    writer_b.images = []
    writer_b.save()
    assert cdn.held(A) == set()
    cdn.reset_calls()
    writer_a.save()  # its stale [A] goes back into the row
    assert cdn.published() == [(key(ClaimList, obj.pk), [], [A])]
    assert cdn.held(A) == {key(ClaimList, obj.pk)}


def test_polymorphic_value_claims_only_hash_refs(cdn):
    url = ClaimSingle.objects.create(cover="https://example.com/a.png")
    gravatar = ClaimSingle.objects.create(cover="d41d8cd98f00b204e9800998ecf8427e")
    named = ClaimSingle.objects.create(cover="catalog/my-icon")
    assert cdn.published() == []
    hashed = ClaimSingle.objects.create(cover=A)
    assert cdn.published() == [(key(ClaimSingle, hashed.pk), [], [A])]
    assert claim_refs(url) == claim_refs(gravatar) == claim_refs(named) == frozenset()


def test_union_across_two_fields_is_one_claim(cdn):
    obj = ClaimList.objects.create(images=[A, B], cover=A)
    assert cdn.published() == [(key(ClaimList, obj.pk), [], [A, B])]
    cdn.reset_calls()
    obj.images = [B]  # A is still the cover
    obj.save()
    assert cdn.published() == [(key(ClaimList, obj.pk), [], [A, B])]
    assert cdn.held(A) == {key(ClaimList, obj.pk)}


def test_shared_media_is_held_until_the_last_holder_lets_go(cdn):
    one = ClaimList.objects.create(images=[A])
    two = ClaimList.objects.create(images=[A])
    one.delete()
    assert cdn.held(A) == {key(ClaimList, two.pk)}


def test_dict_items_by_item_key_and_legacy_strings(cdn):
    obj = ClaimDictItems.objects.create(attachments=[
        {"key": A, "name": "a.jpg"}, B, {"url": "https://example.com/x"}, {"key": None},
    ])
    assert cdn.published() == [(key(ClaimDictItems, obj.pk), [], [A, B])]


def test_entity_id_override_names_the_key(cdn):
    obj = ClaimOwned.objects.create(owner_id=77, avatar=A)
    assert claim_key(obj) == ("claimtest", "profile", "77")
    assert cdn.published() == [("claimtest/profile/77", [], [A])]


def test_identity_change_releases_old_key_and_claims_new(cdn):
    obj = ClaimOwned.objects.create(owner_id=77, avatar=A)
    cdn.reset_calls()
    obj.owner_id = 78
    obj.save()
    assert cdn.published() == [
        ("claimtest/profile/77", [A], []),
        ("claimtest/profile/78", [], [A]),
    ]


def test_extra_refs_claim_refs_outside_ref_fields(cdn):
    obj = ClaimBody.objects.create(blocks=[{"media": A}, {"text": "hi"}])
    assert cdn.published() == [("claimtest/body/%s" % obj.pk, [], [A])]
    cdn.reset_calls()
    obj.blocks = [{"media": B}]
    obj.save(update_fields=["blocks"])
    assert cdn.published() == [("claimtest/body/%s" % obj.pk, [A], [B])]


def test_mti_child_claims_under_its_own_identity_and_leaks_rather_than_loses(cdn):
    child = ClaimMtiChild.objects.create(images=[A])
    assert cdn.published() == [(key(ClaimMtiChild, child.pk), [], [A])]
    parent = ClaimList.objects.get(pk=child.pk)
    parent.save()  # a parent-level write claims the same refs under the parent key
    assert cdn.held(A) == {key(ClaimMtiChild, child.pk), key(ClaimList, child.pk)}
    p = ClaimList.objects.get(pk=child.pk)
    p.images = []
    p.save()  # dropped through the parent: the child's claim still holds A
    assert cdn.held(A) == {key(ClaimMtiChild, child.pk)}  # leak, not loss
    ClaimMtiChild.objects.get(pk=child.pk).delete()
    # The child's in-memory set is already empty, so its stale claim stays:
    # the named MTI residual leaks A until a prune exists; nothing is lost.
    assert cdn.held(A) == {key(ClaimMtiChild, child.pk)}


def test_typed_fields_claim(cdn):
    photo, shot = ref("avatar", "1"), ref("avatar", "2")
    obj = ClaimTyped.objects.create(photo=photo, gallery=[shot])
    assert cdn.published() == [(key(ClaimTyped, obj.pk), [], [photo, shot])]


def test_failed_publish_never_fails_the_write_and_is_counted(tables, monkeypatch):
    from stapel_core.comm.exceptions import FunctionCallError

    def broken(payload):
        raise FunctionCallError("cdn down")

    counted = []
    monkeypatch.setitem(function_registry._providers, "cdn.refs_sync", broken)
    monkeypatch.setattr(claims, "_count_failure", lambda s, e: counted.append((s, e)))
    obj = ClaimSingle.objects.create(cover=A)
    assert ClaimSingle.objects.get(pk=obj.pk).cover == A
    assert counted == [("users", "claimsingle")]


# ---------------------------------------------------------------------------
# cdn_claims_sync — the reconcile
# ---------------------------------------------------------------------------


def _sync(*args) -> dict:
    out = StringIO()
    call_command(cdn_claims_sync.Command(), "--json", *args, stdout=out)
    return json.loads(out.getvalue())


def _model_row(report, model):
    return next(r for r in report["models"] if r["model"] == model._meta.label)


def _seed_unclaimed():
    """Rows whose claims were never published (written with the guard off)."""
    with force_untracked_write_mode("warn"):
        ClaimList.objects.create(images=[], cover="")
        ClaimList.objects.create(images=[], cover="")
        ClaimList.objects.update(images=[A, B], cover=C)


def test_sync_dry_run_and_apply_count_equal(cdn):
    _seed_unclaimed()
    ClaimSoft.objects.create(images=[D], status="deleted")
    cdn.reset_calls()
    for model in (ClaimList, ClaimSoft):
        label = model._meta.label
        cdn.reset_calls()
        dry = _sync("--dry-run", "--model", label)
        assert cdn.published() == []
        applied = _sync("--model", label)
        d, a = _model_row(dry, model), _model_row(applied, model)
        assert dry["measured"] is False and d["added"] is None and d["unresolved"] is None
        assert dry["totals"]["added"] is None
        assert dry["totals"]["measured"] is False
        assert (d["scanned"], d["claims"], d["refs"]) == (a["scanned"], a["claims"], a["refs"])
        assert a["claims"] == {ClaimList: 2, ClaimSoft: 0}[model]  # not live: claims nothing


def test_sync_repairs_missing_claims_and_second_run_adds_nothing(cdn):
    _seed_unclaimed()
    first = _sync("--model", "users.ClaimList")
    assert first["measured"] is True
    assert first["totals"]["measured"] is True
    assert first["totals"]["added"] == 6  # 2 rows x {A, B, C}
    second = _sync("--model", "users.ClaimList")
    assert second["totals"]["added"] == 0
    assert all(p[1] == [] for p in cdn.published())  # additive only, never a release


def test_sync_counts_unresolved_refs(cdn):
    cdn.missing.add(C)
    _seed_unclaimed()
    report = _sync("--model", "users.ClaimList")
    assert report["totals"]["unresolved"] == 2
    with pytest.raises(CommandError):
        _sync("--model", "users.ClaimList", "--fail-on-unresolved")


def test_sync_since_scans_only_recent_rows(cdn):
    old = ClaimSoft.objects.create(images=[A])
    ClaimSoft.objects.filter(pk=old.pk).update(updated_at=timezone.now() - timedelta(days=10))
    ClaimSoft.objects.create(images=[B])
    report = _sync("--model", "users.ClaimSoft", "--since", "72h")
    row = _model_row(report, ClaimSoft)
    assert row["scanned"] == 1 and row["window_field"] == "updated_at"
    full = _model_row(_sync("--model", "users.ClaimSoft"), ClaimSoft)
    assert full["scanned"] == 2


def test_sync_without_timestamp_field_scans_in_full(cdn):
    _seed_unclaimed()
    row = _model_row(_sync("--model", "users.ClaimList", "--since", "1h"), ClaimList)
    assert row["scanned"] == 2 and row["window_field"] is None


def test_sync_falls_back_to_the_bus_unmeasured(tables, monkeypatch):
    from stapel_core.bus import subscribe_in_process, unsubscribe_in_process
    from stapel_core.django.cdn.ref_sync import get_ref_sync_topic

    seen = []

    def consumer(event):
        seen.append(event.payload)

    with force_untracked_write_mode("warn"):
        ClaimSingle.objects.create(cover="")
        ClaimSingle.objects.update(cover=A)
    subscribe_in_process(get_ref_sync_topic(), consumer)
    try:
        report = _sync("--model", "users.ClaimSingle")
    finally:
        unsubscribe_in_process(get_ref_sync_topic(), consumer)
    assert report["measured"] is False
    assert report["totals"]["measured"] is False
    assert report["totals"]["added"] is None
    assert report["totals"]["published"] == 1
    assert [p["new_hashes"] for p in seen] == [[A]]


def test_sync_exits_non_zero_when_a_publish_fails(tables, monkeypatch):
    from stapel_core.comm.exceptions import FunctionCallError

    def broken(payload):
        raise FunctionCallError("cdn down")

    with force_untracked_write_mode("warn"):
        ClaimSingle.objects.create(cover="")
        ClaimSingle.objects.update(cover=A)
    monkeypatch.setitem(function_registry._providers, "cdn.refs_sync", broken)
    with pytest.raises(CommandError, match="failed"):
        _sync("--model", "users.ClaimSingle")


class ClaimNoTable(models.Model):
    """Registered, but no table in this database."""

    cover = CdnRefField(blank=True, default="")

    class Meta:
        app_label = "users"


def test_sync_reports_a_model_whose_table_is_missing_and_goes_on(cdn):
    _seed_unclaimed()
    out = StringIO()
    with pytest.raises(CommandError, match="failed"):
        call_command(cdn_claims_sync.Command(), "--app", "users", "--json", stdout=out)
    report = json.loads(out.getvalue())
    missing = _model_row(report, ClaimNoTable)
    assert missing["failed"] == 1 and missing["error"]  # whatever the backend calls it
    assert _model_row(report, ClaimList)["added"] == 6


def test_sync_text_output_prints_counts(cdn):
    _seed_unclaimed()
    out = StringIO()
    call_command(cdn_claims_sync.Command(), "--model", "users.ClaimList", stdout=out)
    assert "users.ClaimList: scanned 2, claims 2, refs 6, added 6, unresolved 0, failed 0" in out.getvalue()


def test_resync_is_the_tail_of_a_data_migration(cdn):
    _seed_unclaimed()
    result = claims.resync(ClaimList)
    assert (result.claims, result.added) == (2, 6)


# ---------------------------------------------------------------------------
# cdn_claims_audit — refs held outside a claim, in the data
# ---------------------------------------------------------------------------


class AuditPlain(models.Model):
    body = models.TextField(blank=True, default="")
    payload = models.JSONField(default=dict, blank=True)
    copy = models.JSONField(default=dict, blank=True)

    CDN_EXEMPT_FIELDS = {"copy": "derived projection; the source entity holds the claim"}

    class Meta:
        app_label = "users"


@pytest.fixture
def audit_table(tables):
    with connection.schema_editor() as editor:
        editor.create_model(AuditPlain)
    yield
    with connection.schema_editor() as editor:
        editor.delete_model(AuditPlain)


def _audit(*args):
    out = StringIO()
    try:
        call_command(cdn_claims_audit.Command(), *args, stdout=out)
        code = 0
    except CommandError:
        code = 1
    return code, out.getvalue()


def test_audit_finds_refs_in_a_plain_text_field_and_a_json_body(cdn, audit_table):
    AuditPlain.objects.create(body=f"see ![x]({A}) here")
    AuditPlain.objects.create(payload={"blocks": [{"media": B}]})
    AuditPlain.objects.create(body="no refs")
    code, out = _audit()
    assert code == 1
    assert "users.AuditPlain.body: 1 of 3 sampled rows hold CDN refs outside a claiming field" in out
    assert "users.AuditPlain.payload: 1 of 3 sampled rows" in out


def test_audit_honours_exemptions_and_claim_fields(cdn, audit_table):
    AuditPlain.objects.create(copy={"image": A})
    ClaimList.objects.create(images=[A])
    ClaimBody.objects.create(blocks=[{"media": A}])  # extra_refs source, in watch
    code, out = _audit()
    assert code == 0, out
    assert "0 field(s) with refs outside a claim" in out


def test_audit_settings_exemption_for_models_the_project_cannot_edit(cdn, audit_table, settings):
    AuditPlain.objects.create(body=A)
    settings.STAPEL_CDN_CLAIMS = {"EXEMPT_FIELDS": {"users.AuditPlain.body": "third-party copy"}}
    code, out = _audit()
    assert code == 0, out


def test_untracked_write_guard_is_only_for_ref_fields(cdn, audit_table):
    """A model that declares no CdnRef* field is not guarded: nothing changes for it."""
    AuditPlain.objects.create(payload={"images": [A]})
    assert AuditPlain.objects.update(payload={"images": [B]}) == 1
    assert claim_for(AuditPlain) is None


def test_audit_prints_its_cap(cdn, audit_table):
    for _ in range(3):
        AuditPlain.objects.create(body=A)
    code, out = _audit("--sample", "2")
    assert code == 1
    assert "users.AuditPlain.body: 2 of 2 sampled rows" in out
    assert "truncated at 2 rows" in out


def test_audit_samples_the_most_recent_rows_by_timestamp(cdn, audit_table):
    """pk order is not recency: sample=1 must read the row written last."""
    recent = ClaimSoft.objects.create(images=[])
    stale = ClaimSoft.objects.create(images=[])
    ClaimSoft.objects.filter(pk=stale.pk).update(note=A, updated_at=timezone.now() - timedelta(days=3))
    ClaimSoft.objects.filter(pk=recent.pk).update(note="clean", updated_at=timezone.now())
    from stapel_core.django.management.commands.cdn_claims_audit import audit_model

    assert audit_model(ClaimSoft, 1)["fields"] == {}
    assert audit_model(ClaimSoft, 2)["fields"] == {"note": 1}


def test_audit_json(cdn, audit_table):
    AuditPlain.objects.create(payload={"x": [A]})
    out = StringIO()
    with pytest.raises(CommandError):
        call_command(cdn_claims_audit.Command(), "--json", stdout=out)
    report = json.loads(out.getvalue())
    assert report["hits"] == [{"model": "users.AuditPlain", "field": "payload", "rows": 1, "sampled": 1}]


# ---------------------------------------------------------------------------
# Beat
# ---------------------------------------------------------------------------


def test_beat_has_a_weekly_full_scan_without_since():
    """--since filters on auto_now, which QuerySet.update() never bumps."""
    from stapel_core.django.cdn.tasks import (
        CLAIMS_FULL_SYNC_BEAT_KEY,
        CLAIMS_SYNC_TASK_NAME,
        get_cdn_claims_beat_schedule,
    )

    entry = get_cdn_claims_beat_schedule()[CLAIMS_FULL_SYNC_BEAT_KEY]
    assert entry["task"] == CLAIMS_SYNC_TASK_NAME
    assert entry["schedule"] == 7 * 86400.0
    assert entry["kwargs"] == {"since": None}


def test_beat_callable_without_since_runs_a_full_scan(monkeypatch):
    from stapel_core.django.cdn import tasks

    called = []
    monkeypatch.setattr("django.core.management.call_command",
                        lambda *a, **k: called.append((a, k)))
    func = getattr(tasks.cdn_claims_sync, "run", tasks.cdn_claims_sync)
    func(since=None)
    assert called == [(("cdn_claims_sync",), {})]


def test_w001_when_beat_runs_without_the_claims_entries(settings):
    from stapel_core.django.cdn.checks import W001_CLAIMS_SYNC_NOT_SCHEDULED, check_claims_sync_is_scheduled
    from stapel_core.django.cdn.tasks import get_cdn_claims_beat_schedule

    settings.CELERY_BEAT_SCHEDULE = {}
    assert check_claims_sync_is_scheduled(None) == []  # no beat in this process
    settings.CELERY_BEAT_SCHEDULE = {"other": {"task": "x", "schedule": 60.0}}
    assert [w.id for w in check_claims_sync_is_scheduled(None)] == [W001_CLAIMS_SYNC_NOT_SCHEDULED]
    settings.CELERY_BEAT_SCHEDULE = {"other": {"task": "x", "schedule": 60.0}, **get_cdn_claims_beat_schedule()}
    assert check_claims_sync_is_scheduled(None) == []


def test_beat_entry_runs_the_reconcile_daily_over_72h():
    from stapel_core.django.cdn.tasks import (
        CLAIMS_SYNC_BEAT_KEY,
        CLAIMS_SYNC_TASK_NAME,
        get_cdn_claims_beat_schedule,
    )

    entry = get_cdn_claims_beat_schedule()[CLAIMS_SYNC_BEAT_KEY]
    assert entry["task"] == CLAIMS_SYNC_TASK_NAME
    assert entry["schedule"] == 86400.0
    assert entry["kwargs"] == {"since": "72h"}


def test_beat_callable_calls_the_command(monkeypatch):
    from stapel_core.django.cdn import tasks

    called = []
    monkeypatch.setattr("django.core.management.call_command",
                        lambda *a, **k: called.append((a, k)))
    func = getattr(tasks.cdn_claims_sync, "run", tasks.cdn_claims_sync)
    func()
    assert called == [(("cdn_claims_sync",), {"since": "72h"})]


# ---------------------------------------------------------------------------
# Final-review items
# ---------------------------------------------------------------------------


def test_f_expression_save_of_a_watched_field_reaches_the_compiler(cdn):
    obj = ClaimCounter.objects.create(cover=A)
    obj.counter = F("counter") + 1
    obj.save()
    assert ClaimCounter.objects.get(pk=obj.pk).counter == 1


def test_f_expression_save_of_a_ref_field_reaches_the_compiler(cdn):
    obj = ClaimSingle.objects.create(cover=A)
    obj.cover = F("cover")
    obj.save()
    assert ClaimSingle.objects.get(pk=obj.pk).cover == A


def test_deleting_the_row_an_fk_input_points_at_is_not_an_untracked_write(cdn):
    p1, p2 = ClaimParent.objects.create(), ClaimParent.objects.create()
    holder = ClaimFkInputs.objects.create(cover=A, owner=p1, group=p2)
    p1.delete()  # SET_DEFAULT on the entity_id FK
    p2.delete()  # SET(...) on the watch FK
    holder.refresh_from_db()
    assert (holder.owner_id, holder.group_id) == (0, 0)


def test_fk_input_written_outside_a_deletion_still_raises(cdn):
    p = ClaimParent.objects.create()
    ClaimFkInputs.objects.create(cover=A, owner=p, group=p)
    with pytest.raises(UntrackedCdnRefWrite):
        ClaimFkInputs.objects.update(group=None)


def test_unbound_clone_of_a_guarded_field_pickles(cdn):
    import pickle

    from django.db.migrations.state import ModelState

    field = ClaimSoft._meta.get_field("status")
    clone = field.clone()
    assert pickle.loads(pickle.dumps(clone)).deconstruct()[1:] == field.deconstruct()[1:]
    state = ModelState.from_model(ClaimSoft)
    again = pickle.loads(pickle.dumps(state))
    assert list(again.fields) == list(state.fields)
    # a bound field still pickles by reference
    assert pickle.loads(pickle.dumps(field)) is field


def test_loaddata_of_a_claim_model_passes_the_guard_in_error_mode(cdn, tmp_path):
    ClaimSingle.objects.create(cover=A, title="t")
    fixture = tmp_path / "claims.json"
    call_command("dumpdata", "users.claimsingle", output=str(fixture))
    ClaimSingle.objects.all().delete()
    cdn.reset_calls()
    with force_untracked_write_mode("error"):
        call_command("loaddata", str(fixture), verbosity=0)
    assert ClaimSingle.objects.get().cover == A
    assert [p[2] for p in cdn.published()] == [[A]]


def test_save_base_code_is_the_one_the_guard_captured():
    from django.db.models.base import Model

    assert Model.save_base.__code__ is claims._SAVE_BASE_CODE


def test_raising_publisher_never_fails_the_write_nor_later_callbacks(cdn, monkeypatch, caplog):
    counted = []
    from stapel_core.observability import metrics

    monkeypatch.setattr(
        metrics, "counter", lambda name, *a, **kw: counted.append((name, kw.get("labels")))
    )

    def boom(payload):
        raise RuntimeError("cdn is down")

    monkeypatch.setitem(function_registry._providers, "cdn.refs_sync", boom)
    monkeypatch.setattr(
        "stapel_core.django.cdn.ref_sync.sync_cdn_refs",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("publisher raised")),
    )
    ran = []
    with caplog.at_level(logging.ERROR, logger=claims.logger.name):
        with transaction.atomic():
            obj = ClaimList.objects.create(images=[A])
            transaction.on_commit(lambda: ran.append("next"))
    assert ClaimList.objects.filter(pk=obj.pk).exists()
    assert ran == ["next"]
    assert counted == [
        ("cdn_claim_publish_failures_total", {"service": "users", "entity_type": "claimlist"})
    ]
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errors and str(obj.pk) in errors[0].getMessage()
