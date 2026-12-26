"""Kafka: nothing is called delivered or parked without its own delivery report.

Two paths trusted a drained producer queue (or less) as proof of delivery:

- the outbox relay marked ``dispatched_at`` when ``flush()`` returned 0, and
  librdkafka removes a message whose delivery FAILED for good from its queue
  exactly as it removes a delivered one;
- the consumer committed the source offset as soon as its DLQ copy had been
  handed to the producer, before any broker had acknowledged it.

Both are driven here through the real ``KafkaBus`` with a librdkafka-shaped
fake producer whose delivery reports are scripted per message.
"""
from __future__ import annotations

import logging
import re
import sys
import threading
import time
import types

import pytest
from django.utils import timezone

from stapel_core.bus.backends.kafka import (
    CONFIRM_SLICES,
    PUBLISH_PROBE_TIMEOUT,
)
from stapel_core.bus.base import BusBackend
from stapel_core.bus.delivery import (
    DELIVERED,
    FAILED,
    PENDING,
    UNTRACKED,
    track_delivery,
)
from stapel_core.bus.event import Event
from stapel_core.django.outbox import relay
from stapel_core.django.outbox.models import OutboxEvent

TIMED_OUT = "KafkaError{code=_MSG_TIMED_OUT,val=-192,str=\"Local: Message timed out\"}"
ACL_DENIED = "KafkaError{code=TOPIC_AUTHORIZATION_FAILED,val=29}"


class _Msg:
    def __init__(self, topic: str, key: bytes):
        self._topic = topic
        self.key = key

    def topic(self):
        return self._topic

    def offset(self):
        return 0


class FakeProducer:
    """produce() queues with its callback; flush() serves the reports.

    *script* maps a message key (an event id) to the error its delivery
    report carries, or to ``"hold"`` for a message that never gets a report
    (the queue still holds it when the flush times out). Every report served
    leaves the queue, whatever it said — librdkafka's behaviour.
    """

    def __init__(self, script: dict | None = None, *, fail_times: int | None = None):
        self.script = dict(script or {})
        self.fail_times = fail_times
        self.queue: list[tuple[_Msg, object]] = []
        self.reports: list[tuple[str, str | None]] = []
        self.flushes = 0
        self.reachable = True

    def produce(self, topic, key=None, value=None, callback=None):
        self.queue.append((_Msg(topic, key), callback))

    def poll(self, timeout=0):
        return 0

    def list_topics(self, timeout=None):
        return types.SimpleNamespace(brokers={1: "b"} if self.reachable else {})

    def _error_for(self, key: str):
        if self.fail_times is not None:
            if self.fail_times > 0:
                self.fail_times -= 1
                return TIMED_OUT
            return None
        return self.script.get(key)

    def flush(self, timeout=None):
        self.flushes += 1
        held = []
        for msg, callback in self.queue:
            error = self._error_for(msg.key.decode())
            if error == "hold":
                held.append((msg, callback))
                continue
            self.reports.append((msg.topic(), error))
            callback(error, msg)
        self.queue = held
        return len(held)


def _event(name="review.event") -> Event:
    return Event(event_type=name, service="review", payload={})


@pytest.fixture
def kafka_bus(settings, monkeypatch):
    from stapel_core.bus import router
    from stapel_core.bus.backends.kafka import KafkaBus

    bus = KafkaBus()
    monkeypatch.setattr(router, "_bus", bus)
    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "bus"}
    settings.STAPEL_BUS_FLUSH_TIMEOUT = 0.3
    return bus


def _row(event: Event) -> OutboxEvent:
    return OutboxEvent.objects.create(topic=event.event_type, event_json=event.to_json())


# ---------------------------------------------------------------------------
# The outcome scope itself
# ---------------------------------------------------------------------------


def test_report_states():
    with track_delivery() as report:
        ok = report.expect("a")
        bad = report.expect("b")
        report.expect("c")
        ok(None)
        bad("boom")
        bad(None)  # a resolver answers once
    assert report.outcome("a") == (DELIVERED, "")
    assert report.outcome("b") == (FAILED, "boom")
    assert report.outcome("c") == (PENDING, "")
    assert report.outcome("d") == (UNTRACKED, "")


