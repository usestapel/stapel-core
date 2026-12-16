"""The CdnRef* field types: extraction, validation, and that they are not schema."""
from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError
from django.db import models
from django.db.migrations.autodetector import MigrationAutodetector
from django.db.migrations.graph import MigrationGraph
from django.db.migrations.operations import CreateModel
from django.db.migrations.questioner import MigrationQuestioner
from django.db.migrations.state import ModelState, ProjectState

from stapel_core.django.cdn.claims import CDN_HASH_REF_RE
from stapel_core.django.cdn.fields import (
    CdnImageField,
    CdnImageListField,
    CdnRefField,
    CdnRefListField,
)

HASH = "a" * 64
REF = f"post/{HASH}"


def _refs_from_blocks(value):
    return [b.get("media") for b in value or [] if isinstance(b, dict)]


# ---------------------------------------------------------------------------
# Extraction by shape
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value, expected", [
    (REF, {REF}),
    (f"post/{'A' * 64}", {f"post/{'A' * 64}"}),  # case-insensitive on the hash
    ("https://cdn.example/post/x.webp", set()),
    ("d41d8cd98f00b204e9800998ecf8427e", set()),  # a Gravatar hash
    ("catalog/my-icon", set()),  # a named (slug) asset
    (f"Post/{HASH}", set()),  # kinds are lowercase slugs
    ("", set()),
    (None, set()),
])
def test_single_ref_extraction_is_by_shape(value, expected):
    assert CdnRefField().refs_of(value) == expected


def test_list_extraction_strings_dicts_and_legacy_items():
    field = CdnRefListField(item_key="key")
    other = f"video/{'b' * 64}"
    value = [REF, {"key": other, "name": "x"}, {"url": "https://x"}, 5, None, "not-a-ref"]
    assert field.refs_of(value) == {REF, other}
    assert CdnRefListField().refs_of([{"key": REF}]) == set()  # no item_key: dicts are opaque
    assert CdnRefListField().refs_of({"key": REF}) == set()  # not a list


def test_refs_from_escape_hatch():
    field = CdnRefListField(refs_from=_refs_from_blocks)
    assert field.refs_from is _refs_from_blocks
    assert field.refs_of([{"media": REF}, {"media": "https://x"}]) == {REF}
    with pytest.raises(TypeError):
        CdnRefListField(refs_from="not callable")


def test_hash_ref_pattern_is_exported_once():
    assert CDN_HASH_REF_RE.match(REF)
    assert not CDN_HASH_REF_RE.match(REF + "0")


# ---------------------------------------------------------------------------
# validate(): kinds allow-list, polymorphic values pass
# ---------------------------------------------------------------------------


def test_kinds_allow_list_rejects_other_ref_kinds():
    field = CdnRefField(kinds=["post"])
    field.validate(REF, None)
    field.validate("https://example.com/avatar.png", None)  # not a ref: not checked
    with pytest.raises(ValidationError):
        field.validate(f"avatar/{HASH}", None)


def test_list_kinds_allow_list():
    field = CdnRefListField(kinds=["post"], item_key="key")
    field.validate([REF, {"key": REF}], None)
    with pytest.raises(ValidationError):
        field.validate([{"key": f"avatar/{HASH}"}], None)


def test_typed_subclasses_keep_their_validation():
    assert issubclass(CdnImageField, CdnRefField)
    assert issubclass(CdnImageListField, CdnRefListField)
    with pytest.raises(ValidationError):
        CdnImageField(image_type="avatar").validate(REF, None)  # type mismatch
    with pytest.raises(ValidationError):
        CdnImageListField(image_type="post", max_images=1).validate([REF, REF], None)


# ---------------------------------------------------------------------------
# Not schema: deconstruct and the autodetector
# ---------------------------------------------------------------------------


