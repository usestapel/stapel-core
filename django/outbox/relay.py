"""Outbox delivery: first-chance dispatch after commit + retrying relay."""
from __future__ import annotations

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .models import OutboxEvent

logger = logging.getLogger(__name__)

MAX_BACKOFF_SECONDS = 300


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(2 ** attempts, MAX_BACKOFF_SECONDS))


class DeliveryNotConfirmed(RuntimeError):
    """The transport still had the message when the flush timeout expired."""


class DeliveryFailed(RuntimeError):
    """The transport reported a delivery error for this message."""


def _mark_failed(row: OutboxEvent, exc: Exception) -> None:
    row.attempts += 1
    row.next_attempt_at = timezone.now() + _backoff(row.attempts)
    row.last_error = repr(exc)[:2000]
    row.save(update_fields=["attempts", "next_attempt_at", "last_error"])
    logger.warning(
        "outbox delivery failed topic=%s attempts=%s: %r",
        row.topic, row.attempts, exc,
    )


def _mark_dispatched(row: OutboxEvent) -> None:
    row.dispatched_at = timezone.now()
    row.last_error = ""
    row.save(update_fields=["dispatched_at", "last_error"])


def _publish_row(row: OutboxEvent) -> str | None:
    """Hand the row's event to the transport; its event id, or None on failure.

    Marks only FAILURE. Success is not known yet at this point — see
    :func:`_confirm_delivery`.
    """
    from stapel_core.bus.event import Event
    from stapel_core.comm.actions import deliver

    try:
        event = Event.from_json(row.event_json)
        deliver(event)
    except Exception as exc:
        _mark_failed(row, exc)
        return None
    return event.event_id


def _confirm_delivery(published, report) -> list[OutboxEvent]:
    """Wait for the transport's delivery reports before believing any of it.

    ``dispatched_at`` is the outbox's one claim about the outside world, and
    for an asynchronous producer ``deliver()`` returning is not evidence for
    it: librdkafka has accepted the message into a local queue and nothing
    has acknowledged anything. Marking the row there is how a message gets
    LOST rather than retried — the row says sent, so no later sweep touches
    it, and a process that exits before the queue drains takes it with it
    ("Producer terminating with 1 message still in queue", observed on a
    client host).

    So the mark waits for ``bus.flush()``, which returns once the delivery
    reports are in — and then reads each row's OWN report. A drained queue is
    not a delivered one: a message whose delivery failed for good (message
    timeout, broker refusal) leaves librdkafka's queue too, so ``flush()``
    returns 0 for it. Only a report without error confirms a row; a failed
    or missing report leaves it unsent, and the relay sends it again —
    at-least-once with an idempotent subscriber is the contract everywhere
    else in this file too.

    *published* is ``[(row, event_id)]``; returns the rows confirmed.
    """
    from stapel_core.bus import flush
    from stapel_core.bus.delivery import DELIVERED, FAILED, UNTRACKED

    try:
        remaining = flush()
    except Exception as exc:  # a transport that cannot even be asked
        for row, _ in published:
            _mark_failed(row, exc)
        return []
    confirmed = []
    for row, event_id in published:
        state, error = report.outcome(event_id)
        if state == DELIVERED or (state == UNTRACKED and not remaining):
            # UNTRACKED: a synchronous backend, whose publish() returning was
            # the acknowledgement.
            confirmed.append(row)
        elif state == FAILED:
            _mark_failed(row, DeliveryFailed(error))
        else:
            _mark_failed(row, DeliveryNotConfirmed(
                f"delivery not confirmed by the transport before the flush "
                f"timeout ({remaining} message(s) still queued); the row "
                f"stays unsent"
            ))
    return confirmed


def _deliver_row(row: OutboxEvent) -> bool:
    """Publish one row and mark it only once delivery is confirmed."""
    from stapel_core.bus.delivery import track_delivery

    with track_delivery() as report:
        event_id = _publish_row(row)
        if event_id is None:
            return False
        if not _confirm_delivery([(row, event_id)], report):
            return False
    _mark_dispatched(row)
    return True


def dispatch_one(pk) -> bool:
    """Deliver a single row (first-chance path from emit's on_commit)."""
    row = OutboxEvent.objects.filter(pk=pk, dispatched_at__isnull=True).first()
    if row is None:
        return True
    return _deliver_row(row)


def dispatch_pending(limit: int = 100) -> tuple[int, int]:
    """Deliver due undispatched rows. Returns (delivered, failed)."""
    from django.db import connection

    from stapel_core.bus.delivery import track_delivery

    now = timezone.now()
    qs = OutboxEvent.objects.filter(
        dispatched_at__isnull=True, next_attempt_at__lte=now
    ).order_by("created_at")

    delivered = failed = 0
    with transaction.atomic():
        locked = qs.select_for_update(
            skip_locked=connection.features.has_select_for_update_skip_locked
        )[:limit]
        rows = list(locked)
        # Publish the whole batch, then wait ONCE. A flush per row would put
        # a broker round-trip between every two messages of a sweep; a flush
        # per batch keeps the relay's throughput and still marks nothing
        # before the transport has reported on all of it.
        with track_delivery() as report:
            published = []
            for row in rows:
                event_id = _publish_row(row)
                if event_id is not None:
                    published.append((row, event_id))
            confirmed = _confirm_delivery(published, report) if published else []
        for row in confirmed:
            _mark_dispatched(row)
        delivered = len(confirmed)
        failed = len(rows) - delivered
    return delivered, failed