def test_publish_outside_a_scope_registers_nothing(kafka_bus):
    kafka_bus._producer = FakeProducer()
    kafka_bus.publish("t", _event())
    assert kafka_bus.flush(1.0) == 0  # nothing tracked, nothing kept


# ---------------------------------------------------------------------------
# F2 — the outbox relay
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("error", [TIMED_OUT, ACL_DENIED])
def test_failed_report_with_an_empty_queue_leaves_the_row_unsent(kafka_bus, error):
    event = _event()
    kafka_bus._producer = FakeProducer({event.event_id: error})
    row = _row(event)

    assert relay.dispatch_one(row.pk) is False

    row.refresh_from_db()
    assert kafka_bus._producer.queue == []  # flush() said 0 ...
    assert row.dispatched_at is None  # ... and the row is still owed
    assert row.attempts == 1
    assert "DeliveryFailed" in row.last_error


@pytest.mark.django_db
def test_real_producer_timeout_leaves_the_row_unsent(kafka_bus, settings):
    """librdkafka itself, against an address nothing listens on."""
    # Far longer than the message timeout; the wait ends at the report.
    settings.STAPEL_BUS_FLUSH_TIMEOUT = 60
    confluent_kafka = pytest.importorskip("confluent_kafka")
    kafka_bus._producer = confluent_kafka.Producer({
        "bootstrap.servers": "127.0.0.1:1",
        "message.timeout.ms": 1000,
        "socket.timeout.ms": 1000,
        "log_level": 0,
    })
    row = _row(_event())

    assert relay.dispatch_one(row.pk) is False
    row.refresh_from_db()
    assert row.dispatched_at is None
    assert "DeliveryFailed" in row.last_error


@pytest.mark.django_db
def test_batch_confirms_only_the_delivered_event(kafka_bus):
    good, bad = _event("review.good"), _event("review.bad")
    kafka_bus._producer = FakeProducer({bad.event_id: TIMED_OUT})
    good_row, bad_row = _row(good), _row(bad)

    assert relay.dispatch_pending() == (1, 1)

    good_row.refresh_from_db()
    bad_row.refresh_from_db()
    assert good_row.dispatched_at is not None
    assert bad_row.dispatched_at is None and bad_row.attempts == 1


class WaitingProducer(FakeProducer):
    """flush() takes its whole timeout while a message is held, as librdkafka's,
    on a clock that only this wait moves."""

    def __init__(self, script, clock):
        super().__init__(script)
        self.clock = clock

    def flush(self, timeout=None):
        held = super().flush(timeout)
        if held:
            self.clock[0] += timeout
        return held


@pytest.mark.django_db
def test_a_silent_partition_costs_one_wait_per_pass(kafka_bus, settings, monkeypatch):
    from stapel_core.bus.backends import kafka as kafka_module

    clock = [1000.0]
    monkeypatch.setattr(
        kafka_module, "time", types.SimpleNamespace(monotonic=lambda: clock[0])
    )
    settings.STAPEL_BUS_FLUSH_TIMEOUT = 1
    stuck = [_event("review.stuck") for _ in range(3)]
    good = [_event("review.good") for _ in range(6)]
    for event in (stuck[0], *good[:3], stuck[1], *good[3:], stuck[2]):
        _row(event)
    kafka_bus._producer = WaitingProducer({e.event_id: "hold" for e in stuck}, clock)

    assert relay.dispatch_pending() == (6, 3)
    # One full wait, two of a tenth, and six rows that wait for nobody else:
    # one slice each, the shortest flush() call there is while others are held.
    assert clock[0] - 1000.0 == pytest.approx(1 + 0.1 + 0.1 + 6 * CONFIRM_SLICES[0])
    assert set(
        OutboxEvent.objects.filter(dispatched_at=None).values_list("topic", flat=True)
    ) == {"review.stuck"}


@pytest.mark.django_db
def test_a_silent_cluster_ends_the_pass_and_queues_no_more_copies(kafka_bus):
    events = [_event("review.a"), _event("review.b")]
    for event in events:
        _row(event)
    producer = kafka_bus._producer = FakeProducer({e.event_id: "hold" for e in events})
    producer.reachable = False
    for _ in range(3):
        assert relay.dispatch_pending() == (0, 1)
    assert [r.attempts for r in OutboxEvent.objects.order_by("pk")] == [3, 0]
    assert len(producer.queue) == 1

    producer.reachable = True
    producer.script.clear()
    assert relay.dispatch_pending() == (2, 0)


