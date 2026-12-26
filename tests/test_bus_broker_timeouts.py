"""NATS publishing waits a bounded time for a broker that does not answer.

The brokers here are real sockets and the client is the real nats-py: a port
nothing listens on, a listener that never answers, and a small server.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shutil
import socket
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from stapel_core.bus.event import Event

from .nats_wire import Listener, NatsServer, free_port

nats = pytest.importorskip("nats")

CONNECT, PUBLISH, RETRY = 0.6, 0.6, 1.0
#: What scheduling and closing may add on a busy machine.
MARGIN = 0.9
#: "At once": far below every timeout used here.
AT_ONCE = 0.2

NAMES = (
    "STAPEL_BUS_CONNECT_TIMEOUT",
    "STAPEL_BUS_PUBLISH_TIMEOUT",
    "STAPEL_BUS_CONNECT_RETRY_SECONDS",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in (*NAMES, "NATS_URL", "STAPEL_BUS_BACKEND"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def bus(settings):
    from stapel_core.bus.backends.nats import NatsJetStreamBus

    settings.STAPEL_BUS_CONNECT_TIMEOUT = CONNECT
    settings.STAPEL_BUS_PUBLISH_TIMEOUT = PUBLISH
    settings.STAPEL_BUS_CONNECT_RETRY_SECONDS = RETRY
    bus = NatsJetStreamBus()
    yield bus
    # The backend has no public close; a client left open keeps reconnecting.
    if bus._nc is not None:
        asyncio.run_coroutine_threadsafe(_closed(bus._nc), bus._loop).result(10)
    if bus._loop is not None:
        # Nothing can reconnect once the loop has stopped.
        bus._loop.call_soon_threadsafe(bus._loop.stop)
        deadline = time.monotonic() + 5
        while bus._loop.is_running() and time.monotonic() < deadline:
            time.sleep(0.005)
        assert not bus._loop.is_running()


async def _closed(client) -> None:
    """Close *client*, again if a reconnect in progress outlived the first try.

    ``close()`` cancels the reconnect; ``asyncio.wait_for`` of Python 3.11 can
    lose that cancellation, and ``close()`` itself can end in CancelledError or
    in the error of the lost socket.
    """
    while not client.is_closed:
        with contextlib.suppress(asyncio.CancelledError, OSError):
            await client.close()


def _event(**payload) -> Event:
    return Event(event_type="a.b", service="s", payload=payload)


def _publish(bus, event=None):
    """``(seconds, exception or None)`` of one publish."""
    started = time.monotonic()
    try:
        bus.publish("a.b", event or _event())
    except Exception as exc:  # noqa: BLE001 - the result under test
        return time.monotonic() - started, exc
    return time.monotonic() - started, None


@pytest.fixture(params=["closed port", "no answer"])
def unreachable(request, settings):
    if request.param == "closed port":
        settings.NATS_URL = f"nats://127.0.0.1:{free_port()}"
        yield
        return
    with Listener() as listener:
        settings.NATS_URL = listener.url
        yield


def test_the_first_publish_waits_for_the_connect_timeout_and_the_next_do_not(
    bus, unreachable
):
    took, error = _publish(bus)
    assert isinstance(error, TimeoutError)
    assert took < CONNECT + MARGIN

    results = [_publish(bus) for _ in range(20)]
    assert sum(seconds for seconds, _ in results) < AT_ONCE
    assert all(isinstance(e, ConnectionError) for _, e in results)


def test_one_publish_tries_again_after_the_window(bus, unreachable):
    _publish(bus)
    time.sleep(RETRY)
    took, error = _publish(bus)
    assert isinstance(error, TimeoutError)
    assert AT_ONCE < took < CONNECT + MARGIN
    assert _publish(bus)[0] < AT_ONCE


def test_the_connection_comes_back_by_itself(bus, settings):
    port = free_port()
    settings.NATS_URL = f"nats://127.0.0.1:{port}"
    assert _publish(bus)[1] is not None
    with NatsServer(port) as server:
        time.sleep(RETRY)
        event = _event(n=1)
        assert _publish(bus, event)[1] is None
        assert _publish(bus)[1] is None
        assert server.stored[0][:2] == ("stapel.evt.a.b", event.event_id)
        assert len(server.stored) == 2


def test_threads_wait_for_one_attempt_and_not_one_after_another(bus, unreachable):
    def all_at_once():
        results = []
        threads = [
            threading.Thread(target=lambda: results.append(_publish(bus)))
            for _ in range(8)
        ]
        started = time.monotonic()
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert all(error is not None for _, error in results) and len(results) == 8
        return time.monotonic() - started, sorted(seconds for seconds, _ in results)

    total, _ = all_at_once()
    assert total < CONNECT + MARGIN

    # Later attempts: one thread makes it, the others do not wait for it.
    time.sleep(RETRY)
    total, each = all_at_once()
    assert total < CONNECT + MARGIN
    assert each[-2] < AT_ONCE < each[-1]


def test_a_failed_connect_leaves_no_socket_open(bus, settings):
    with Listener() as listener:
        settings.NATS_URL = listener.url
        _publish(bus)
        assert listener.clients
        for client in listener.clients:
            client.settimeout(2)
            while client.recv(1024):  # b"" once the client closed its end
                pass


def test_a_window_of_zero_makes_every_publish_try(bus, settings):
    settings.STAPEL_BUS_CONNECT_RETRY_SECONDS = 0
    settings.NATS_URL = f"nats://127.0.0.1:{free_port()}"
    for _ in range(2):
        took, error = _publish(bus)
        assert isinstance(error, TimeoutError) and took > CONNECT - 0.1


def test_an_ack_that_does_not_come_ends_at_the_publish_timeout(bus, settings):
    with NatsServer(ack=False) as server:
        settings.NATS_URL = server.url
        event = _event()
        for _ in range(2):  # the caller sends the same event again
            took, error = _publish(bus, event)
            assert isinstance(error, TimeoutError)
            assert bus.broker_unavailable(error)
            assert took < PUBLISH + MARGIN
        # Both copies carry the id JetStream recognises a duplicate by.
        assert [msg_id for _, msg_id, _ in server.stored] == [event.event_id] * 2

        server.ack = True
        assert _publish(bus)[1] is None  # same connection, no window
        assert len(server.clients) == 1


def test_an_ack_within_the_timeout_is_a_success(bus, settings):
    with NatsServer(ack_delay=PUBLISH / 2) as server:
        settings.NATS_URL = server.url
        assert _publish(bus)[1] is None


def test_a_publish_timeout_above_the_clients_own_default_is_honoured(bus, settings):
    settings.STAPEL_BUS_PUBLISH_TIMEOUT = 8
    with NatsServer(ack_delay=5.5) as server:
        settings.NATS_URL = server.url
        assert _publish(bus)[1] is None


def test_an_unanswered_stream_request_does_not_fail_the_connect(bus, settings):
    with NatsServer(answer_stream_requests=False) as server:
        settings.NATS_URL = server.url
        assert _publish(bus)[1] is None
        assert _publish(bus)[0] < AT_ONCE


def test_a_message_the_client_refuses_is_not_a_broker_failure(bus, settings):
    with NatsServer() as server:
        settings.NATS_URL = server.url
        _, error = _publish(bus, _event(text="x" * 2_000_000))
        assert isinstance(error, nats.errors.MaxPayloadError)
        assert not bus.broker_unavailable(error)


def test_a_missing_client_library_is_reported_every_time(bus, monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "nats", None)
    for _ in range(2):
        assert isinstance(_publish(bus)[1], ImportError)


@pytest.mark.skipif(not shutil.which("nats-server"), reason="needs a nats-server binary")
def test_round_trip_through_a_real_server(bus, settings, tmp_path):
    port = free_port()
    settings.NATS_URL = f"nats://127.0.0.1:{port}"
    settings.STAPEL_BUS_CONNECT_TIMEOUT = 3
    assert _publish(bus)[1] is not None
    server = subprocess.Popen(
        ["nats-server", "-js", "-a", "127.0.0.1", "-p", str(port), "-sd", str(tmp_path)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(RETRY)
        event = _event()
        assert _publish(bus, event)[1] is None
        assert _publish(bus, event)[1] is None

        async def count():
            return (await bus._js.stream_info("stapel-events")).state.messages

        assert bus._run(count(), 5) == 1  # the copy was recognised
    finally:
        server.terminate()
        server.wait(10)


# ---------------------------------------------------------------------------
# The settings
# ---------------------------------------------------------------------------


def test_defaults_are_short():
    from stapel_core.bus._config import NatsBusConfig

    assert NatsBusConfig.connect_timeout() == 3
    assert NatsBusConfig.publish_timeout() == 3
    assert NatsBusConfig.connect_retry_seconds() == 5


def test_env_wins_over_the_setting_and_zero_is_a_value(monkeypatch, settings):
    from stapel_core.bus._config import NatsBusConfig

    settings.STAPEL_BUS_CONNECT_TIMEOUT = 7
    settings.STAPEL_BUS_CONNECT_RETRY_SECONDS = 0
    assert NatsBusConfig.connect_timeout() == 7
    assert NatsBusConfig.connect_retry_seconds() == 0
    monkeypatch.setenv("STAPEL_BUS_CONNECT_TIMEOUT", "30")
    monkeypatch.setenv("STAPEL_BUS_CONNECT_RETRY_SECONDS", "2.5")
    assert NatsBusConfig.connect_timeout() == 30
    assert NatsBusConfig.connect_retry_seconds() == 2.5


@pytest.mark.parametrize("name,default", list(zip(NAMES, (3, 3, 5))))
@pytest.mark.parametrize("value", ["soon", "-1", "nan", "inf", "3000000", True])
def test_an_unusable_value_warns_and_the_default_is_used(settings, name, default, value):
    from stapel_core.bus._config import seconds
    from stapel_core.bus.checks import check_timeouts

    assert check_timeouts() == []
    setattr(settings, name, value)
    assert seconds(name) == default
    found = check_timeouts()
    assert [(f.id, f.is_serious()) for f in found] == [("stapel_core.bus.W003", False)]
    assert name in found[0].msg


@pytest.mark.parametrize("name", NAMES[:2])
def test_a_timeout_of_zero_is_unusable(settings, name):
    from stapel_core.bus._config import rejected_seconds

    setattr(settings, name, 0)
    assert [(n, raw) for n, raw, _ in rejected_seconds()] == [(name, 0)]


# ---------------------------------------------------------------------------
# emit(): the save does not depend on the broker
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_a_save_keeps_its_event_and_returns_while_the_broker_is_away(settings, bus, monkeypatch):
    from django.utils import timezone

    from stapel_core.bus import router
    from stapel_core.comm import mutate_and_emit
    from stapel_core.django.outbox import relay
    from stapel_core.django.outbox.models import OutboxEvent

    port = free_port()
    settings.NATS_URL = f"nats://127.0.0.1:{port}"
    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "bus"}
    monkeypatch.setattr(router, "_bus", bus)

    took = []
    for n in range(3):
        started = time.monotonic()
        with mutate_and_emit() as emit:
            emit("a.b", {"n": n})
        took.append(time.monotonic() - started)
    assert took[0] < CONNECT + MARGIN and sum(took[1:]) < AT_ONCE

    rows = list(OutboxEvent.objects.order_by("pk"))
    assert [(r.attempts, r.dispatched_at, r.parked_at) for r in rows] == [(1, None, None)] * 3

    OutboxEvent.objects.update(next_attempt_at=timezone.now())
    with NatsServer(port) as server:
        time.sleep(RETRY)
        assert relay.dispatch_pending() == (3, 0)
        assert sorted(i for _, i, _ in server.stored) == sorted(
            Event.from_json(r.event_json).event_id for r in rows
        )
    assert not OutboxEvent.objects.filter(dispatched_at=None).exists()


def test_the_listener_really_is_a_black_hole():
    with Listener() as listener, socket.create_connection(("127.0.0.1", listener.port)) as c:
        c.settimeout(0.2)
        with pytest.raises(TimeoutError):
            c.recv(1)


# -- what an outage reports -------------------------------------------------


def _as_alert(record) -> str:
    """The text an alert store groups a log record by.

    Such a store files every WARNING+ record and takes whole numbers that stand
    alone out of the text; "4.9s" or "8s" stay and make a new issue.
    """
    return re.sub(r"(?<![\w.])\d+(?![\w.])", "<int>", record.getMessage())


@pytest.fixture
def clock(monkeypatch):
    """The clock of the retry window, moved by hand."""
    from stapel_core.bus.backends import nats as backend

    now = [1000.0]
    monkeypatch.setattr(backend, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


@pytest.mark.django_db(transaction=True)
def test_one_outage_is_one_alert_per_topic(bus, clock, settings, monkeypatch, caplog):
    from stapel_core.bus import router
    from stapel_core.django.outbox import relay
    from stapel_core.django.outbox.models import OutboxEvent

    settings.STAPEL_COMM = {"ACTION_TRANSPORT": "bus"}
    settings.STAPEL_BUS_CONNECT_TIMEOUT = 0.05
    settings.STAPEL_BUS_CONNECT_RETRY_SECONDS = 5
    settings.NATS_URL = f"nats://127.0.0.1:{free_port()}"
    monkeypatch.setattr(router, "_bus", bus)
    rows = [
        OutboxEvent.objects.create(
            topic=topic,
            event_json=Event(event_type=topic, service="s", payload={}).to_json(),
        )
        for topic in ("first.topic", "second.topic")
    ]

    # 24 passes of one second each cross the 5 s window several times.
    with caplog.at_level(logging.WARNING):
        for _ in range(24):
            for row in rows:  # the first chance of an event of each topic
                assert relay.dispatch_one(row.pk) is False
            assert relay.dispatch_pending()[0] == 0
            clock[0] += 1.0

    failures = [r for r in caplog.records if r.name == relay.logger.name]
    assert len(failures) >= 48
    for row in rows:
        assert len({_as_alert(r) for r in failures if f"={row.topic} " in r.getMessage()}) == 1
    # Operators still see when the next connection attempt is due.
    assert {r.broker_retry_in for r in failures} >= {5.0, 4.0, 1.0}
    assert len({_as_alert(r) for r in caplog.records}) <= 4  # and nothing else grows


def test_a_refusal_inside_the_window_reports_the_failed_connect(bus, clock, settings):
    settings.NATS_URL = f"nats://127.0.0.1:{free_port()}"
    settings.STAPEL_BUS_CONNECT_TIMEOUT = 0.05
    _, attempt = _publish(bus)
    clock[0] += 0.25
    _, refusal = _publish(bus)
    assert (type(refusal), str(refusal)) == (type(attempt), str(attempt))
    assert (attempt.retry_in, refusal.retry_in) == (RETRY, RETRY - 0.25)


def test_a_connect_refused_for_another_reason_names_it_and_no_time(
    bus, clock, monkeypatch
):
    async def refuse(self, *args, **kwargs):
        raise ValueError("not this client")

    monkeypatch.setattr(nats.aio.client.Client, "connect", refuse)
    _publish(bus)
    refusals = set()
    for _ in range(3):
        clock[0] += 0.25
        refusals.add(str(_publish(bus)[1]))
    assert refusals == {"no NATS connection; the last connect failed: ValueError"}
