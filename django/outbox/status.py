"""What the outbox still owes: overdue and parked rows.

A failing row under a running relay is attempted at least every five minutes
(the backoff ceiling), so a row that has been DUE for longer than
``OUTBOX_STALLED_MINUTES`` was not tried at all: no relay runs, it does not
keep up, or its passes end early because the broker cannot be reached.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.utils import timezone

from .retention import stalled_after

logger = logging.getLogger(__name__)

#: Counting stops here: these numbers are read at every start and scrape.
COUNT_CAP = 10_000
#: Streams named in a summary.
TOPIC_CAP = 5

HEALTH_CHECK_NAME = "outbox"


@dataclass(frozen=True)
class Backlog:
    count: int
    oldest: datetime
    topics: tuple[str, ...]

    def describe(self) -> str:
        count = f"{COUNT_CAP}+" if self.count >= COUNT_CAP else str(self.count)
        return (
            f"{count} row(s), oldest from {self.oldest:%Y-%m-%d %H:%M %Z}, "
            f"streams: {', '.join(self.topics)}"
        )


def overdue_rows(now: datetime | None = None, *, after: timedelta | None = None):
    from .models import OutboxEvent

    horizon = (now or timezone.now()) - (stalled_after() if after is None else after)
    return OutboxEvent.objects.filter(
        dispatched_at__isnull=True, parked_at__isnull=True, next_attempt_at__lt=horizon,
    )


def parked_rows():
    from .models import OutboxEvent

    return OutboxEvent.objects.filter(dispatched_at__isnull=True, parked_at__isnull=False)


def backlog(queryset) -> Backlog | None:
    """Count, oldest and streams of *queryset* over its first rows."""
    rows = list(
        queryset.order_by("created_at").values_list("created_at", "topic")[:COUNT_CAP]
    )
    if not rows:
        return None
    topics = sorted({topic for _, topic in rows})
    if len(topics) > TOPIC_CAP:
        topics = topics[:TOPIC_CAP] + [f"and {len(topics) - TOPIC_CAP} more"]
    return Backlog(count=len(rows), oldest=rows[0][0], topics=tuple(topics))


def relay_keeps_up() -> bool | None:
    """The health probe. ``None``: the table could not be asked."""
    from django.db import transaction

    try:
        with transaction.atomic():
            return not overdue_rows().exists()
    except Exception as exc:  # noqa: BLE001 - not migrated, no database, bad setting
        logger.warning("outbox health: cannot read the outbox: %s", type(exc).__name__)
        return None


def register_health_check() -> None:
    """``checks.outbox`` of ``/api/health/``, not critical. Idempotent."""
    from stapel_core.django.monitoring import health

    if all(name != HEALTH_CHECK_NAME for name, _, _ in health._dependency_checks):
        health.register_dependency_check(HEALTH_CHECK_NAME, relay_keeps_up)


__all__ = [
    "Backlog",
    "backlog",
    "overdue_rows",
    "parked_rows",
    "register_health_check",
    "relay_keeps_up",
]
