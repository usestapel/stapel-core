"""Outbox delivery: first-chance dispatch after commit + retrying relay."""
from __future__ import annotations

import logging
from datetime import timedelta

from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils import timezone

from .errors import describe_failure
from .models import OutboxEvent

logger = logging.getLogger(__name__)

MAX_BACKOFF_SECONDS = 300


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(2 ** attempts, MAX_BACKOFF_SECONDS))


class DeliveryNotConfirmed(RuntimeError):
    """The transport still had the message when the flush timeout expired."""


class DeliveryFailed(RuntimeError):
    """The transport reported a delivery error for this message."""


def _exhausted(row: OutboxEvent, now) -> bool:
    from .retention import parking_policy

    try:
        after, min_attempts = parking_policy()
    except ImproperlyConfigured:
        # Reported by stapel_outbox.E001. A policy that cannot be read parks
        # nothing: the event stays on the retry ladder.
        return False
    return (
        after is not None
        and row.attempts >= min_attempts
        and now - row.first_failed_at >= after
    )


def _mark_failed(row: OutboxEvent, exc: Exception) -> None:
    now = timezone.now()
    row.attempts += 1
    row.first_failed_at = row.first_failed_at or now
    row.last_error = describe_failure(exc, row.event_json)
    if _exhausted(row, now):
        row.parked_at = now
        row.next_attempt_at = None
    else:
        row.next_attempt_at = now + _backoff(row.attempts)
    row.save(update_fields=[
        "attempts", "first_failed_at", "last_error", "next_attempt_at", "parked_at",
    ])
    if row.parked_at is None:
        logger.warning(
            "outbox delivery failed topic=%s attempts=%s: %s",
            row.topic, row.attempts, row.last_error,
        )
        return
    logger.error(
        "outbox row %s topic=%s parked after %s attempts since %s: %s. The "
        "event was NOT delivered; `manage.py redrive_outbox %s` retries it.",
        row.pk, row.topic, row.attempts, row.first_failed_at, row.last_error, row.pk,
    )
    # After commit: a sweep runs in one transaction, and a listener that
    # fails on the database must not take the batch with it.
    transaction.on_commit(lambda: _announce_parked(row))


def _announce_parked(row: OutboxEvent) -> None:
    from stapel_core.bus.dlq import record_parked
    from stapel_core.bus.event import Event

    try:
        event = Event.from_json(row.event_json)
    except Exception:  # noqa: BLE001 - an unreadable row is parked all the same
        event = None
    record_parked(row.topic, event, reason="outbox")


def _mark_dispatched(row: OutboxEvent) -> None:
    row.dispatched_at = timezone.now()
    row.last_error = ""
    row.save(update_fields=["dispatched_at", "last_error"])


def _send(row: OutboxEvent) -> Exception | None:
    """Publish the row's event and wait until the transport confirms it.

    Returns what went wrong, ``None`` for a confirmed delivery. Marks nothing.
    """
    from stapel_core.bus.delivery import track_delivery
    from stapel_core.bus.event import Event
    from stapel_core.comm.actions import deliver

    with track_delivery() as report:
        try:
            event = Event.from_json(row.event_json)
            deliver(event)
        except Exception as exc:
            return exc
        return _unconfirmed(event.event_id, report)


def _unconfirmed(event_id: str, report) -> Exception | None:
    """Wait for the transport's delivery report before believing any of it.

    ``dispatched_at`` is the outbox's one claim about the outside world, and
    for an asynchronous producer ``deliver()`` returning is not evidence for
    it: librdkafka has accepted the message into a local queue and nothing
    has acknowledged anything. Marking the row there is how a message gets
    LOST rather than retried — the row says sent, so no later sweep touches
    it, and a process that exits before the queue drains takes it with it.

    So the mark waits for ``bus.flush()``, which returns once the delivery
    reports are in — and then reads the event's OWN report. A drained queue is
    not a delivered one: a message whose delivery failed for good (message
    timeout, broker refusal) leaves librdkafka's queue too, so ``flush()``
    returns 0 for it. Only a report without error confirms a row; a failed
    or missing report leaves it unsent, and the relay sends it again —
    at-least-once with an idempotent subscriber is the contract everywhere
    else in this file too.
    """
    from stapel_core.bus import flush
    from stapel_core.bus.delivery import DELIVERED, FAILED, UNTRACKED

    try:
        remaining = flush()
    except Exception as exc:  # a transport that cannot even be asked
        return exc
    state, error = report.outcome(event_id)
    if state == DELIVERED or (state == UNTRACKED and not remaining):
        # UNTRACKED: a synchronous backend, whose publish() returning was
        # the acknowledgement.
        return None
    if state == FAILED:
        return DeliveryFailed(error)
    return DeliveryNotConfirmed(
        f"delivery not confirmed by the transport before the flush "
        f"timeout ({remaining} message(s) still queued); the row "
        f"stays unsent"
    )


