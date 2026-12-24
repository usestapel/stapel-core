"""Where a consumer group that did not exist starts, and that it is said.

Redis Streams through fakeredis; NATS and Kafka through the real config types
and fakes of the client, so what the SERVER does with the declared position is
not covered here.
"""
from __future__ import annotations

import asyncio
import types

import pytest

from stapel_core.bus.event import Event
from stapel_core.bus.new_group import new_group_start

SETTING = "STAPEL_BUS_NEW_GROUP_START"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv(SETTING, raising=False)


def new_group_lines(caplog):
    return [r.getMessage() for r in caplog.records if "NEW consumer group" in r.getMessage()]


# -- the setting -------------------------------------------------------------


def test_default_setting_and_env(settings, monkeypatch):
    assert new_group_start() == "earliest"
    settings.STAPEL_BUS_NEW_GROUP_START = "Latest"
    assert new_group_start() == "latest"
    monkeypatch.setenv(SETTING, "earliest")
    assert new_group_start() == "earliest"


def test_an_unknown_value_is_refused_and_checked(monkeypatch):
    from stapel_core.bus.checks import check_new_group_start

    assert check_new_group_start() == []
    monkeypatch.setenv(SETTING, "newest")
    with pytest.raises(ValueError, match="newest"):
        new_group_start()
    assert [f.id for f in check_new_group_start()] == ["stapel_core.bus.E002"]


# -- Redis Streams -----------------------------------------------------------


@pytest.fixture
def redis_bus(monkeypatch):
    """``consume(group)`` runs until the stream has nothing more to deliver."""
    import fakeredis

    from stapel_core.bus.backends import redis_streams as backend

    client = fakeredis.FakeRedis(decode_responses=False)
    bus = backend.RedisStreamsBus()
    bus._client = client
    monkeypatch.setattr(backend.signal, "signal", lambda *a: None)

    class Drained(BaseException):
        pass

    real = client.xreadgroup

    def read(*args, **kwargs):
        response = real(*args, **kwargs)
        if not response:
            raise Drained
        return response

    monkeypatch.setattr(client, "xreadgroup", read)

    def consume(group, topics=("t",)):
        seen = []
        with pytest.raises(Drained):
            bus.consume(
                list(topics), group, lambda e: seen.append(e.payload["n"]), poll_timeout=0.001
            )
        return seen

    bus.run = consume
    return bus


def publish(bus, *numbers, topic="t"):
    for n in numbers:
        bus.publish(topic, Event(event_type=topic, service="s", payload={"n": n}))


def test_redis_a_renamed_group_replays_and_says_so(redis_bus, caplog):
    publish(redis_bus, 1, 2)
    assert redis_bus.run("old.actions") == [1, 2]
    caplog.clear()
    assert redis_bus.run("old.actions") == []
    assert new_group_lines(caplog) == []

    assert redis_bus.run("new.actions") == [1, 2]
    [line] = new_group_lines(caplog)
    assert "'new.actions'" in line and "start=earliest" in line
    assert "2 retained entries will be handled" in line


def test_redis_latest_starts_a_new_group_after_what_is_there(
    redis_bus, caplog, monkeypatch
):
    publish(redis_bus, 1, 2)
    assert redis_bus.run("old.actions") == [1, 2]
    monkeypatch.setenv(SETTING, "latest")
    assert redis_bus.run("new.actions") == []
    assert "2 retained entries are skipped" in new_group_lines(caplog)[-1]
    publish(redis_bus, 3)
    assert redis_bus.run("new.actions") == [3]
    # An existing group keeps its place whatever the setting says.
    assert redis_bus.run("old.actions") == [3]


# -- NATS --------------------------------------------------------------------


class FakeJS:
    def __init__(self, consumers=None):
        self.consumers = consumers or {}

    async def add_stream(self, **kwargs): ...

    async def consumer_info(self, stream, durable):
        from nats.js.errors import NotFoundError

        if durable not in self.consumers:
            raise NotFoundError()
        return types.SimpleNamespace(config=self.consumers[durable], num_pending=7)

    async def add_consumer(self, stream, config=None):
        """The server's rule: an update may not name another start position."""
        existing = self.consumers.get(config.durable_name)
        if existing is not None and existing.deliver_policy != config.deliver_policy:
            raise RuntimeError("deliver policy can not be updated")
        self.consumers[config.durable_name] = config

    async def pull_subscribe(self, subject, durable, stream, config):
        if durable not in self.consumers:
            self.consumers[durable] = config

        async def fetch(**kwargs):
            raise asyncio.CancelledError

        return types.SimpleNamespace(fetch=fetch)


