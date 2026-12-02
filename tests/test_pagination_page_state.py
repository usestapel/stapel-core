"""Public page state on the anchor paginator.

A host view that answers in its own envelope (``{next_cursor, has_more}``)
needs what ``paginate_queryset`` decided without reading ``_has_next`` or
calling ``_anchor_of``. ``has_next``/``has_prev``, ``next_anchor()``/
``prev_anchor()`` and ``page_state()`` are that API; they agree with what
``get_paginated_response`` sends, and the private names keep working.
"""
import datetime

import pytest
from django.contrib.auth import get_user_model
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from stapel_core.django.api.pagination import (
    AnchorPageState,
    AnchorPagination,
    CreatedAtAnchorPagination,
)

_factory = APIRequestFactory()


class JoinedPagination(CreatedAtAnchorPagination):
    """The tie-safe timestamp paginator, on a column the user table has."""

    anchor_field = "date_joined"
    ordering = "-date_joined"


def _request(**params):
    return Request(_factory.get("/items", params))


@pytest.fixture
def users(db):
    User = get_user_model()
    base = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    tie = base + datetime.timedelta(hours=1)
    stamps = [base, tie, tie, tie, base + datetime.timedelta(hours=2)]
    rows = []
    for n, stamp in enumerate(stamps):
        rows.append(User.objects.create(username=f"page{n}", email=f"p{n}@example.com",
                                        date_joined=stamp))
    return User.objects.filter(username__startswith="page")


def _page(qs, **params):
    paginator = JoinedPagination()
    items = paginator.paginate_queryset(qs, _request(**params))
    return paginator, items


class TestBeforePaginating:
    def test_no_page_yet(self):
        p = JoinedPagination()
        assert p.has_next is False and p.has_prev is False
        assert p.next_anchor() is None and p.prev_anchor() is None
        assert p.page_state() == AnchorPageState(False, False, None, None)


@pytest.mark.django_db
class TestAfterPaginating:
    def test_state_matches_the_response(self, users):
        p, items = _page(users, limit=2)
        body = p.get_paginated_response([i.pk for i in items]).data
        state = p.page_state()

        assert state.has_next is True and state.has_prev is False
        assert body["has_next"] == state.has_next == p.has_next
        assert body["has_prev"] == state.has_prev == p.has_prev
        assert body["next_anchor"] == state.next_anchor == p.next_anchor()
        assert body["prev_anchor"] is None and p.prev_anchor() is None
        assert "~" in state.next_anchor  # tie-safe: <value>~<pk>

    def test_walking_with_the_public_anchor_reaches_every_row_once(self, users):
        seen, anchor = [], None
        while True:
            params = {"limit": 2}
            if anchor:
                params["anchor"] = anchor
            p, items = _page(users, **params)
            seen += [i.pk for i in items]
            if not p.has_next:
                break
            anchor = p.next_anchor()
        assert sorted(seen) == sorted(users.values_list("pk", flat=True))
        assert len(seen) == len(set(seen)) == 5

    def test_prev_anchor_on_a_middle_page(self, users):
        first, _ = _page(users, limit=2)
        p, items = _page(users, limit=2, anchor=first.next_anchor())
        assert p.has_prev is True
        back, back_items = _page(users, limit=2, anchor=p.prev_anchor(), direction="prev")
        assert [i.pk for i in back_items] == [i.pk for i in _page(users, limit=2)[1]]

    def test_last_page_has_no_next_anchor(self, users):
        p, _ = _page(users, limit=10)
        assert p.has_next is False and p.next_anchor() is None

    def test_private_names_still_work(self, users):
        p, items = _page(users, limit=2)
        assert p._has_next is p.has_next
        assert p._has_prev is p.has_prev
        assert p._anchor_of(items[-1]) == p.next_anchor()


class TestSubclassThatSetsTheFlagsItself:
    def test_properties_read_the_private_flags(self):
        class Own(AnchorPagination):
            def paginate_queryset(self, queryset, request, view=None):
                self._order_field = "id"
                self._has_next, self._has_prev = True, False
                self._items = [{"id": 7}]
                return self._items

        p = Own()
        p.paginate_queryset(None, None)
        assert p.has_next is True and p.has_prev is False
        assert p.next_anchor() == 7 and p.prev_anchor() is None


class TestPageItems:
    def test_empty_before_paginating(self):
        assert JoinedPagination().page_items == []

    @pytest.mark.parametrize("direction", ["next", "prev", "center"])
    def test_is_the_page_just_served(self, users, direction):
        _, first = _page(users, limit=2)
        anchor = JoinedPagination()
        anchor.paginate_queryset(users, _request(limit=2))
        params = {"limit": 2}
        if direction != "next":
            params.update(anchor=anchor.next_anchor(), direction=direction)
        paginator, items = _page(users, **params)
        assert paginator.page_items == items
        # The private name keeps working and agrees.
        assert paginator._items == items

    def test_is_a_copy(self, users):
        paginator, items = _page(users, limit=2)
        paginator.page_items.clear()
        assert paginator.page_items == items
        assert paginator.next_anchor() is not None
