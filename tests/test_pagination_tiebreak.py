"""Anchor pagination over rows that share an anchor value.

A bulk import stamps many rows with one ``created_at``. A keyset on that one
column cannot tell them apart: a page boundary inside the run either skips the
rest of the run (strict comparison) or repeats it. ``CreatedAtAnchorPagination``
keys on ``(created_at, pk)`` so every row is reachable exactly once in a stable
order, whichever direction the client walks.
"""
import datetime
import uuid

import pytest
from django.db import connection, models
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView

from stapel_core.django.api.pagination import (
    AnchorPagination,
    CreatedAtAnchorPagination,
)

_factory = APIRequestFactory()


class PaginationTieRow(models.Model):
    created_at = models.DateTimeField()
    owner = models.CharField(max_length=16, default="a")

    class Meta:
        app_label = "users"


class PaginationTieUuidRow(models.Model):
    """UUID primary key: the tiebreaker is compared as a uuid, not an int."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    created_at = models.DateTimeField()

    class Meta:
        app_label = "users"


@pytest.fixture(scope="session")
def _tie_table(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        existing = connection.introspection.table_names()
        for model in (PaginationTieRow, PaginationTieUuidRow):
            if model._meta.db_table not in existing:
                with connection.schema_editor() as editor:
                    editor.create_model(model)


@pytest.fixture
def rows(db, _tie_table):
    base = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    tie = base + datetime.timedelta(hours=1)
    stamps = [
        base,
        tie, tie, tie, tie, tie,
        base + datetime.timedelta(hours=2),
        base + datetime.timedelta(hours=3),
    ]
    objs = [PaginationTieRow.objects.create(created_at=s) for s in stamps]
    return objs, tie


@pytest.fixture
def uuid_rows(db, _tie_table):
    """UUID pks and microsecond stamps: runs of equal microseconds next to
    stamps one microsecond apart, so a comparison that truncates or compares
    as text shows up as a skipped or repeated row."""
    t = datetime.datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=datetime.timezone.utc)
    us = datetime.timedelta(microseconds=1)
    stamps = [t - us, t, t, t, t + us, t + us, t + 2 * us, t + 2 * us, t + 2 * us, t + 3 * us]
    objs = [PaginationTieUuidRow.objects.create(created_at=s) for s in stamps]
    return objs, t


def _page(paginator_cls, model=PaginationTieRow, **params):
    paginator = paginator_cls()
    request = Request(_factory.get("/", params))
    items = paginator.paginate_queryset(model.objects.all(), request)
    body = paginator.get_paginated_response([o.pk for o in items]).data
    return body


def _display_order(objs, descending=True):
    return [
        o.pk for o in sorted(
            objs, key=lambda o: (o.created_at, o.pk), reverse=descending
        )
    ]


class Small(CreatedAtAnchorPagination):
    page_size = 2


class SmallAsc(CreatedAtAnchorPagination):
    page_size = 2
    ordering = "created_at"


@pytest.mark.parametrize("cls,descending", [(Small, True), (SmallAsc, False)])
@pytest.mark.parametrize("limit", [1, 2, 3, 4])
def test_forward_walk_returns_every_row_once_in_stable_order(rows, cls, descending, limit):
    objs, _ = rows
    seen, anchor, hops = [], None, 0
    while True:
        params = {"limit": limit}
        if anchor:
            params["anchor"] = anchor
        body = _page(cls, **params)
        seen += body["items"]
        hops += 1
        assert hops <= len(objs) + 1, "the walk does not terminate"
        if not body["has_next"]:
            break
        anchor = body["next_anchor"]
    assert seen == _display_order(objs, descending)


@pytest.mark.parametrize("cls,descending", [(Small, True), (SmallAsc, False)])
@pytest.mark.parametrize("limit", [1, 2, 3])
def test_backward_walk_returns_every_row_once_in_stable_order(rows, cls, descending, limit):
    objs, _ = rows
    order = _display_order(objs, descending)
    # Start past the tail: the anchor of the last row, walked backwards.
    tail = _page(cls, limit=len(objs) - 1)
    assert tail["has_next"] is True
    last_page = _page(cls, limit=1, anchor=tail["next_anchor"])
    assert last_page["items"] == [order[-1]]
    pages, anchor, hops = [last_page["items"]], last_page["prev_anchor"], 0
    while anchor:
        body = _page(cls, limit=limit, anchor=anchor, direction="prev")
        pages.insert(0, body["items"])
        hops += 1
        assert hops <= len(objs) + 1, "the walk does not terminate"
        anchor = body["prev_anchor"] if body["has_prev"] else None
    assert [pk for page in pages for pk in page] == order


@pytest.mark.parametrize("cls,descending", [(Small, True), (SmallAsc, False)])
def test_center_is_the_window_around_the_anchor_row(rows, cls, descending):
    objs, _ = rows
    order = _display_order(objs, descending)
    # Every row's own anchor is the next_anchor of the one-row page it fills.
    anchors = []
    for i in range(len(order) - 1):
        body = _page(cls, limit=i + 1)
        anchors.append(body["next_anchor"])
    for i, anchor in enumerate(anchors):
        body = _page(cls, limit=4, anchor=anchor, direction="center")
        lo, hi = max(0, i - 2), min(len(order), i + 3)
        assert body["items"] == order[lo:hi], (i, anchor)
        assert body["has_prev"] is (i - 2 > 0)
        assert body["has_next"] is (i + 3 < len(order))


def test_anchor_carries_the_tiebreaker(rows):
    objs, tie = rows
    body = _page(Small, limit=4)
    value, _, tiebreak = body["next_anchor"].rpartition("~")
    assert value == tie.isoformat()
    assert int(tiebreak) == body["items"][-1]


def test_legacy_single_value_anchor_pages_past_the_value(rows):
    """An anchor minted before the tiebreaker existed keeps its meaning:
    strictly past that timestamp, as it always did."""
    objs, tie = rows
    body = _page(Small, limit=10, anchor=tie.isoformat())
    older = [o.pk for o in objs if o.created_at < tie]
    assert body["items"] == older


def test_legacy_anchor_center_still_finds_its_row(rows):
    objs, tie = rows
    body = _page(Small, limit=4, anchor=objs[0].created_at.isoformat(), direction="center")
    assert objs[0].pk in body["items"]


@pytest.mark.parametrize(
    "anchor",
    ["not-a-date", "2026-13-45T00:00:00", "2026-01-01T01:00:00+00:00~abc", "~5"],
)
def test_malformed_anchor_is_a_validation_error(rows, anchor):
    with pytest.raises(ValidationError) as exc:
        _page(Small, anchor=anchor)
    assert "anchor" in exc.value.detail


class _ListView(APIView):
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        paginator = Small()
        items = paginator.paginate_queryset(PaginationTieRow.objects.all(), request, self)
        return paginator.get_paginated_response([o.pk for o in items])


@pytest.mark.parametrize("anchor", ["not-a-date", "2026-01-01T01:00:00+00:00~abc"])
def test_malformed_anchor_is_a_400_not_a_500(rows, anchor):
    response = _ListView.as_view()(_factory.get("/", {"anchor": anchor}))
    assert response.status_code == 400


class IntegerSequence(AnchorPagination):
    """A unique integer anchor, as a transcript or message sequence is."""

    anchor_field = "id"
    ordering = "id"
    page_size = 2


def test_unique_anchor_paginators_keep_the_plain_anchor(rows):
    objs, _ = rows
    body = _page(IntegerSequence, limit=2)
    assert body["next_anchor"] == objs[1].pk
    body = _page(IntegerSequence, limit=2, anchor=str(objs[1].pk))
    assert body["items"] == [objs[2].pk, objs[3].pk]


def test_malformed_integer_anchor_is_a_validation_error(rows):
    with pytest.raises(ValidationError):
        _page(IntegerSequence, anchor="abc")


class _SequenceView(APIView):
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        paginator = IntegerSequence()
        items = paginator.paginate_queryset(PaginationTieRow.objects.all(), request, self)
        return paginator.get_paginated_response([o.pk for o in items])


def test_malformed_integer_anchor_is_a_400_not_a_500(rows):
    response = _SequenceView.as_view()(_factory.get("/", {"anchor": "abc"}))
    assert response.status_code == 400


@pytest.mark.parametrize("cls,descending", [(Small, True), (SmallAsc, False)])
@pytest.mark.parametrize("limit", [1, 2, 3])
def test_uuid_microsecond_walks_every_direction(uuid_rows, cls, descending, limit):
    objs, _ = uuid_rows
    model = PaginationTieUuidRow
    order = _display_order(objs, descending)

    # Forward.
    seen, anchor = [], None
    while True:
        params = {"limit": limit, **({"anchor": anchor} if anchor else {})}
        body = _page(cls, model, **params)
        seen += body["items"]
        if not body["has_next"]:
            break
        anchor = body["next_anchor"]
    assert seen == order

    # Backward from the last row.
    head = _page(cls, model, limit=len(order) - 1)
    last = _page(cls, model, limit=1, anchor=head["next_anchor"])
    assert last["items"] == order[-1:]
    pages, anchor = [last["items"]], last["prev_anchor"]
    while anchor:
        body = _page(cls, model, limit=limit, anchor=anchor, direction="prev")
        pages.insert(0, body["items"])
        anchor = body["prev_anchor"] if body["has_prev"] else None
    assert [pk for page in pages for pk in page] == order

    # Center on every row.
    for i in range(len(order) - 1):
        anchor = _page(cls, model, limit=i + 1)["next_anchor"]
        body = _page(cls, model, limit=4, anchor=anchor, direction="center")
        assert body["items"] == order[max(0, i - 2):i + 3], (i, anchor)


def test_uuid_microsecond_anchor_round_trips_exactly(uuid_rows):
    objs, t = uuid_rows
    body = _page(Small, PaginationTieUuidRow, limit=1)
    value, _, tiebreak = body["next_anchor"].rpartition("~")
    newest = max(objs, key=lambda o: (o.created_at, o.pk))
    assert value == newest.created_at.isoformat()
    assert value.endswith(".123459+00:00")
    assert uuid.UUID(tiebreak) == newest.pk


def test_backend_under_test_is_named(db):
    """Prints the backend so a Postgres run cannot pass silently on SQLite."""
    import os

    vendor = connection.vendor
    print(f"pagination tiebreak backend: {vendor}")
    if os.environ.get("STAPEL_TEST_DATABASE_URL"):
        assert vendor == "postgresql"


def test_tie_safe_anchor_is_declared_an_opaque_string():
    """The wire sends ``<value>~<tiebreak>``; the schema must not claim the
    raw field value, a datetime, or an integer."""
    for cls in (Small, SmallAsc):
        p = cls()
        for which in ("next_anchor", "prev_anchor"):
            declared = p.get_paginated_response_schema({})["properties"][which]
            assert declared["type"] == "string"
            assert "oneOf" not in declared and "format" not in declared
            assert "Opaque" in declared["description"]
        param = next(x for x in p.get_schema_operation_parameters() if x["name"] == "anchor")
        assert param["schema"] == {"type": "string"}
        assert "Opaque" in param["description"]


def test_tie_safe_wins_over_a_declared_anchor_type():
    class Misdeclared(CreatedAtAnchorPagination):
        anchor_type = "integer"

    assert Misdeclared().get_paginated_response_schema({})["properties"]["next_anchor"]["type"] == "string"


def test_plain_paginators_keep_their_declaration():
    declared = IntegerSequence().get_paginated_response_schema({})["properties"]["next_anchor"]
    assert declared["oneOf"] == [{"type": "string"}, {"type": "integer"}]
