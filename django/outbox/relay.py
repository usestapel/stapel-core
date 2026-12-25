"""Outbox delivery: first-chance dispatch after commit + retrying relay."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils import timezone

from .errors import describe_failure
from .models import OutboxEvent

logger = logging.getLogger(__name__)

MAX_BACKOFF_SECONDS = 300
#: Once a backend has let a row wait the whole flush timeout in a pass, its
#: later rows wait this share of it.
LATER_WAIT = 0.1
#: Rows looked at to find one that shows whether a broker answers.
PROBE_CANDIDATES = 10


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


def _mark_failed(row: OutboxEvent, exc: Exception, *, stays_due: bool = False) -> None:
    """Count the attempt; back off, or stay the first in line (*stays_due*)."""
    now = timezone.now()
    row.attempts += 1
    row.first_failed_at = row.first_failed_at or now
    row.last_error = describe_failure(exc, row.event_json)
    if _exhausted(row, now):
        row.parked_at = now
        row.next_attempt_at = None
    else:
        row.next_attempt_at = now if stays_due else now + _backoff(row.attempts)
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


def _send(row: OutboxEvent, timeout: float | None = None) -> Exception | None:
    """Publish the row's event and wait until its transport confirms it.

    Returns what went wrong, ``None`` for a confirmed delivery. Marks nothing.
    *timeout* bounds the wait for the confirmation (default: the bus flush
    timeout).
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
        return _unconfirmed(event, report, timeout)


def _unconfirmed(event, report, timeout: float | None) -> Exception | None:
    """Wait for the transport's delivery report before believing any of it.

    ``dispatched_at`` is the outbox's one claim about the outside world, and
    for an asynchronous producer ``deliver()`` returning is not evidence for
    it: librdkafka has accepted the message into a local queue and nothing
    has acknowledged anything. Marking the row there is how a message gets
    LOST rather than retried — the row says sent, so no later sweep touches
    it, and a process that exits before the queue drains takes it with it.

    So the mark waits for the backend that carries the event, and for no
    other, and then reads the event's OWN report. A drained queue is not a
    delivered one: a message whose delivery failed for good (message timeout,
    broker refusal) leaves librdkafka's queue too. Only a report without error
    confirms a row; a failed or missing report leaves it unsent, and the relay
    sends it again — at-least-once with an idempotent subscriber is the
    contract everywhere else in this file too.
    """
    from stapel_core.bus.delivery import DELIVERED, FAILED, UNTRACKED
    from stapel_core.bus.router import flush_timeout, get_bus
    from stapel_core.comm.actions import goes_by_bus

    if not goes_by_bus(event.event_type):  # the subscribers have run
        return None
    try:
        remaining = get_bus().backend_for(event.event_type).confirm(
            event.event_id, report, flush_timeout() if timeout is None else timeout
        )
    except Exception as exc:  # a transport that cannot even be asked
        return exc
    state, error = report.outcome(event.event_id)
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


def dispatch_one(pk) -> bool:
    """Deliver a single row (first-chance path from emit's on_commit)."""
    row = OutboxEvent.objects.filter(
        pk=pk, dispatched_at__isnull=True, parked_at__isnull=True
    ).first()
    if row is None:
        return True
    failure = _send(row)
    if failure is None:
        _mark_dispatched(row)
        return True
    _mark_failed(row, failure)
    return False


def _undelivered():
    return OutboxEvent.objects.filter(dispatched_at__isnull=True, parked_at__isnull=True)


def _due(now):
    return _undelivered().filter(next_attempt_at__lte=now).order_by("created_at", "pk")


def _lock_due(pk, now) -> OutboxEvent | None:
    """The row, locked, if it is still due and no other relay holds it."""
    from django.db import connection

    return _due(now).filter(pk=pk).select_for_update(
        skip_locked=connection.features.has_select_for_update_skip_locked
    ).first()


@dataclass(frozen=True)
class _Attempt:
    failure: Exception | None = None
    #: The backend whose broker cannot be reached, if that is the failure.
    unreachable: object = None


