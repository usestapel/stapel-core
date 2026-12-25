"""One relay pass: what it does with the other rows when one cannot be sent."""
from __future__ import annotations

import pytest
from django.db import connection, transaction

from stapel_core.bus.base import BusBackend
from stapel_core.bus.event import Event
from stapel_core.django.outbox import relay
from stapel_core.django.outbox.models import OutboxEvent


class Broker(BusBackend):
    """Synchronous; *down* fails every publish, *refuses* only some topics."""

    def __init__(self, *, down: bool = False, refuses=()) -> None:
        self.down = down
        self.refuses = set(refuses)
        self.sent: list[str] = []
        self.tried = 0
        self.savepoints: list[int] = []

    def publish(self, topic, event):
        self.tried += 1
        self.savepoints.append(len(connection.savepoint_ids))
        if self.down:
            raise TimeoutError("no answer")
        if topic in self.refuses:
            raise ValueError("message refused")
        self.sent.append(topic)

    def consume(self, *args, **kwargs):
        raise NotImplementedError

    def broker_unavailable(self, exc):
        return isinstance(exc, TimeoutError)


@pytest.fixture
def broker(settings, monkeypatch):
    from stapel_core.bus import router

    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "bus"}
    bus = Broker()
    monkeypatch.setattr(router, "_bus", bus)
    return bus


def _rows(*topics: str) -> list[OutboxEvent]:
    return [
        OutboxEvent.objects.create(
            topic=topic,
            event_json=Event(event_type=topic, service="s", payload={}).to_json(),
        )
        for topic in topics
    ]


def _attempts() -> list[int]:
    return list(OutboxEvent.objects.order_by("pk").values_list("attempts", flat=True))


@pytest.mark.django_db(transaction=True)
def test_an_unreachable_broker_costs_one_attempt_per_pass(broker):
    broker.down = True
    rows = _rows(*[f"t.{i % 4}" for i in range(12)])
    before = [r.next_attempt_at for r in rows]

    assert relay.dispatch_pending() == (0, 1)

    assert broker.tried == 1
    assert _attempts() == [1] + [0] * 11
    after = list(OutboxEvent.objects.order_by("pk"))
    assert [r.next_attempt_at for r in after][1:] == before[1:]  # still due
    assert after[0].next_attempt_at > before[0] and after[0].first_failed_at

    # The next pass goes on with the next row, and nothing is skipped for ever.
    assert relay.dispatch_pending() == (0, 1)
    assert _attempts()[:3] == [1, 1, 0]
    broker.down = False
    assert relay.dispatch_pending() == (10, 0)


@pytest.mark.django_db(transaction=True)
def test_a_refused_message_does_not_stop_the_pass(broker):
    broker.refuses = {"bad"}
    _rows("bad", "good", "bad", "good")
    assert relay.dispatch_pending() == (2, 2)
    assert _attempts() == [1, 0, 1, 0]


@pytest.mark.django_db(transaction=True)
def test_the_limit_counts_attempts(broker):
    _rows(*["t"] * 5)
    assert relay.dispatch_pending(limit=2) == (2, 0)
    assert relay.dispatch_pending(limit=100) == (3, 0)
    assert relay.dispatch_pending(limit=100) == (0, 0)


@pytest.fixture
def routed(settings, monkeypatch):
    from stapel_core.bus import router
    from stapel_core.bus.backends.routing import RoutingBus

    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "bus"}
    settings.STAPEL_BUS_ROUTES = {"a.": "x.A", "": "x.B"}
    bus = RoutingBus()
    bus._backends = {"x.A": Broker(down=True), "x.B": Broker()}
    monkeypatch.setattr(router, "_bus", bus)
    return bus


@pytest.mark.django_db(transaction=True)
def test_the_other_brokers_rows_are_sent_even_behind_a_full_batch(routed):
    """Rows of the unreachable broker do not fill the batch pass after pass."""
    _rows(*[f"a.{i % 3}" for i in range(8)], "b.1", "b.2")
    assert relay.dispatch_pending(limit=4) == (2, 1)
    assert routed._backends["x.B"].sent == ["b.1", "b.2"]
    assert routed._backends["x.A"].tried == 1


@pytest.mark.django_db(transaction=True)
def test_in_process_rows_are_sent_while_the_task_broker_is_away(broker, settings):
    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "inprocess", "TASK_DISPATCH": "bus"}
    broker.down = True
    _rows("task.a", "task.b", "listing.saved")
    assert relay.dispatch_pending(limit=2) == (1, 1)
    assert _attempts() == [1, 0, 0]


@pytest.mark.django_db(transaction=True)
def test_a_handler_timeout_is_not_a_broker_failure(broker, settings):
    from stapel_core.comm.registry import action_registry

    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "inprocess"}

    def handler(event):
        raise TimeoutError("a peer did not answer")

    action_registry.subscribe("relay.peer", handler)
    try:
        _rows("relay.peer", "relay.peer", "other")
        assert relay.dispatch_pending() == (1, 2)
    finally:
        action_registry._subscribers.pop("relay.peer")


@pytest.mark.django_db(transaction=True)
def test_a_lost_transaction_still_counts_the_attempt(broker, monkeypatch):
    """The mark is written again when the row's own transaction fails."""
    rows = _rows("t", "t")
    real = relay._mark
    calls = []

    def mark(row, failure):
        real(row, failure)
        calls.append(row.pk)
        if len(calls) == 1:
            transaction.set_rollback(True)
            raise RuntimeError("the transaction is lost")

    monkeypatch.setattr(relay, "_mark", mark)
    assert relay.dispatch_pending() == (1, 1)
    first = OutboxEvent.objects.get(pk=rows[0].pk)
    assert first.dispatched_at is None and first.attempts == 1
    assert "transaction is lost" in first.last_error
    assert first.next_attempt_at > rows[0].next_attempt_at


@pytest.mark.django_db(transaction=True)
def test_an_after_commit_error_does_not_mark_a_sent_row_failed(broker, monkeypatch):
    row, = _rows("t")
    real = relay._mark

    def boom():
        raise RuntimeError("callback")

    def mark(marked, failure):
        real(marked, failure)
        transaction.on_commit(boom)

    monkeypatch.setattr(relay, "_mark", mark)
    with pytest.raises(RuntimeError, match="callback"):
        relay.dispatch_pending()
    row.refresh_from_db()
    assert row.dispatched_at is not None and row.attempts == 0


@pytest.mark.django_db(transaction=True)
def test_a_missing_client_library_fails_rows_and_not_the_relay(settings, monkeypatch):
    import sys

    from stapel_core.bus import router
    from stapel_core.bus.backends.nats import NatsJetStreamBus

    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "bus"}
    monkeypatch.setattr(router, "_bus", NatsJetStreamBus())
    for name in ("nats", "nats.errors"):
        monkeypatch.setitem(sys.modules, name, None)
    _rows("t", "t")
    assert relay.dispatch_pending() == (0, 2)


def test_redis_errors_that_mean_no_broker():
    redis = pytest.importorskip("redis")
    from stapel_core.bus.backends.redis_streams import RedisStreamsBus

    bus = RedisStreamsBus()
    assert bus.broker_unavailable(redis.ConnectionError())
    assert bus.broker_unavailable(redis.TimeoutError())
    assert not bus.broker_unavailable(redis.ResponseError())