@pytest.fixture
def closed_kafka(monkeypatch):
    """A real librdkafka producer; nothing listens at its address."""
    pytest.importorskip("confluent_kafka")
    from .nats_wire import free_port

    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", f"127.0.0.1:{free_port()}")
    from stapel_core.bus.backends.kafka import KafkaBus

    bus = KafkaBus()
    yield bus
    # A producer with a message queued is never released: it goes on connecting
    # to its port, which a later test may be listening on.
    if bus._producer is not None:
        bus._producer.purge()
        bus.flush(5)
        assert bus._queued == {}
        bus._producer = None


def _record_waits(bus, monkeypatch) -> dict:
    """What a real bus is asked to wait for, and for how long at most."""
    asked = {"confirm": [], "unacknowledged": [], "cluster": []}
    confirm, unacknowledged = bus.confirm, bus.unacknowledged
    reachable = bus._brokers_reachable

    def record_confirm(event_id, report, timeout):
        asked["confirm"].append(timeout)
        return confirm(event_id, report, timeout)

    def record_unacknowledged(timeout):
        asked["unacknowledged"].append(timeout)
        return unacknowledged(timeout)

    def record_reachable(client, timeout):
        asked["cluster"].append(timeout)
        return reachable(client, timeout)

    monkeypatch.setattr(bus, "confirm", record_confirm)
    monkeypatch.setattr(bus, "unacknowledged", record_unacknowledged)
    monkeypatch.setattr(bus, "_brokers_reachable", record_reachable)
    return asked


class _Accepting(BusBackend):
    def __init__(self):
        self.sent = []

    def publish(self, topic, event):
        self.sent.append(topic)

    def consume(self, *args, **kwargs):
        raise NotImplementedError


@pytest.mark.django_db
def test_rows_of_another_broker_do_not_wait_for_a_closed_kafka(
    closed_kafka, settings, monkeypatch
):
    from stapel_core.bus import router
    from stapel_core.bus.backends.routing import RoutingBus

    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "bus"}
    settings.STAPEL_BUS_FLUSH_TIMEOUT = 1
    settings.STAPEL_BUS_ROUTES = {"task.": "x.Kafka", "": "x.Other"}
    bus, other = RoutingBus(), _Accepting()
    bus._backends = {"x.Kafka": closed_kafka, "x.Other": other}
    monkeypatch.setattr(router, "_bus", bus)
    _row(_event("task.a"))
    for _ in range(4):
        _row(_event("n.x"))

    asked = _record_waits(closed_kafka, monkeypatch)
    assert relay.dispatch_pending() == (4, 1)
    # The wait for the report and the question to the cluster, once each.
    assert asked == {
        "confirm": [1], "unacknowledged": [], "cluster": [PUBLISH_PROBE_TIMEOUT]
    }
    assert other.sent == ["n.x"] * 4
    assert relay.dispatch_pending() == (0, 1)


@pytest.mark.django_db
def test_in_process_rows_behind_a_closed_task_broker_add_no_wait(
    closed_kafka, settings, monkeypatch
):
    from stapel_core.bus import router

    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "inprocess", "TASK_DISPATCH": "bus"}
    settings.STAPEL_BUS_FLUSH_TIMEOUT = 1
    monkeypatch.setattr(router, "_bus", closed_kafka)
    _row(_event("task.a"))
    for _ in range(3):
        _row(_event("listing.saved"))
    asked = _record_waits(closed_kafka, monkeypatch)
    # The task is still queued, so none of them is marked.
    assert relay.dispatch_pending() == (0, 4)
    assert asked == {
        "confirm": [1], "unacknowledged": [0, 0, 0],
        "cluster": [PUBLISH_PROBE_TIMEOUT],
    }


class QueueingProducer(FakeProducer):
    """While *down*, every message stays in the queue."""

    down = True

    def _error_for(self, key):
        return "hold" if self.down else None