def _mark(row: OutboxEvent, failure: Exception | None) -> None:
    if failure is None:
        _mark_dispatched(row)
    else:
        _mark_failed(row, failure)


def dispatch_one(pk) -> bool:
    """Deliver a single row (first-chance path from emit's on_commit)."""
    row = OutboxEvent.objects.filter(
        pk=pk, dispatched_at__isnull=True, parked_at__isnull=True
    ).first()
    if row is None:
        return True
    failure = _send(row)
    _mark(row, failure)
    return failure is None


def _due(now):
    return OutboxEvent.objects.filter(
        dispatched_at__isnull=True, parked_at__isnull=True, next_attempt_at__lte=now
    ).order_by("created_at")


def _lock_due(pk, now) -> OutboxEvent | None:
    """The row, locked, if it is still due and no other relay holds it."""
    from django.db import connection

    return _due(now).filter(pk=pk).select_for_update(
        skip_locked=connection.features.has_select_for_update_skip_locked
    ).first()


def _dispatch_due(pk, now) -> tuple[bool, Exception | None]:
    """Deliver one due row in a transaction of its own.

    Returns ``(attempted, failure)``; not attempted means that another relay
    has the row or has dealt with it.
    """
    failure = None
    try:
        with transaction.atomic():
            row = _lock_due(pk, now)
            if row is None:
                return False, None
            failure = _send(row)
            _mark(row, failure)
    except Exception as exc:
        # The transaction took the mark with it (a handler can break it on
        # PostgreSQL). The attempt happened, so it is counted: otherwise the
        # row would be due at every pass and never park.
        failure = failure or exc
        with transaction.atomic():
            row = _lock_due(pk, now)
            if row is None:  # marked already: an on_commit callback raised
                raise
            _mark_failed(row, failure)
    return True, failure


def _carrier(topic: str):
    """The bus backend that carries *topic*; ``None`` for in-process delivery."""
    from stapel_core.bus import get_bus
    from stapel_core.comm.actions import goes_by_bus

    if not goes_by_bus(topic):
        return None
    try:
        return get_bus().backend_for(topic)
    except Exception:  # noqa: BLE001 - no route: deliver() reports it per row
        return None


def _unreachable_carrier(topic: str, failure: Exception):
    """The backend of *topic* if *failure* says its broker is unreachable."""
    carrier = _carrier(topic)
    try:
        if carrier is not None and carrier.broker_unavailable(failure):
            return carrier
    except Exception:  # noqa: BLE001 - e.g. the client library is missing
        logger.debug("outbox: cannot classify a failed delivery", exc_info=True)
    return None


def dispatch_pending(limit: int = 100) -> tuple[int, int]:
    """Try up to *limit* due undispatched rows. Returns (delivered, failed).

    Each row is locked, published and marked in its own transaction, so a slow
    broker holds one row and not the batch. When a row fails because its broker
    cannot be reached, the other rows of that broker are left untouched for the
    next pass; rows carried by another broker, or in-process, are still sent.
    """
    now = timezone.now()
    delivered = failed = 0
    left: set[str] = set()
    while delivered + failed < limit:
        batch = _due(now).exclude(topic__in=left).values_list("pk", "topic")
        unreachable = None
        for pk, topic in list(batch[: limit - delivered - failed]):
            attempted, failure = _dispatch_due(pk, now)
            if not attempted:
                continue
            if failure is None:
                delivered += 1
                continue
            failed += 1
            unreachable = _unreachable_carrier(topic, failure)
            if unreachable is not None:
                break
        if unreachable is None:
            break
        topics = _due(now).order_by().values_list("topic", flat=True).distinct()
        left |= {topic} | {t for t in topics if _carrier(t) is unreachable}
        logger.info(
            "outbox: %s cannot reach its broker, its rows wait for the next pass",
            type(unreachable).__name__,
        )
    return delivered, failed