def test_ref_field_kwargs_never_reach_deconstruct():
    _, path, args, kwargs = CdnRefField(kinds=["post"], refs_from=_refs_from_blocks, blank=True).deconstruct()
    assert path == "stapel_core.django.cdn.fields.CdnRefField"
    assert kwargs == {"blank": True}
    _, path, _, kwargs = CdnRefListField(item_key="key", kinds=["post"], blank=True).deconstruct()
    assert path == "stapel_core.django.cdn.fields.CdnRefListField"
    assert kwargs == {"blank": True}


def test_typed_field_deconstruct_is_unchanged():
    """The values the pre-claims fields deconstructed to, pinned."""
    assert CdnImageField(image_type="avatar", blank=True, null=True).deconstruct()[1:] == (
        "stapel_core.django.cdn.fields.CdnImageField", [],
        {"image_type": "avatar", "blank": True, "null": True},
    )
    assert CdnImageField(image_type="catalog", ref_kind="slug", max_length=200).deconstruct()[1:] == (
        "stapel_core.django.cdn.fields.CdnImageField", [],
        {"image_type": "catalog", "ref_kind": "slug", "max_length": 200},
    )
    assert CdnImageListField(image_type="product", max_images=5).deconstruct()[1:] == (
        "stapel_core.django.cdn.fields.CdnImageListField", [],
        {"image_type": "product", "max_images": 5},
    )


def _state(fields) -> ProjectState:
    state = ProjectState()
    state.add_model(ModelState("shop", "Item", [("id", models.AutoField(primary_key=True)), *fields]))
    return state


def _detect(before: ProjectState, after: ProjectState) -> dict:
    # ask_initial: without it an app with no migration graph has its
    # changes dropped, and "no changes" would be true of anything.
    questioner = MigrationQuestioner(defaults={"ask_initial": True})
    return MigrationAutodetector(before, after, questioner).changes(graph=MigrationGraph())


def _changes(before, after) -> dict:
    return _detect(_state(before), _state(after))


def test_autodetector_sees_a_real_change():
    """The detector used below is armed: a schema change does show."""
    assert _changes([("cover", CdnRefField(blank=True))], [("cover", CdnRefField(blank=True, max_length=300))])


def test_autodetector_emits_nothing_for_kwarg_changes():
    before = [
        ("images", CdnRefListField(blank=True)),
        ("cover", CdnRefField(blank=True, default="")),
    ]
    after = [
        ("images", CdnRefListField(blank=True, item_key="key", kinds=["post"], refs_from=_refs_from_blocks)),
        ("cover", CdnRefField(blank=True, default="", kinds=["post", "avatar"])),
    ]
    assert _changes(before, after) == {}


def test_swapping_a_plain_field_for_the_type_is_one_alter_field():
    changes = _changes([("images", models.JSONField(default=list, blank=True))],
                       [("images", CdnRefListField(blank=True))])
    ops = [op for migration in changes["shop"] for op in migration.operations]
    assert [type(op).__name__ for op in ops] == ["AlterField"]


def test_existing_cdn_image_field_migrations_still_load():
    """A migration written by an earlier core (the same constructor kwargs)
    applies, renders, and matches the current field with no new change."""
    state = ProjectState()
    CreateModel(
        name="Legacy",
        fields=[
            ("id", models.AutoField(primary_key=True)),
            ("photo", CdnImageField(image_type="avatar", blank=True, null=True)),
            ("gallery", CdnImageListField(image_type="avatar", max_images=5)),
        ],
    ).state_forwards("shop", state)
    rendered = state.apps.get_model("shop", "Legacy")
    assert isinstance(rendered._meta.get_field("photo"), CdnImageField)
    assert rendered._meta.get_field("gallery").max_images == 5

    current = ProjectState()
    current.add_model(ModelState("shop", "Legacy", [
        ("id", models.AutoField(primary_key=True)),
        ("photo", CdnImageField(image_type="avatar", blank=True, null=True)),
        ("gallery", CdnImageListField(image_type="avatar", max_images=5)),
    ]))
    assert _detect(state, current) == {}