def nats_consume(monkeypatch, js, topics):
    nats = pytest.importorskip("nats")
    from stapel_core.bus.backends.nats import NatsJetStreamBus

    async def connect(*args, **kwargs):
        return types.SimpleNamespace(jetstream=lambda: js, is_connected=True)

    monkeypatch.setattr(nats, "connect", connect)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(NatsJetStreamBus()._consume(topics, "svc.actions", None))


@pytest.mark.parametrize("value, policy", [(None, "all"), ("latest", "new")])
def test_nats_declares_the_start_of_a_new_durable(monkeypatch, caplog, value, policy):
    if value:
        monkeypatch.setenv(SETTING, value)
    js = FakeJS()
    nats_consume(monkeypatch, js, ["a"])
    assert js.consumers["svc_actions"].deliver_policy.value == policy
    assert len(new_group_lines(caplog)) == 1
    nats_consume(monkeypatch, js, ["a"])
    assert len(new_group_lines(caplog)) == 1


@pytest.mark.parametrize("first, then", [("latest", "earliest"), ("earliest", "latest")])
def test_nats_a_changed_setting_does_not_block_a_new_topic(monkeypatch, first, then):
    """Widening the subjects updates the durable; the update repeats the start
    the durable was created with, which the server insists on."""
    js = FakeJS()
    monkeypatch.setenv(SETTING, first)
    nats_consume(monkeypatch, js, ["a"])
    created_with = js.consumers["svc_actions"].deliver_policy
    monkeypatch.setenv(SETTING, then)
    nats_consume(monkeypatch, js, ["a", "b"])
    config = js.consumers["svc_actions"]
    assert config.deliver_policy == created_with
    assert len(config.filter_subjects) == 2


# -- Kafka -------------------------------------------------------------------


def test_kafka_reset_policy_follows_the_setting(monkeypatch):
    from stapel_core.bus._config import KafkaBusConfig

    assert KafkaBusConfig.consumer_config("g")["auto.offset.reset"] == "earliest"
    monkeypatch.setenv(SETTING, "latest")
    assert KafkaBusConfig.consumer_config("g")["auto.offset.reset"] == "latest"


class Part:
    def __init__(self, offset):
        self.topic, self.offset = "t", offset


class FakeKafka:
    def __init__(self, *offsets):
        self.offsets = offsets

    def committed(self, parts, timeout=None):
        return [Part(offset) for offset in self.offsets]

    def get_watermark_offsets(self, part, timeout=None):
        return 5, 9

    def subscribe(self, topics, on_assign, **callbacks):
        self.on_assign = on_assign


def test_kafka_names_a_group_without_committed_offsets(caplog):
    from stapel_core.bus.backends.kafka import KafkaBus

    parts = [Part(0), Part(0)]
    KafkaBus._announce_if_new(FakeKafka(-1001, 3), "g", parts, "earliest")
    assert new_group_lines(caplog) == []
    KafkaBus._announce_if_new(FakeKafka(-1001, -1001), "g", parts, "earliest")
    [line] = new_group_lines(caplog)
    assert "8 retained entries will be handled" in line
    # An idle topic has no offset at every start, and nothing to replay.
    caplog.clear()
    empty = FakeKafka(-1001)
    empty.get_watermark_offsets = lambda part, timeout=None: (9, 9)
    KafkaBus._announce_if_new(empty, "g", parts, "earliest")
    assert new_group_lines(caplog) == []
    # A client that cannot answer costs the line, not the consumer.
    KafkaBus._announce_if_new(object(), "g", parts, "earliest")


def test_kafka_asks_once_on_the_first_real_assignment():
    from stapel_core.bus.backends.kafka import KafkaBus

    asked, assigned = [], []
    consumer = FakeKafka()
    liveness = types.SimpleNamespace(on_assign=assigned.append, on_revoke=None)
    KafkaBus._subscribe(consumer, ["t"], liveness, on_first_assign=asked.append)
    for parts in ([], ["p"], ["p"]):
        consumer.on_assign(consumer, parts)
    assert asked == [["p"]] and assigned == [[], ["p"], ["p"]]
