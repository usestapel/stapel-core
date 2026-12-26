"""One relay pass: what it does with the other rows when one cannot be sent."""
from __future__ import annotations

import pytest
from django.db import connection, transaction
from django.utils import timezone

from stapel_core.bus.base import BrokerUnavailable, BusBackend
from stapel_core.bus.event import Event
from stapel_core.django.outbox import relay
from stapel_core.django.outbox.models import OutboxEvent


class Broker(BusBackend):
    """Synchronous; *down* fails every publish, *refuses* only some topics."""

    def __init__(self, *, down: bool = False, refuses=()) -> None:
        self.down = down
        self.refuses = set(refuses)
        self.error = BrokerUnavailable
        self.silent: set[str] = set()
        self.sent: list[str] = []
        self.tried = 0
        self.savepoints: list[int] = []

    def publish(self, topic, event):
        self.tried += 1
        self.savepoints.append(len(connection.savepoint_ids))
        if self.down:
            raise self.error("no answer")
        if topic in self.silent:
            raise TimeoutError("no answer")
        if topic in self.refuses:
            raise ValueError("message refused")
        self.sent.append(topic)

    def consume(self, *args, **kwargs):
        raise NotImplementedError

    def broker_unavailable(self, exc):
        return isinstance(exc, (TimeoutError, BrokerUnavailable))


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
    assert after[0].first_failed_at and after[0].next_attempt_at <= timezone.now()

    # The next pass begins with the same row, and after the outage all are sent.
    assert relay.dispatch_pending() == (0, 1)
    assert _attempts()[:3] == [2, 0, 0]
    broker.down = False
    assert relay.dispatch_pending() == (12, 0)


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
@pytest.mark.parametrize("limit", [1, 2, 3])
@pytest.mark.parametrize("error,tried", [(BrokerUnavailable, 1), (TimeoutError, 2)])
def test_rows_of_an_unreachable_broker_use_up_no_limit(routed, error, tried, limit):
    away, healthy = routed._backends["x.A"], routed._backends["x.B"]
    away.error = error
    _rows(*["a.x"] * 3, *["b.x"] * 5)
    left = 5
    while left:
        sent = min(limit, left)
        assert relay.dispatch_pending(limit=limit) == (sent, tried)
        left -= sent
    assert healthy.sent == ["b.x"] * 5
    passes = -(-5 // limit)
    assert _attempts() == [passes] * tried + [0] * (8 - tried)  # once per pass

    away.down = False
    assert relay.dispatch_pending() == (3, 0)


@pytest.mark.django_db(transaction=True)
def test_a_pass_looks_at_a_bounded_number_of_rows_held_elsewhere(broker, monkeypatch):
    pks = [row.pk for row in _rows(*["t"] * 12)]
    real, held, looked = relay._lock_due, set(pks[:4]), []

    def lock(pk, now):
        looked.append(pk)
        return None if pk in held else real(pk, now)

    monkeypatch.setattr(relay, "_lock_due", lock)
    assert relay.dispatch_pending(limit=1) == (1, 0)
    assert looked == pks[:5]

    held.update(pks)
    looked.clear()
    assert relay.dispatch_pending(limit=1) == (0, 0)
    assert len(looked) == relay.SCAN_FACTOR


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
    real = relay._mark_dispatched
    calls = []

    def mark(row):
        real(row)
        calls.append(row.pk)
        if len(calls) == 1:
            transaction.set_rollback(True)
            raise RuntimeError("the transaction is lost")

    monkeypatch.setattr(relay, "_mark_dispatched", mark)
    assert relay.dispatch_pending() == (1, 1)
    first = OutboxEvent.objects.get(pk=rows[0].pk)
    assert first.dispatched_at is None and first.attempts == 1
    assert "transaction is lost" in first.last_error
    assert first.next_attempt_at > rows[0].next_attempt_at


@pytest.mark.django_db(transaction=True)
def test_an_after_commit_error_fails_neither_its_row_nor_the_pass(
    broker, monkeypatch, caplog
):
    rows = _rows("t", "t", "t")
    real = broker.publish

    def boom():
        raise RuntimeError("callback")

    def publish(topic, event):
        real(topic, event)
        if broker.tried == 1:
            transaction.on_commit(boom)

    monkeypatch.setattr(broker, "publish", publish)
    assert relay.dispatch_pending() == (3, 0)
    assert broker.sent == ["t"] * len(rows)
    assert _attempts() == [0, 0, 0]
    assert not OutboxEvent.objects.filter(dispatched_at=None).exists()
    assert "after-commit callback failed" in caplog.text


@pytest.fixture
def numbered(broker, monkeypatch):
    """Rows 0..7 of one key; the order in which the broker takes them."""
    order = []
    real = broker.publish

    def publish(topic, event):
        real(topic, event)
        order.append(event.payload["n"])

    monkeypatch.setattr(broker, "publish", publish)
    return order


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("error,tried", [(BrokerUnavailable, 1), (TimeoutError, 2)])
@pytest.mark.parametrize("first_chance", [True, False])
def test_one_relay_keeps_the_order_through_an_outage(
    broker, numbered, first_chance, error, tried
):
    """Whether or not each event was tried once right after its commit."""
    from datetime import timedelta

    broker.down, broker.error = True, error
    for n in range(8):
        row = OutboxEvent.objects.create(topic="t", event_json=Event(
            event_type="t", service="s", payload={"n": n}, key="k").to_json())
        if first_chance:
            assert relay.dispatch_one(row.pk) is False
    # The backoff of the first attempts is over; the outage is not.
    OutboxEvent.objects.update(next_attempt_at=timezone.now() - timedelta(seconds=1))
    for _ in range(4):
        assert relay.dispatch_pending() == (0, tried)
    assert _attempts() == [4 * (n < tried) + first_chance for n in range(8)]
    broker.down = False
    assert relay.dispatch_pending() == (8, 0)
    assert numbered == list(range(8))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("limit", [100, 1])
def test_an_event_that_alone_times_out_holds_nothing_back(broker, limit):
    from datetime import timedelta

    broker.silent = {"bad"}
    bad, *_ = _rows("bad", *["good"] * 5)
    began = timezone.now()
    delivered, failed = relay.dispatch_pending(limit=limit)
    assert (delivered, failed) == ((5, 1) if limit == 100 else (1, 1))
    bad.refresh_from_db()
    assert bad.attempts == 1 and bad.next_attempt_at >= began + timedelta(seconds=2)
    for _ in range(4):
        relay.dispatch_pending(limit=limit)
    assert broker.sent == ["good"] * 5

    # Alone, it keeps backing off, and parks by the ordinary rule.
    OutboxEvent.objects.filter(pk=bad.pk).update(
        attempts=18, first_failed_at=timezone.now() - timedelta(days=8),
        next_attempt_at=timezone.now(),
    )
    assert relay.dispatch_pending() == (0, 1)
    assert relay.dispatch_pending() == (0, 0)
    OutboxEvent.objects.filter(pk=bad.pk).update(next_attempt_at=timezone.now())
    assert relay.dispatch_pending() == (0, 1)
    bad.refresh_from_db()
    assert bad.parked_at and bad.attempts == 20


@pytest.mark.django_db(transaction=True)
def test_the_row_tried_as_evidence_is_tried_once_per_pass(broker):
    broker.silent, broker.refuses = {"bad"}, {"refused"}
    _rows("bad", "refused", "good", "bad", "good")
    assert relay.dispatch_pending() == (2, 3)
    assert _attempts() == [1, 1, 0, 1, 0]
    assert broker.tried == 5

    OutboxEvent.objects.all().delete()
    broker.tried = 0
    _rows("bad", "bad", "good")
    assert relay.dispatch_pending() == (0, 2)
    assert _attempts() == [1, 1, 0] and broker.tried == 2


@pytest.mark.django_db(transaction=True)
def test_a_row_that_stays_first_still_parks(broker):
    from datetime import timedelta

    broker.down = True
    row, _ = _rows("t", "t")
    OutboxEvent.objects.filter(pk=row.pk).update(
        attempts=19, first_failed_at=timezone.now() - timedelta(days=7, minutes=1)
    )
    assert relay.dispatch_pending() == (0, 1)
    row.refresh_from_db()
    assert row.parked_at and row.attempts == 20
    assert relay.dispatch_pending() == (0, 1)
    assert _attempts() == [20, 1]


@pytest.mark.django_db(transaction=True)
def test_a_dead_broker_costs_one_write_per_pass(broker):
    from django.test.utils import CaptureQueriesContext

    broker.down = True
    _rows(*["t"] * 50)
    relay.dispatch_pending()
    with CaptureQueriesContext(connection) as queries:
        relay.dispatch_pending()
    writes = [q for q in queries if q["sql"].startswith("UPDATE")]
    assert len(writes) == 1 and len(queries) < 12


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
