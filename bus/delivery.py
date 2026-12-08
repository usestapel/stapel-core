"""Per-message delivery outcomes for asynchronous producers.

``flush()`` answers "is anything still queued?", which is not the question a
caller that marks a message as sent is asking. librdkafka removes a message
from its queue when delivery FAILS for good (message timeout, broker refusal)
exactly as it does when delivery succeeds, so a flush that returns 0 says
"every report is in", never "every report was good". The outbox relay read
the first as the second and marked undelivered events dispatched.

So a caller that needs per-message truth opens a scope::

    with track_delivery() as report:
        bus.publish(topic, event)
        bus.flush()
    state, error = report.outcome(event.event_id)

An asynchronous backend registers each message it accepts in the active
scope (:func:`expect_delivery`) and resolves it from its delivery callback.
The outcome is:

- ``DELIVERED`` — the transport reported success for every copy;
- ``FAILED`` — the transport reported an error for at least one copy;
- ``PENDING`` — accepted, and no report has arrived (flush timed out, or the
  producer that held it is gone);
- ``UNTRACKED`` — the backend never registered it: a synchronous backend whose
  ``publish()`` returning IS the acknowledgement. Callers treat it as
  delivered only when ``flush()`` also reported nothing left behind.

The scope is a context variable, so concurrent publishers (threads, tasks)
never see each other's outcomes, and nothing accumulates when nobody asks.
"""
from __future__ import annotations

import contextvars
import threading
from contextlib import contextmanager
from typing import Callable, Iterator

DELIVERED = "delivered"
FAILED = "failed"
PENDING = "pending"
UNTRACKED = "untracked"

Resolver = Callable[["str | None"], None]


class DeliveryReport:
    """Outcomes of the messages published inside one :func:`track_delivery`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, int] = {}
        self._errors: dict[str, str] = {}
        self._delivered: set[str] = set()

    def expect(self, event_id: str) -> Resolver:
        """Register one message; return the callable that resolves it once."""
        with self._lock:
            self._pending[event_id] = self._pending.get(event_id, 0) + 1
        done = False

        def resolve(error: str | None = None) -> None:
            nonlocal done
            with self._lock:
                if done:
                    return
                done = True
                left = self._pending.get(event_id, 0) - 1
                if left > 0:
                    self._pending[event_id] = left
                else:
                    self._pending.pop(event_id, None)
                if error is None:
                    self._delivered.add(event_id)
                else:
                    self._errors.setdefault(event_id, error)

        return resolve

    def outcome(self, event_id: str) -> tuple[str, str]:
        """``(state, error)`` for *event_id*; *error* is empty unless FAILED."""
        with self._lock:
            if event_id in self._errors:
                return FAILED, self._errors[event_id]
            if self._pending.get(event_id):
                return PENDING, ""
            if event_id in self._delivered:
                return DELIVERED, ""
            return UNTRACKED, ""


_current: contextvars.ContextVar[DeliveryReport | None] = contextvars.ContextVar(
    "stapel_bus_delivery_report", default=None
)


@contextmanager
def track_delivery() -> Iterator[DeliveryReport]:
    """Collect per-message outcomes of everything published in the block."""
    report = DeliveryReport()
    token = _current.set(report)
    try:
        yield report
    finally:
        _current.reset(token)


def expect_delivery(event_id: str) -> Resolver | None:
    """For backends: register *event_id* in the active scope, if there is one."""
    report = _current.get()
    if report is None:
        return None
    return report.expect(event_id)


__all__ = [
    "DELIVERED",
    "FAILED",
    "PENDING",
    "UNTRACKED",
    "DeliveryReport",
    "track_delivery",
    "expect_delivery",
]
