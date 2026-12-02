"""
Cursor-based (anchor) pagination for DRF.

Provides efficient pagination for large datasets using cursor/anchor approach
instead of offset-based pagination. This is ideal for infinite scroll UIs.

Usage:
    from stapel_core.django.api.pagination import AnchorPagination

    class MyViewSet(viewsets.ModelViewSet):
        pagination_class = AnchorPagination

    # Or with custom settings:
    class MyPagination(AnchorPagination):
        page_size = 50
        anchor_field = 'created_at'
        ordering = '-created_at'
"""
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from rest_framework import serializers
from rest_framework.exceptions import ErrorDetail
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.pagination import BasePagination
from rest_framework.response import Response
from rest_framework.request import Request
from django.core.exceptions import FieldDoesNotExist
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Q, QuerySet


def _resolve_field(model, path: str):
    """The model field at a ``__``-separated *path*, or ``None`` when *path*
    is not a concrete field of *model* (an annotation, a non-model source)."""
    if model is None:
        return None
    field = None
    for part in path.split('__'):
        if model is None:
            return None
        try:
            field = model._meta.pk if part == 'pk' else model._meta.get_field(part)
        except FieldDoesNotExist:
            return None
        model = getattr(field, 'related_model', None)
    if getattr(field, 'is_relation', False):
        return None
    return field


@dataclass(frozen=True)
class AnchorPageState:
    """Where the last :meth:`AnchorPagination.paginate_queryset` call left off.

    The anchors are exactly what :meth:`AnchorPagination.get_paginated_response`
    sends as ``next_anchor``/``prev_anchor``: opaque to the client, ``None``
    when there is no page in that direction.
    """

    has_next: bool
    has_prev: bool
    next_anchor: Any
    prev_anchor: Any