@pytest.fixture
def publishing_handler(kafka_bus, settings):
    """An in-process subscriber that publishes on Kafka without the outbox."""
    from stapel_core.bus import get_bus
    from stapel_core.comm.registry import action_registry
    from stapel_core.notifications import request_notification

    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "inprocess"}
    kafka_bus._producer = QueueingProducer()
    calls = []

    def notify(event):
        calls.append(event.event_id)
        assert request_notification(notification_type="x", user_id="1") in (True, False)

    def direct(event):
        calls.append(event.event_id)
        get_bus().publish("review.direct", _event("review.direct"))

    def threaded(event):
        thread = threading.Thread(target=direct, args=(event,))
        thread.start()
        thread.join()

    action_registry.subscribe("review.threaded", threaded)
    action_registry.subscribe("review.notify", notify)
    action_registry.subscribe("review.direct", direct)
    yield calls
    for name in ("review.notify", "review.direct", "review.threaded"):
        action_registry._subscribers.pop(name)


def _due_again() -> None:
    OutboxEvent.objects.update(next_attempt_at=timezone.now())


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["review.notify", "review.direct", "review.threaded"])
@pytest.mark.parametrize("first_chance", [True, False])
def test_an_in_process_row_waits_for_what_its_handler_published(
    kafka_bus, publishing_handler, name, first_chance
):
    row = _row(_event(name))
    if first_chance:
        assert relay.dispatch_one(row.pk) is False
    else:
        assert relay.dispatch_pending() == (0, 1)
    row.refresh_from_db()
    assert row.dispatched_at is None and row.attempts == 1

    _due_again()
    kafka_bus._producer.down = False
    assert relay.dispatch_pending() == (1, 0)
    assert len(publishing_handler) == 2  # the handler ran, and published, again
    assert relay.dispatch_pending() == (0, 0)
    assert len(publishing_handler) == 2


@pytest.mark.django_db
def test_an_in_process_row_is_marked_once_its_handlers_message_is_confirmed(
    kafka_bus, publishing_handler
):
    kafka_bus._producer.down = False
    row = _row(_event("review.notify"))
    assert relay.dispatch_pending() == (1, 0)
    row.refresh_from_db()
    assert row.dispatched_at is not None and row.attempts == 0
    assert len(publishing_handler) == len(kafka_bus._producer.reports) == 1


@pytest.mark.django_db
def test_an_in_process_row_is_marked_only_when_nothing_is_queued(
    kafka_bus, publishing_handler
):
    """Whoever published it: the relay cannot tell what a handler caused."""
    kafka_bus.publish("review.other", _event("review.other"))
    _row(_event("review.unheard"))
    assert relay.dispatch_pending() == (0, 1)
    _due_again()
    kafka_bus._producer.down = False
    assert relay.dispatch_pending() == (1, 0)


@pytest.mark.django_db
def test_in_process_rows_cost_one_full_wait_per_pass(kafka_bus, publishing_handler, settings):
    settings.STAPEL_BUS_FLUSH_TIMEOUT = 0.5
    waits = []
    real = kafka_bus._producer.flush

    def flush(timeout=None):
        waits.append(timeout)
        time.sleep(timeout)
        return real(timeout)

    kafka_bus._producer.flush = flush
    for _ in range(20):
        _row(_event("review.notify"))
    for _ in range(2):
        waits.clear()
        assert relay.dispatch_pending() == (0, 20)
        assert waits == [0.5] + [0] * 19
        _due_again()
    assert len(publishing_handler) == 40


