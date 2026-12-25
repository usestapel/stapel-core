"""Relays next to each other on PostgreSQL: which rows are locked, and when."""
from __future__ import annotations

import threading

import pytest
from django.db import connection, connections, transaction

from stapel_core.bus.base import BusBackend
from stapel_core.bus.event import Event
from stapel_core.django.outbox import relay
from stapel_core.django.outbox.models import OutboxEvent

requires_postgres = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="needs a real Postgres"
)


class Bus(BusBackend):
    """Hands every publish to *on_publish*; keeps the ids it accepted."""

    def __init__(self, on_publish=lambda event: None) -> None:
        self.on_publish = on_publish
        self.accepted: list[str] = []
        self._lock = threading.Lock()

    def publish(self, topic, event):
        self.on_publish(event)
        with self._lock:
            self.accepted.append(event.event_id)

    def consume(self, *args, **kwargs):
        raise NotImplementedError


@pytest.fixture
def bus(settings, monkeypatch):
    from stapel_core.bus import router

    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "bus"}
    backend = Bus()
    monkeypatch.setattr(router, "_bus", backend)
    return backend


def _rows(count: int) -> list[int]:
    return [
        OutboxEvent.objects.create(
            topic="t", event_json=Event(event_type="t", service="s", payload={}).to_json()
        ).pk
        for _ in range(count)
    ]


def _in_thread(work):
    """Run *work* on a connection of its own; its result."""
    result = []

    def run():
        try:
            result.append(work())
        except Exception as exc:  # noqa: BLE001 - returned
            result.append(exc)
        finally:
            connections.close_all()

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(timeout=30)
    return result[0]


def _lockable() -> set[int]:
    with transaction.atomic():
        return set(
            OutboxEvent.objects.select_for_update(skip_locked=True)
            .values_list("pk", flat=True)
        )


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_only_the_row_being_published_is_locked(bus):
    pks = _rows(3)
    seen = []
    bus.on_publish = lambda event: seen.append(_in_thread(_lockable))

    assert relay.dispatch_pending() == (3, 0)
    assert seen == [set(pks) - {pk} for pk in pks]


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_a_second_relay_passes_over_the_row_and_takes_the_next(bus):
    pks = _rows(3)
    second = []

    def on_publish(event):
        if not second:
            second.append(None)
            second[0] = _in_thread(relay.dispatch_pending)

    bus.on_publish = on_publish
    assert relay.dispatch_pending() == (1, 0)
    assert second == [(2, 0)]
    assert len(bus.accepted) == len(set(bus.accepted)) == len(pks)


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_a_held_row_does_not_use_up_the_limit_of_a_second_relay(bus):
    _rows(2)
    second = []

    def on_publish(event):
        if not second:
            second.append(None)
            second[0] = _in_thread(lambda: relay.dispatch_pending(limit=1))

    bus.on_publish = on_publish
    assert relay.dispatch_pending(limit=1) == (1, 0)
    assert second == [(1, 0)]


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_relays_in_parallel_send_every_row_once(bus):
    _rows(200)
    start = threading.Barrier(4)
    results = []

    def run():
        try:
            start.wait(timeout=30)
            results.append(relay.dispatch_pending(limit=200))
        except Exception as exc:  # noqa: BLE001 - asserted below
            results.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not [r for r in results if isinstance(r, Exception)], results
    assert sum(sent for sent, _ in results) == 200
    assert len(bus.accepted) == len(set(bus.accepted)) == 200


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_a_handler_that_breaks_the_transaction_fails_its_row_only(settings):
    """PostgreSQL refuses every statement after an error until the rollback."""
    from stapel_core.comm.registry import action_registry

    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "inprocess"}

    def handler(event):
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM no_such_table")

    action_registry.subscribe("relay.broken", handler)
    try:
        bad = OutboxEvent.objects.create(
            topic="relay.broken",
            event_json=Event(event_type="relay.broken", service="s", payload={}).to_json(),
        )
        _rows(2)
        assert relay.dispatch_pending() == (2, 1)
    finally:
        action_registry._subscribers.pop("relay.broken")
    bad.refresh_from_db()
    assert bad.attempts == 1 and bad.dispatched_at is None
    assert "no_such_table" in bad.last_error  # the cause, not the aftermath
