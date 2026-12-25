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

import sys
import threading
import types

import pytest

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
def test_real_producer_timeout_leaves_the_row_unsent(kafka_bus):
    """librdkafka itself, against an address nothing listens on."""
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


@pytest.mark.django_db
def test_a_silent_partition_does_not_stop_the_pass_a_silent_cluster_does(kafka_bus):
    events = [_event("review.stuck"), _event("review.stuck"), _event("review.good")]
    rows = [_row(event) for event in events]
    kafka_bus._producer = FakeProducer({e.event_id: "hold" for e in events})
    kafka_bus._producer.reachable = False
    assert relay.dispatch_pending() == (0, 1)

    kafka_bus._producer = FakeProducer({e.event_id: "hold" for e in events[:2]})
    OutboxEvent.objects.update(next_attempt_at=rows[0].created_at)
    assert relay.dispatch_pending() == (1, 2)
    assert [r.attempts for r in OutboxEvent.objects.order_by("pk")] == [2, 1, 0]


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