@pytest.mark.django_db
def test_a_handlers_message_is_queued_while_the_cluster_is_silent(
    closed_kafka, publishing_handler, settings, monkeypatch
):
    """Only a second copy of a queued message is refused, not a new message."""
    from stapel_core.bus import router
    from stapel_core.bus.base import BrokerUnavailable

    settings.STAPEL_BUS_FLUSH_TIMEOUT = 0.3
    monkeypatch.setattr(router, "_bus", closed_kafka)
    closed_kafka._cluster_silent = True
    row = _row(_event("review.notify"))
    assert relay.dispatch_pending() == (0, 1)
    row.refresh_from_db()
    assert row.dispatched_at is None
    # Not len(producer): that also counts the client's own error events.
    assert list(closed_kafka._queued.values()) == [1]

    event = _event("review.own")
    closed_kafka.publish("a.topic", event)
    with pytest.raises(BrokerUnavailable):
        closed_kafka.publish("a.topic", event)
    closed_kafka.publish("b.topic", event)
    assert list(closed_kafka._queued.values()) == [1, 1, 1]

    # The client reports every message it held, once.
    reports = []
    monkeypatch.setattr(
        closed_kafka, "_delivery_callback", lambda err, msg: reports.append(msg.topic())
    )
    closed_kafka._producer.purge()
    closed_kafka.flush(5)
    assert len(reports) == 3 and reports.count("a.topic") == reports.count("b.topic") == 1
    assert closed_kafka._queued == {}


@pytest.mark.django_db
def test_a_reported_message_is_no_longer_counted_as_queued(kafka_bus):
    event = _event()
    producer = kafka_bus._producer = FakeProducer({event.event_id: "hold"})
    kafka_bus.publish("t", event)
    kafka_bus.publish("t", event)
    assert kafka_bus._queued == {("t", event.event_id): 2}
    producer.script[event.event_id] = TIMED_OUT
    kafka_bus.flush(0)
    assert kafka_bus._queued == {}

    def full(*args, **kwargs):
        raise BufferError("queue full")

    producer.produce = full
    with pytest.raises(BufferError):
        kafka_bus.publish("t", event)
    assert kafka_bus._queued == {}


@pytest.mark.django_db
def test_a_row_of_an_in_process_backend_waits_for_its_handlers_message(
    kafka_bus, settings, monkeypatch
):
    from stapel_core.bus import publish, router
    from stapel_core.bus.backends.memory import MemoryBus
    from stapel_core.bus.backends.routing import RoutingBus

    settings.STAPEL_BUS_ROUTES = {"task.": "x.Kafka", "": "x.Memory"}
    bus, memory = RoutingBus(), MemoryBus()
    bus._backends = {"x.Kafka": kafka_bus, "x.Memory": memory}
    monkeypatch.setattr(router, "_bus", bus)
    kafka_bus._producer = QueueingProducer()
    memory.subscribe("review.saved", lambda event: publish("task.a", _event("task.a")))
    _row(_event("review.saved"))
    assert relay.dispatch_pending() == (0, 1)
    _due_again()
    kafka_bus._producer.down = False
    assert relay.dispatch_pending() == (1, 0)


@pytest.mark.django_db
def test_a_backend_that_registers_nothing_is_flushed_for_its_handlers_message(
    settings, monkeypatch
):
    """A backend written against the abstract methods and flush() only."""
    from stapel_core.bus import router
    from stapel_core.comm.registry import action_registry

    class Queueing(_Accepting):
        def flush(self, timeout=5.0):
            return len(self.sent)

    bus = Queueing()
    monkeypatch.setattr(router, "_bus", bus)
    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "inprocess"}
    action_registry.subscribe("review.saved", lambda event: bus.publish("t", _event("t")))
    try:
        _row(_event("review.saved"))
        assert relay.dispatch_pending() == (0, 1)
    finally:
        action_registry._subscribers.pop("review.saved")


@pytest.mark.django_db
def test_a_report_still_owed_after_the_timeout_leaves_the_row_unsent(kafka_bus):
    event = _event()
    kafka_bus._producer = FakeProducer({event.event_id: "hold"})
    row = _row(event)

    assert relay.dispatch_one(row.pk) is False
    row.refresh_from_db()
    assert row.dispatched_at is None
    assert "DeliveryNotConfirmed" in row.last_error


@pytest.mark.django_db
def test_a_restarted_producer_does_not_confirm_what_the_old_one_held(kafka_bus, monkeypatch):
    """The old producer is gone with its queue; the new one has nothing
    queued and flushes to 0. That 0 is about the new producer."""
    event = _event()
    old = FakeProducer({event.event_id: "hold"})
    kafka_bus._producer = old
    fresh = FakeProducer()

    def flush_after_restart(timeout=None):
        kafka_bus._producer = fresh
        return fresh.flush(timeout)

    monkeypatch.setattr(kafka_bus, "flush", flush_after_restart)
    row = _row(event)

    assert relay.dispatch_one(row.pk) is False
    row.refresh_from_db()
    assert row.dispatched_at is None