def _dispatch_due(pk, now, timeout: float | None = None) -> _Attempt | None:
    """Deliver one due row in a transaction of its own.

    ``None`` when another relay has the row or has dealt with it.
    """
    failure = unreachable = None
    committed = []
    try:
        with transaction.atomic():
            row = _lock_due(pk, now)
            if row is None:
                return None
            # Registered first, so it runs before a subscriber's callbacks.
            transaction.on_commit(lambda: committed.append(True))
            failure = _send(row, timeout)
            if failure is None:
                _mark_dispatched(row)
            else:
                unreachable = _unreachable_carrier(row.topic, failure)
                # The other rows of that broker are not tried in this pass.
                # With a backoff this one would be sent after them.
                _mark_failed(row, failure, stays_due=unreachable is not None)
    except Exception as exc:
        if committed:
            logger.exception("outbox row %s: an after-commit callback failed", pk)
            return _Attempt(failure, unreachable)
        # The transaction took the mark with it (a handler can break it on
        # PostgreSQL). The attempt happened, so it is counted: otherwise the
        # row would be due at every pass and never park.
        failure = failure or exc
        with transaction.atomic():
            row = _lock_due(pk, now)
            if row is not None:
                _mark_failed(row, failure, stays_due=unreachable is not None)
    return _Attempt(failure, unreachable)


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


def _of_carrier(rows, carrier):
    topics = rows.order_by().values_list("topic", flat=True).distinct()
    return rows.filter(topic__in=[t for t in topics if _carrier(t) is carrier])


def _back_off(pk) -> None:
    """Give a failed row that stayed due the backoff of its attempts."""
    row = _undelivered().filter(pk=pk).first()
    if row is not None:
        _undelivered().filter(pk=pk, attempts=row.attempts).update(
            next_attempt_at=timezone.now() + _backoff(row.attempts)
        )


def _probe(pk, carrier, now) -> tuple[bool, int, int]:
    """After a failure in doubt: is *carrier*'s broker away, or is it row *pk*?

    Sends the next due row of the same backend. If the broker takes it, the
    fault is the first row's own and that row backs off; if it fails the same
    way, both stay due in their order. Returns ``(away, delivered, failed)``.
    """
    failed = 0
    others = _of_carrier(_due(now), carrier).values_list("pk", flat=True)
    for other in list(others[:PROBE_CANDIDATES]):
        attempt = _dispatch_due(other, now)
        if attempt is None:
            continue
        if attempt.failure is None:
            _back_off(pk)
            return False, 1, failed
        failed += 1
        if attempt.unreachable is not None:
            return True, 0, failed
        # Refused for a reason of its own, which shows nothing: the next one.
    if not _of_carrier(_undelivered().exclude(pk=pk), carrier).exists():
        _back_off(pk)  # nothing waits behind it, so there is no order to keep
    return True, 0, failed


def dispatch_pending(limit: int = 100) -> tuple[int, int]:
    """Try up to *limit* due undispatched rows. Returns (delivered, failed).

    Each row is locked, published and marked in its own transaction, so a slow
    broker holds one row and not the batch. When a row fails because its broker
    cannot be reached, the other rows of that broker are left untouched for the
    next pass, which begins with the failed row again: the order is kept. Rows
    carried by another broker, or in-process, are still sent. A failure that can
    also be the event's own is checked with the next row of the same broker,
    which may be one more than *limit*.
    """
    from stapel_core.bus.router import flush_timeout

    now = timezone.now()
    delivered = failed = 0
    left: set[str] = set()
    waited: list = []  # backends that did not confirm a row in time
    while delivered + failed < limit:
        batch = _due(now).exclude(topic__in=left).values_list("pk", "topic")
        unreachable = None
        for pk, topic in list(batch[: limit - delivered - failed]):
            if delivered + failed >= limit:
                break
            carrier = _carrier(topic)
            short = any(carrier is backend for backend in waited)
            attempt = _dispatch_due(pk, now, flush_timeout() * LATER_WAIT if short else None)
            if attempt is None:
                continue
            if attempt.failure is None:
                delivered += 1
                continue
            failed += 1
            unreachable = attempt.unreachable
            if unreachable is not None:
                if unreachable.certainly_unavailable(attempt.failure):
                    break
                away, sent, refused = _probe(pk, unreachable, now)
                delivered, failed = delivered + sent, failed + refused
                if away:
                    break
                unreachable = None
            if isinstance(attempt.failure, DeliveryNotConfirmed) and not short:
                waited.append(carrier)
        if unreachable is None:
            break
        topics = _due(now).order_by().values_list("topic", flat=True).distinct()
        left |= {topic} | {t for t in topics if _carrier(t) is unreachable}
        logger.info(
            "outbox: %s cannot reach its broker, its rows wait for the next pass",
            type(unreachable).__name__,
        )
    return delivered, failed