class AnchorPagination(BasePagination):
    """
    Cursor-based pagination using an anchor field.

    Query params:
        - anchor: The ``next_anchor``/``prev_anchor`` of a previous page,
          treated as opaque (exclusive). With ``tie_safe`` it is
          ``<value>~<tiebreak>``; a bare ``<value>`` is still accepted.
          A malformed anchor is a 400 on ``anchor``.
        - limit: Number of items to return (default: page_size)
        - direction: 'next' (default), 'prev', or 'center' for bidirectional scrolling

    Response format:
        {
            "items": [...],
            "next_anchor": "2024-01-15T10:30:00Z",  # or null if no more
            "prev_anchor": "2024-01-15T09:00:00Z",  # or null if at start
            "has_next": true,
            "has_prev": false,
            "count": 20  # items in current page
        }

    Direction modes:
        - next: Items after anchor (default)
        - prev: Items before anchor
        - center: Items around anchor (anchor item + items before/after)

    Attributes:
        page_size: Default number of items per page (default: 20)
        max_page_size: Maximum allowed page size (default: 100)
        anchor_field: Model field to use as anchor (default: 'id')
        anchor_param: Query param name for anchor (default: 'anchor')
        limit_param: Query param name for limit (default: 'limit')
        direction_param: Query param name for direction (default: 'direction')
        ordering: Default ordering, must include anchor_field (default: '-id')
    """

    page_size = 100
    max_page_size = 1000
    anchor_field = 'id'

    #: The JSON type the anchor is DECLARED as, or ``None`` to declare it
    #: honestly as either.
    #:
    #: The wire sends the raw value of ``anchor_field``, stringified only when
    #: it carries ``.isoformat()`` — so a datetime anchor really is a string
    #: and an integer anchor really is an integer. This schema used to say
    #: ``type: string`` unconditionally, which is true for every datetime
    #: anchor in the estate and false for every integer one.
    #:
    #: Two libraries found that independently in one sweep, both on a sequence
    #: column: ``stapel-recordings``' transcript page (``sequence_num``) and
    #: ``stapel-chat``' message history (``seq``). Both send an integer against
    #: a declared string. Each library's OTHER paginators anchor on datetimes,
    #: where the claim is true — which is exactly why the one integer anchor
    #: went unnoticed in both.
    #:
    #: ``None`` — declare either — is the DEFAULT on purpose. A paginator that
    #: says nothing is described truthfully rather than confidently wrong, and
    #: a subclass that knows its anchor narrows the claim by setting this to
    #: ``'string'`` or ``'integer'``. Correctness is what you get for free;
    #: precision is what you opt into. The reverse of that is how this defect,
    #: and two before it in this release train, came to exist.
    anchor_type: Optional[str] = None
    anchor_param = 'anchor'
    limit_param = 'limit'
    direction_param = 'direction'
    ordering = '-id'

    #: Key the page on ``(anchor_field, tiebreak_field)`` instead of the anchor
    #: field alone. Off here: the base class is used with unique anchors (ids,
    #: sequence numbers) whose plain value already identifies one row, and
    #: switching it on changes the anchor a client receives. The timestamp
    #: subclasses below switch it on, because many rows can share a timestamp
    #: (a bulk import, a ``queryset.update()``), and a strict comparison on a
    #: shared value skips or repeats rows at a page boundary.
    tie_safe: bool = False

    #: The unique field that orders rows sharing one anchor value. ``pk`` by
    #: default; any unique, non-null, orderable field works.
    tiebreak_field: str = 'pk'

    #: Separator between the anchor value and the tiebreaker in a tie-safe
    #: anchor (``<value>~<tiebreak>``). URL-unreserved, and absent from ISO
    #: timestamps, integers and UUIDs. The tiebreaker is split off at the LAST
    #: separator. An anchor without it is a single-value anchor and pages
    #: exactly as before.
    anchor_separator: str = '~'

    def paginate_queryset(
        self,
        queryset: QuerySet,
        request: Request,
        view: Any = None
    ) -> Optional[List[Any]]:
        """
        Paginate queryset using anchor-based cursor.
        """
        self.request = request
        self.view = view

        # Get pagination params
        self.anchor = request.query_params.get(self.anchor_param)
        self.direction = request.query_params.get(self.direction_param, 'next')
        self.limit = self._get_limit(request)

        # Determine if ordering is descending
        is_descending = self.ordering.startswith('-')
        order_field = self.ordering.lstrip('-')

        # Store for response generation
        self._is_descending = is_descending
        self._order_field = order_field

        # (value, tiebreak) — tiebreak is None for a single-value anchor.
        self._anchor_key = (
            self._parse_anchor(queryset, order_field) if self.anchor else None
        )

        # Handle center direction separately
        if self.direction == 'center' and self.anchor:
            return self._paginate_center(queryset, order_field, is_descending)

        # ``prev`` only means something relative to a cursor. Without an anchor
        # there is no position to walk back from, so it degenerates to the head
        # of the list — the same page ``next`` would hand back — rather than a
        # page served in the reverse of the declared display order.
        is_backward = self.direction == 'prev' and bool(self.anchor)

        # Going backwards the rows are fetched nearest-anchor first (the
        # reverse of the display ordering) so the slice takes the page
        # ADJACENT to the anchor; they are flipped back into display order
        # below.
        queryset = queryset.order_by(
            *(self._reverse_order_by() if is_backward else self._order_by())
        )

        if self.anchor:
            # ``prev`` walks toward the head of the display order: rows that
            # sort BEFORE the anchor; ``next`` walks the rows AFTER it.
            queryset = self._filter_past_anchor(
                queryset, before=self.direction == 'prev'
            )

        # Fetch one extra to check if there's more
        items = list(queryset[:self.limit + 1])

        # Check if there are more items
        if is_backward:
            # Fetched nearest-anchor-first; flip into display order. The extra
            # probe row is the FURTHEST from the anchor, so after the flip it
            # sits at the head.
            items = items[::-1]
            self._has_prev = len(items) > self.limit
            if self._has_prev:
                items = items[1:]  # Remove the extra item
            self._has_next = bool(self.anchor)  # If we have anchor, there's next
        else:
            self._has_next = len(items) > self.limit
            if self._has_next:
                items = items[:-1]  # Remove the extra item
            self._has_prev = bool(self.anchor)  # If we have anchor, there's prev

        self._items = items
        return items

    # ── ordering and the keyset comparison ────────────────────────────────

    def _uses_tiebreak(self) -> bool:
        return self.tie_safe and self.ordering.lstrip('-') not in (
            self.tiebreak_field, 'pk'
        )

    def _order_by(self) -> List[str]:
        """The display ordering: the anchor field, then the tiebreaker in the
        same direction, so rows sharing an anchor value have one fixed order."""
        if not self._uses_tiebreak():
            return [self.ordering]
        prefix = '-' if self.ordering.startswith('-') else ''
        return [self.ordering, f'{prefix}{self.tiebreak_field}']

    def _reverse_order_by(self) -> List[str]:
        return [f[1:] if f.startswith('-') else f'-{f}' for f in self._order_by()]

    def _filter_past_anchor(self, queryset: QuerySet, *, before: bool) -> QuerySet:
        """Rows strictly before (``before=True``) or after the anchor in
        display order.

        A single-value anchor compares on the anchor field alone, as it always
        did. A tie-safe anchor compares the ``(value, tiebreak)`` pair:
        ``field <op> value OR (field = value AND tiebreak <op> tiebreak)``.
        """
        value, tiebreak = self._anchor_key
        field = self._order_field
        # In a descending display order "after" means "smaller".
        op = 'gt' if (before == self._is_descending) else 'lt'
        if tiebreak is None:
            return queryset.filter(**{f'{field}__{op}': value})
        return queryset.filter(
            Q(**{f'{field}__{op}': value})
            | Q(**{field: value, f'{self.tiebreak_field}__{op}': tiebreak})
        )

    def _anchor_row(self, queryset: QuerySet) -> Any:
        value, tiebreak = self._anchor_key
        lookup = {self._order_field: value}
        if tiebreak is not None:
            lookup[self.tiebreak_field] = tiebreak
        return queryset.filter(**lookup).order_by(*self._order_by()).first()

    # ── anchor wire format ─────────────────────────────────────────────────

    def _parse_anchor(self, queryset: QuerySet, order_field: str):
        """``(value, tiebreak)`` from the ``anchor`` query param.

        Each part is converted by its model field, so a malformed anchor is a
        400 on the ``anchor`` param instead of a database error at fetch time.
        A field the model does not declare (an annotation, a non-model
        source) passes the raw string through, as before.
        """
        raw = self.anchor
        tiebreak = None
        if self._uses_tiebreak() and self.anchor_separator in raw:
            raw, tiebreak = raw.rsplit(self.anchor_separator, 1)
            if not raw or not tiebreak:
                self._reject_anchor()
            tiebreak = self._to_python(queryset, self.tiebreak_field, tiebreak)
        return self._to_python(queryset, order_field, raw), tiebreak

    def _to_python(self, queryset: QuerySet, path: str, raw: str):
        field = _resolve_field(getattr(queryset, 'model', None), path)
        if field is None:
            return raw
        try:
            value = field.to_python(raw)
        except (DjangoValidationError, ValueError, TypeError, OverflowError):
            self._reject_anchor()
        if value is None:
            self._reject_anchor()
        return value

    def _reject_anchor(self):
        raise DRFValidationError(
            {self.anchor_param: [ErrorDetail('Malformed anchor.', code='invalid')]}
        )

    def _anchor_of(self, item: Any):
        """The anchor a client sends back to page past *item*."""
        def read(name):
            if isinstance(item, dict):
                if name == 'pk' and 'pk' not in item:
                    return item.get('id')
                return item.get(name)
            return getattr(item, name, None)

        value = read(self._order_field)
        if value is not None and hasattr(value, 'isoformat'):
            value = value.isoformat()
        if value is None or not self._uses_tiebreak():
            return value
        tiebreak = read(self.tiebreak_field)
        if tiebreak is None:
            return value
        return f'{value}{self.anchor_separator}{tiebreak}'

    def _paginate_center(
        self,
        queryset: QuerySet,
        order_field: str,
        is_descending: bool
    ) -> List[Any]:
        """
        Paginate with anchor in the center of results.

        Gets items before and after the anchor, with anchor item included.
        """
        half_limit = self.limit // 2

        # Before the anchor: fetched nearest-first, flipped into display order.
        before_qs = self._filter_past_anchor(queryset, before=True).order_by(
            *self._reverse_order_by()
        )[:half_limit + 1]
        before_items = list(before_qs)[::-1]

        anchor_item = self._anchor_row(queryset)

        after_qs = self._filter_past_anchor(queryset, before=False).order_by(
            *self._order_by()
        )[:half_limit + 1]
        after_items = list(after_qs)

        # Check has_prev/has_next
        self._has_prev = len(before_items) > half_limit
        self._has_next = len(after_items) > half_limit

        # Trim extra items used for has_prev/has_next check
        if self._has_prev:
            before_items = before_items[1:]
        if self._has_next:
            after_items = after_items[:-1]

        # Combine: before + anchor + after
        items = before_items
        if anchor_item:
            items = items + [anchor_item]
        items = items + after_items

        self._items = items
        return items

    def _get_limit(self, request: Request) -> int:
        """Get limit from request, respecting max_page_size."""
        try:
            limit = int(request.query_params.get(self.limit_param, self.page_size))
            return min(limit, self.max_page_size)
        except (ValueError, TypeError):
            return self.page_size

    # ── page state, for a host that builds its own answer ─────────────────
    #
    # Public readers of what ``paginate_queryset`` decided. A view that wraps
    # the page in its own envelope (``{next_cursor, has_more}``) reads these
    # instead of ``_has_next``/``_anchor_of``. Before ``paginate_queryset``
    # runs there is no page: both flags are ``False`` and both anchors ``None``.

    @property
    def page_items(self) -> List[Any]:
        """The rows of the last page paginated, in display order; ``[]`` before.

        A copy: changing it changes neither the page nor its anchors.
        """
        return list(getattr(self, '_items', None) or ())

    @property
    def has_next(self) -> bool:
        """Is there a page after the last one paginated?"""
        return bool(getattr(self, '_has_next', False))

    @property
    def has_prev(self) -> bool:
        """Is there a page before the last one paginated?"""
        return bool(getattr(self, '_has_prev', False))

    def next_anchor(self) -> Any:
        """The anchor that fetches the next page (``direction=next``), or ``None``."""
        items = getattr(self, '_items', None)
        if not items or not self.has_next:
            return None
        return self._anchor_of(items[-1])

    def prev_anchor(self) -> Any:
        """The anchor that fetches the previous page (``direction=prev``), or ``None``."""
        items = getattr(self, '_items', None)
        if not items or not self.has_prev:
            return None
        return self._anchor_of(items[0])

    def page_state(self) -> AnchorPageState:
        """All four at once, as :meth:`get_paginated_response` sends them."""
        return AnchorPageState(
            has_next=self.has_next,
            has_prev=self.has_prev,
            next_anchor=self.next_anchor(),
            prev_anchor=self.prev_anchor(),
        )

    def get_paginated_response(self, data: List[Any]) -> Response:
        """
        Return paginated response with anchor metadata.
        """
        state = self.page_state()
        return Response({
            'items': data,
            'next_anchor': state.next_anchor,
            'prev_anchor': state.prev_anchor,
            'has_next': state.has_next,
            'has_prev': state.has_prev,
            'count': len(data),
        })

    def get_schema_operation_parameters(self, auto_schema=None):
        return [
            {
                "name": self.anchor_param,
                "required": False,
                "in": "query",
                "description": (
                    "Opaque anchor from a previous page's next_anchor or "
                    "prev_anchor (exclusive)"
                    if self._uses_tiebreak()
                    else "Anchor value to paginate from (exclusive)"
                ),
                "schema": {"type": "string"},
            },
            {
                "name": self.limit_param,
                "required": False,
                "in": "query",
                "description": f"Number of items (default {self.page_size}, max {self.max_page_size})",
                "schema": {"type": "integer"},
            },
            {
                "name": self.direction_param,
                "required": False,
                "in": "query",
                "description": "Pagination direction",
                "schema": {
                    "type": "string",
                    "enum": ["next", "prev", "center"],
                    "default": "next",
                },
            },
        ]

    def _anchor_schema(self, which: str) -> Dict:
        """How this paginator's anchor is declared (see :attr:`anchor_type`)."""
        description = f'Anchor value for {which} page'
        if self._uses_tiebreak():
            # Always a string, whatever ``anchor_type`` says: the anchor is
            # ``<value>~<tiebreak>``, not the raw value of any field.
            return {
                'type': 'string',
                'nullable': True,
                'example': None,
                'description': (
                    f'{description}. Opaque string; pass it back as `anchor` '
                    'unchanged.'
                ),
            }
        if self.anchor_type:
            return {
                'type': self.anchor_type,
                'nullable': True,
                'description': description,
                'example': None,
            }
        return {
            'oneOf': [{'type': 'string'}, {'type': 'integer'}],
            'nullable': True,
            'example': None,
            'description': (
                f'{description}. The raw value of the ordering field: a string '
                'for a datetime anchor, an integer for a sequence one. Set '
                '`anchor_type` on the paginator to narrow this.'
            ),
        }

    def get_paginated_response_schema(self, schema: Dict) -> Dict:
        """
        Return OpenAPI schema for paginated response.

        Every envelope property but ``items`` carries an ``example`` (a page
        holding the one example item): drf-spectacular wraps an item example
        of a paginated list into this envelope only when it can read one per
        property, and otherwise documents the bare item as the page.
        """
        return {
            'type': 'object',
            'properties': {
                'items': schema,
                'next_anchor': self._anchor_schema('next'),
                'prev_anchor': self._anchor_schema('previous'),
                'has_next': {
                    'type': 'boolean',
                    'description': 'Whether there are more items after this page',
                    'example': False,
                },
                'has_prev': {
                    'type': 'boolean',
                    'description': 'Whether there are items before this page',
                    'example': False,
                },
                'count': {
                    'type': 'integer',
                    'description': 'Number of items in current page',
                    'example': 1,
                },
            },
            'required': ['items', 'has_next', 'has_prev', 'count'],
        }


class AnchorPaginationSerializer(serializers.Serializer):
    """
    Serializer for anchor pagination response (for Swagger docs).

    Usage with drf-spectacular:
        @extend_schema(
            responses={200: AnchorPaginationSerializer(child=MyItemSerializer())}
        )
    """
    items = serializers.ListField(child=serializers.DictField())
    next_anchor = serializers.CharField(allow_null=True)
    prev_anchor = serializers.CharField(allow_null=True)
    has_next = serializers.BooleanField()
    has_prev = serializers.BooleanField()
    count = serializers.IntegerField()


# Convenience subclasses for common use cases

class CreatedAtAnchorPagination(AnchorPagination):
    """Anchor pagination by created_at (newest first), tie-safe on the pk."""
    anchor_field = 'created_at'
    ordering = '-created_at'
    tie_safe = True


class UpdatedAtAnchorPagination(AnchorPagination):
    """Anchor pagination by updated_at (newest first), tie-safe on the pk."""
    anchor_field = 'updated_at'
    ordering = '-updated_at'
    tie_safe = True


class IDAnchorPagination(AnchorPagination):
    """Anchor pagination by ID (newest first, assumes auto-increment)."""
    anchor_field = 'id'
    ordering = '-id'