@pytest.mark.django_db
def test_a_delivered_event_is_still_marked_dispatched(kafka_bus):
    event = _event()
    kafka_bus._producer = FakeProducer()
    row = _row(event)

    assert relay.dispatch_one(row.pk) is True
    row.refresh_from_db()
    assert row.dispatched_at is not None


@pytest.mark.django_db
def test_the_retry_delivers_what_the_first_attempt_lost(kafka_bus):
    event = _event()
    kafka_bus._producer = FakeProducer(fail_times=1)
    row = _row(event)
    assert relay.dispatch_one(row.pk) is False
    OutboxEvent.objects.filter(pk=row.pk).update(next_attempt_at=row.created_at)
    assert relay.dispatch_pending() == (1, 0)


# ---------------------------------------------------------------------------
# F3 — DLQ parking
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("error", [TIMED_OUT, "hold"])
def test_dlq_without_a_good_report_is_not_parked(kafka_bus, error):
    event = _event()
    kafka_bus._producer = FakeProducer({event.event_id: error})
    assert kafka_bus._send_to_dlq("a.topic", event) is False


def test_dlq_waits_for_the_report_before_answering(kafka_bus):
    event = _event()
    kafka_bus._producer = FakeProducer()
    assert kafka_bus._send_to_dlq("a.topic", event) is True
    assert kafka_bus._producer.flushes == 1
    assert kafka_bus._producer.reports == [("a.topic.dlq", None)]


def test_undecodable_dlq_without_a_good_report_is_not_parked(kafka_bus):
    kafka_bus._producer = FakeProducer(fail_times=1)
    assert kafka_bus._send_raw_to_dlq("a.topic", b"not an event") is False
    assert kafka_bus._send_raw_to_dlq("a.topic", b"not an event") is True


class _KMsg:
    def __init__(self, value: bytes, offset: int, partition: int = 0):
        self._value = value
        self._offset = offset
        self._partition = partition

    def error(self):
        return None

    def value(self):
        return self._value

    def topic(self):
        return "a.topic"

    def partition(self):
        return self._partition

    def offset(self):
        return self._offset


class _TopicPartition:
    def __init__(self, topic, partition, offset):
        self.topic, self.partition, self.offset = topic, partition, offset


class FakeConsumer:
    """One partition with a fetch position: poll() serves the next offset,
    seek() moves the position, commit() records. Stops once the log is
    committed through its end, or after a poll budget."""

    log: list[_KMsg] = []
    journal: list = []
    running: threading.Event

    def __init__(self, config):
        self.position = 0
        self.polls = 0

    def subscribe(self, topics, **callbacks):
        callbacks["on_assign"](self, [object()])

    def assignment(self):
        return [object()]

    def poll(self, timeout=None):
        self.polls += 1
        committed = [e[1] for e in FakeConsumer.journal if e[0] == "commit"]
        if (committed and committed[-1] == len(self.log) - 1) or self.polls > 50:
            FakeConsumer.running.clear()
            return None
        if self.position >= len(self.log):
            return None
        msg = self.log[self.position]
        self.position += 1
        return msg

    def seek(self, tp):
        FakeConsumer.journal.append(("seek", tp.offset))
        self.position = tp.offset

    def commit(self, msg):
        FakeConsumer.journal.append(("commit", msg.offset()))

    def close(self):
        pass


