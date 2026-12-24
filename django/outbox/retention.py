"""Retention of dispatched outbox rows, and the limits of a failing one.

Only DISPATCHED rows are ever deleted here. A row that was not delivered, or
that was parked, is the only copy of an event somebody still expects; it is
counted next to every purge and left alone.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.core.exceptions import ImproperlyConfigured
from django.db import router
from django.db.models import Count, Min, Q
from django.utils import timezone

from stapel_core.comm.config import comm_setting

#: Rows per DELETE. One statement is one transaction, so this bounds how long
#: row locks are held and how much a stopped sweep has to repeat (nothing).
DEFAULT_BATCH = 1000

_MAX_DAYS = 36500


def _number(value, name: str, *, maximum: float) -> float:
    if (
        isinstance(value, bool) or not isinstance(value, (int, float))
        or not math.isfinite(value) or not 0 < value <= maximum
    ):
        raise ImproperlyConfigured(
            f'STAPEL_COMM["{name}"] must be a number above 0 (at most '
            f"{maximum:g}), got {value!r}"
        )
    return float(value)


def _days(value, name: str) -> timedelta | None:
    if value is None:
        return None
    return timedelta(days=_number(value, name, maximum=_MAX_DAYS))


@dataclass(frozen=True)
class RetentionPolicy:
    default: timedelta | None
    #: ``(prefix, duration)``, longest prefix first.
    streams: tuple[tuple[str, timedelta | None], ...] = ()

    def for_topic(self, topic: str) -> timedelta | None:
        for prefix, duration in self.streams:
            if topic.startswith(prefix):
                return duration
        return self.default


def retention_policy() -> RetentionPolicy:
    """The configured policy. Raises ``ImproperlyConfigured`` rather than
    guess: a sweep must not delete on a value it could not read."""
    streams = comm_setting("OUTBOX_RETENTION_STREAMS")
    if not isinstance(streams, dict) or not all(
        isinstance(prefix, str) and prefix for prefix in streams
    ):
        raise ImproperlyConfigured(
            'STAPEL_COMM["OUTBOX_RETENTION_STREAMS"] must map non-empty '
            f"event-name prefixes to days or None, got {streams!r}"
        )
    return RetentionPolicy(
        default=_days(comm_setting("OUTBOX_RETENTION_DAYS"), "OUTBOX_RETENTION_DAYS"),
        streams=tuple(sorted(
            (
                (prefix, _days(value, f'OUTBOX_RETENTION_STREAMS"]["{prefix}'))
                for prefix, value in streams.items()
            ),
            key=lambda item: len(item[0]), reverse=True,
        )),
    )


def retention_is_decided() -> bool:
    """Did the host choose a retention, any, or does it run on the default?"""
    from django.conf import settings

    comm = getattr(settings, "STAPEL_COMM", None) or {}
    return "OUTBOX_RETENTION_DAYS" in comm or bool(comm.get("OUTBOX_RETENTION_STREAMS"))


def parking_policy() -> tuple[timedelta | None, int]:
    """``(time since the first failure or None, fewest attempts)``."""
    after = _days(comm_setting("OUTBOX_PARK_AFTER_DAYS"), "OUTBOX_PARK_AFTER_DAYS")
    attempts = comm_setting("OUTBOX_PARK_MIN_ATTEMPTS")
    return after, math.ceil(
        _number(attempts, "OUTBOX_PARK_MIN_ATTEMPTS", maximum=1_000_000)
    )


def stalled_after() -> timedelta:
    return timedelta(minutes=_number(
        comm_setting("OUTBOX_STALLED_MINUTES"), "OUTBOX_STALLED_MINUTES",
        maximum=_MAX_DAYS * 1440,
    ))


@dataclass(frozen=True)
class StreamCount:
    topic: str
    rows: int
    oldest: datetime
    #: ``None``: kept by configuration.
    keep: timedelta | None


@dataclass
class SweepReport:
    applied: bool
    expired: list[StreamCount] = field(default_factory=list)
    kept: list[StreamCount] = field(default_factory=list)
    deleted: int = 0
    #: Expired rows still there after the run, counted again.
    remaining: int = 0
    #: ``(prefix, keep)`` of the overrides that match no topic in the table.
    unmatched: list[tuple[str, timedelta | None]] = field(default_factory=list)
    #: Rows retention does not cover: they still hold their payload.
    undelivered: int = 0
    parked: int = 0


def _topics() -> list[str]:
    """Every topic in the table, the empty one included."""
    from stapel_core.django.db import indexed_distinct

    from .models import OutboxEvent

    rows = OutboxEvent.objects.all()
    topics = indexed_distinct(rows, "topic")
    return [""] + topics if rows.filter(topic="").exists() else topics


def unmatched_prefixes(policy: RetentionPolicy) -> list[tuple[str, timedelta | None]]:
    """Overrides that match no topic: a typo, or a stream without rows. An
    empty table says nothing about either."""
    topics = _topics()
    return [
        (prefix, keep) for prefix, keep in sorted(policy.streams)
        if topics and not any(topic.startswith(prefix) for topic in topics)
    ]


def _by_duration(policy: RetentionPolicy) -> dict[timedelta | None, list[str]]:
    groups: dict[timedelta | None, list[str]] = {}
    for topic in _topics():
        groups.setdefault(policy.for_topic(topic), []).append(topic)
    return groups


def expired_groups(policy: RetentionPolicy, now: datetime, *, grace=timedelta(0)):
    """``[(queryset, duration)]`` of the rows past retention. The dry run, the
    purge, the recount and the system check all select rows here."""
    from .models import OutboxEvent

    return [
        (
            OutboxEvent.objects.filter(
                topic__in=topics, dispatched_at__lt=now - duration - grace
            ),
            duration,
        )
        for duration, topics in _by_duration(policy).items() if duration is not None
    ]


def _counts(queryset, keep) -> list[StreamCount]:
    return [
        StreamCount(row["topic"], row["rows"], row["oldest"], keep)
        for row in queryset.order_by("topic").values("topic").annotate(
            rows=Count("pk"), oldest=Min("dispatched_at"),
        )
    ]


def delete_rows(queryset) -> int:
    """One ``DELETE ... WHERE`` with every condition of *queryset* in it.

    Not ``queryset.delete()``: as soon as any ``post_delete`` receiver without
    a sender is connected, Django reads the rows first and then deletes them by
    primary key alone, a row that was put back for delivery in between
    included. No model signals are sent.
    """
    return queryset._raw_delete(router.db_for_write(queryset.model))


def _delete(queryset, batch: int, progress) -> int:
    """Delete *queryset* oldest first, *batch* rows per transaction.

    The walk only moves forward, so rows it may not delete (another sweep is
    deleting them, a trigger refuses) end it instead of looping it, and index
    entries of rows already deleted are not read again.
    """
    deleted, position = 0, None
    ordered = queryset.order_by("dispatched_at", "pk")
    while True:
        page = ordered
        if position is not None:
            at, pk = position
            page = page.filter(
                Q(dispatched_at__gt=at) | Q(dispatched_at=at, pk__gt=pk),
                dispatched_at__gte=at,
            )
        rows = list(page.values_list("dispatched_at", "pk")[:batch])
        if not rows:
            return deleted
        position = rows[-1]
        # Every condition again, in the statement that deletes: a row put back
        # for delivery since it was read is not deleted.
        deleted += delete_rows(
            queryset.filter(pk__in=[pk for _, pk in rows], parked_at__isnull=True)
        )
        if progress is not None:
            progress(deleted)


def sweep(
    *, apply: bool = False, batch: int = DEFAULT_BATCH, now: datetime | None = None,
    progress=None,
) -> SweepReport:
    """Count, and with ``apply=True`` delete, dispatched rows past retention."""
    from .models import OutboxEvent

    policy = retention_policy()
    now = now or timezone.now()
    groups = expired_groups(policy, now)
    report = SweepReport(applied=apply)
    for queryset, duration in groups:
        report.expired += _counts(queryset, duration)
    kept = _by_duration(policy).get(None)
    if kept:
        report.kept = _counts(
            OutboxEvent.objects.filter(topic__in=kept, dispatched_at__isnull=False), None
        )
    if apply:
        for queryset, _ in groups:
            report.deleted += _delete(queryset, max(1, int(batch)), progress)
        report.remaining = sum(queryset.count() for queryset, _ in groups)
    else:
        report.remaining = sum(stream.rows for stream in report.expired)
    report.unmatched = unmatched_prefixes(policy)
    waiting = OutboxEvent.objects.filter(dispatched_at__isnull=True)
    report.parked = waiting.filter(parked_at__isnull=False).count()
    report.undelivered = waiting.filter(parked_at__isnull=True).count()
    return report


__all__ = [
    "DEFAULT_BATCH",
    "RetentionPolicy",
    "StreamCount",
    "SweepReport",
    "delete_rows",
    "expired_groups",
    "parking_policy",
    "retention_is_decided",
    "retention_policy",
    "stalled_after",
    "sweep",
    "unmatched_prefixes",
]