@pytest.fixture
def consume_loop(monkeypatch):
    from stapel_core.bus.backends import kafka as kafka_module

    class FakeKafkaError:
        _PARTITION_EOF = object()
        UNKNOWN_TOPIC_OR_PART = object()

    package = types.ModuleType("confluent_kafka")
    package.Consumer = FakeConsumer
    package.KafkaError = FakeKafkaError
    package.TopicPartition = _TopicPartition
    monkeypatch.setitem(sys.modules, "confluent_kafka", package)
    monkeypatch.setattr(kafka_module.KafkaBus, "_provision_topics", lambda self, topics: None)
    monkeypatch.setattr(kafka_module.signal, "signal", lambda *a, **kw: None)
    monkeypatch.setattr(kafka_module.time, "sleep", lambda seconds: None)

    def run(log, handler, producer):
        running = threading.Event()
        running.set()
        FakeConsumer.running = running
        FakeConsumer.log = log
        FakeConsumer.journal = []
        monkeypatch.setattr(threading, "Event", lambda: running)
        bus = kafka_module.KafkaBus()
        bus._producer = producer
        real_flush = producer.flush

        def flush(timeout=None):
            seen = len(producer.reports)
            remaining = real_flush(timeout)
            for _topic, error in producer.reports[seen:]:
                FakeConsumer.journal.append(("dlq", error is None))
            return remaining

        producer.flush = flush
        bus.consume(["a.topic"], "group", handler, poll_timeout=0)
        return FakeConsumer.journal

    return run


def _assert_never_skipped(journal, poison_offset):
    """No commit at or past *poison_offset* before its DLQ copy was confirmed."""
    confirmed = False
    for entry in journal:
        if entry == ("dlq", True):
            confirmed = True
        if entry[0] == "commit" and entry[1] >= poison_offset:
            assert confirmed, journal
            return
    raise AssertionError(f"offset {poison_offset} never committed: {journal}")


def test_unavailable_dlq_holds_the_partition_at_the_poison_offset(consume_loop):
    poison = _event("review.poison")
    log = [_KMsg(poison.to_bytes(), 0), _KMsg(_event("review.ok").to_bytes(), 1)]
    calls: list[str] = []

    def handler(event):
        calls.append(event.event_type)
        if event.event_type == "review.poison":
            raise RuntimeError("handler keeps failing")

    journal = consume_loop(log, handler, FakeProducer(fail_times=2))

    _assert_never_skipped(journal, 0)
    assert [e for e in journal if e[0] == "commit"] == [("commit", 0), ("commit", 1)]
    assert ("seek", 0) in journal
    # The ladder ran once; the redelivery only retried the parking.
    assert calls.count("review.poison") == 4


def test_outstanding_parking_is_a_gauge_that_returns_to_zero(consume_loop, monkeypatch):
    from stapel_core.observability import metrics

    gauges: list = []
    monkeypatch.setattr(
        metrics, "gauge",
        lambda name, value, labels=None, **kw: gauges.append((name, value, labels)),
    )

    def handler(event):
        raise RuntimeError("handler keeps failing")

    consume_loop([_KMsg(_event().to_bytes(), 0)], handler, FakeProducer(fail_times=2))

    parking = [(v, labels) for name, v, labels in gauges if name == "bus_dlq_parking_outstanding"]
    assert [v for v, _ in parking] == [1, 1, 0]
    assert {labels["topic"] for _, labels in parking} == {"a.topic"}


def test_unavailable_dlq_holds_an_undecodable_offset(consume_loop):
    log = [_KMsg(b"\xff not an event", 0), _KMsg(_event("review.ok").to_bytes(), 1)]
    journal = consume_loop(log, lambda event: None, FakeProducer(fail_times=1))

    _assert_never_skipped(journal, 0)
    assert [e for e in journal if e[0] == "commit"] == [("commit", 0), ("commit", 1)]


def test_the_parking_retry_delay_stays_out_of_the_grouped_text(monkeypatch, caplog):
    """An alert store takes whole numbers out of the text; "8s" it would keep."""
    from types import SimpleNamespace

    from stapel_core.bus.backends import kafka

    monkeypatch.setattr(kafka, "time", SimpleNamespace(sleep=lambda seconds: None))
    bus = kafka.KafkaBus()
    consumer = SimpleNamespace(seek=lambda partition: None)
    message = SimpleNamespace(
        topic=lambda: "t.parked", partition=lambda: 0, offset=lambda: 7
    )
    with caplog.at_level(logging.ERROR, logger=kafka.logger.name):
        for _ in range(4):  # 2 s, 4 s, 8 s, 16 s
            bus._settle(consumer, message, ok=False)
    grouped = {
        re.sub(r"(?<![\w.])\d+(?![\w.])", "<int>", r.getMessage())
        for r in caplog.records
        if "could not be parked" in r.getMessage()
    }
    assert len(grouped) == 1
