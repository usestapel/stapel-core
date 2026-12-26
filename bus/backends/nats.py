"""
NATS JetStream bus backend — the recommended event transport.

Select via environment (or Django setting):

    STAPEL_BUS_BACKEND=nats

One durable stream (``STAPEL_NATS_STREAM``) captures every event subject
(``<STAPEL_NATS_EVENT_PREFIX>.>``); topics map to subjects, so adding a
topic needs no broker-side changes. Consumers are durable pull consumers
named after the consumer group — replicas of the same group share the
consumer and load-balance.

Delivery semantics mirror the Kafka backend:
- at-least-once: a message is ack'd only after the handler succeeded or
  the message was confirmed in the DLQ subject (``<subject>.dlq``)
- handler failures retry 3× with backoff, then DLQ
- undecodable (poison) messages go straight to the DLQ instead of
  wedging the consumer
- ``Nats-Msg-Id: event_id`` enables JetStream's server-side duplicate
  suppression on publish

A publish waits for a bounded time: ``STAPEL_BUS_CONNECT_TIMEOUT`` for the
first connection, ``STAPEL_BUS_PUBLISH_TIMEOUT`` for the ack. After a failed
connect, publishes fail at once for ``STAPEL_BUS_CONNECT_RETRY_SECONDS``; then
one of them tries again. A publish that timed out may have reached the stream,
so the caller sends the same event again and ``Nats-Msg-Id`` suppresses the
copy within the stream's duplicate window. Consumers wait for the broker
without a limit.

A durable consumer outlives the process that created it, so its
server-side config is reconciled against the declared one on every boot
(see ``reconcile_durable``) — otherwise a service that gains a topic goes
silently deaf on it.

Requires nats-py (``pip install 'stapel-core[nats]'``).
"""
from __future__ import annotations

import asyncio
import copy
import logging
import re
import signal
import threading
import time
from typing import Callable

from ..base import (
    DEFAULT_FLUSH_TIMEOUT,
    BrokerConnectTimeout,
    BrokerUnavailable,
    BusBackend,
)
from ...net.nats_log import ConnectionLog, is_transient
from ..event import Event
from ..liveness import ConsumerLiveness
from ..new_group import LATEST, announce_new_group, new_group_start

logger = logging.getLogger(__name__)

DLQ_SUFFIX = ".dlq"
MAX_HANDLER_RETRIES = 3

#: Added to a timeout around the whole call. nats-py applies the publish
#: timeout to the reply only, not to writing the request, and a connect that
#: is given up still has to close its socket.
CALL_GRACE = 0.5


def _durable_name(group: str) -> str:
    """NATS durable names must not contain dots/spaces/wildcards."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", group) or "stapel"


# ----------------------------------------------------------------------
# Durable consumer reconciliation
# ----------------------------------------------------------------------
#
# ``js.pull_subscribe(durable=...)`` BINDS to an existing consumer and
# throws the ConsumerConfig it was handed away — nats-py's own code reads
# ``consumer_info(...)`` then sets ``should_create = False`` and never
# looks at ``config`` again. The consumer therefore keeps whatever config
# it was born with, forever.
#
# That is a silent-deafness defect, not a cosmetic one. A service that
# gains a subscription topic after its durable exists keeps the pre-deploy
# ``filter_subjects`` server-side: the worker logs the widened subject list
# it ASKED for, publishers keep writing to the stream, the events match no
# filter, and nothing errors anywhere. Observed live: a chat service logged
# ``subjects=[..., 'stapel.evt.user.created', ...]`` for days while the
# durable filtered the older set and the handler never ran once.
#
# So the declared config is compared against the live one before binding,
# and any drift is either reconciled in place or raised. There is no third
# outcome — in particular there is no "delete and recreate", which would
# reset the ack floor and replay the entire stream through the handler.

#: Fields JetStream can change on a live consumer (nats-server 2.10+).
#: The update goes through CONSUMER.DURABLE.CREATE against the existing
#: durable, which edits it in place: ``delivered`` and ``ack_floor`` are
#: untouched, so in-flight progress survives the reconciliation.
RECONCILABLE_FIELDS = (
    "filter_subject",
    "filter_subjects",
    "ack_wait",
    "max_deliver",
    "max_ack_pending",
    "backoff",
    "description",
    "metadata",
    "inactive_threshold",
    "num_replicas",
    "rate_limit_bps",
    "sample_freq",
    "headers_only",
)

#: Fields the server refuses to change after creation. They drift exactly
#: as silently as the subjects do — ``ack_policy=none`` makes every
#: ``msg.ack()`` a no-op, ``replay_policy=original`` paces delivery at the
#: original publish rate, a non-empty ``deliver_subject`` means the durable
#: is a push consumer that a pull binding will never drain — so they are
#: compared too. The only honest response is a loud failure: the fix is an
#: operator decision (rename the group, or delete the durable and accept
#: the replay), never something a boot sequence should take on itself.
IMMUTABLE_FIELDS = (
    "ack_policy",
    "replay_policy",
    "deliver_subject",
    "deliver_group",
    "max_waiting",
)

#: Deliberately compared by NEITHER list. These describe where a consumer
#: STARTS reading; the server applies them once, at creation, and an
#: existing durable is already past that point. A difference here is
#: history, not drift, and crash-looping over it would be a false alarm.
#: The server refuses an update that names another start position, so an
#: update repeats the live one (see ``_keep_start_position``).
START_POSITION_FIELDS = ("deliver_policy", "opt_start_seq", "opt_start_time")


class ConsumerConfigConflict(RuntimeError):
    """A durable's live config cannot be reconciled with the declared one.

    Raised at startup, on purpose. A crash-loop naming the durable and both
    configurations is strictly better than a worker that runs, logs the
    subjects it wanted, and receives nothing.
    """


def _plain(value):
    """Enum -> its wire value; everything else unchanged."""
    return getattr(value, "value", value)


def subject_set(config) -> frozenset[str]:
    """The subject filter of *config* as a set.

    JetStream reports a single filter as ``filter_subject`` and multiple
    ones as ``filter_subjects``; normalising both into a set makes the two
    spellings of "the same filter" compare equal.
    """
    subjects = getattr(config, "filter_subjects", None)
    if subjects:
        return frozenset(subjects)
    single = getattr(config, "filter_subject", None)
    return frozenset([single]) if single else frozenset()


def _values_differ(field: str, declared, actual) -> bool:
    if field in ("filter_subject", "filter_subjects"):
        return False  # handled as one unit by subject_set()
    want = _plain(getattr(declared, field, None))
    if want is None:
        # Not declared: whatever the server has is not this deployment's
        # business (an operator may have tuned it deliberately).
        return False
    got = _plain(getattr(actual, field, None))
    if isinstance(want, (int, float)) and isinstance(got, (int, float)):
        return abs(float(want) - float(got)) > 1e-6
    return want != got


def consumer_drift(declared, actual) -> dict[str, tuple]:
    """Declared-vs-actual differences, as ``{field: (declared, actual)}``.

    Only fields the caller actually declared are compared, plus the subject
    filter (always) and ``deliver_subject`` (always — a push consumer under
    a pull binding is drift even though we declare nothing there).
    """
    drift: dict[str, tuple] = {}

    want_subjects, got_subjects = subject_set(declared), subject_set(actual)
    if want_subjects != got_subjects:
        drift["filter_subjects"] = (sorted(want_subjects), sorted(got_subjects))

    for field in RECONCILABLE_FIELDS + IMMUTABLE_FIELDS:
        if _values_differ(field, declared, actual):
            drift[field] = (
                _plain(getattr(declared, field, None)),
                _plain(getattr(actual, field, None)),
            )

    if "deliver_subject" not in drift and getattr(actual, "deliver_subject", None):
        drift["deliver_subject"] = (None, actual.deliver_subject)

    return drift


def _conflict(durable: str, declared, actual, drift: dict, reason: str, cause=None):
    detail = "; ".join(
        f"{field}: declared={want!r} actual={got!r}" for field, (want, got) in sorted(drift.items())
    )
    error = ConsumerConfigConflict(
        f"JetStream durable {durable!r} cannot be reconciled ({reason}). "
        f"Drift — {detail}. Declared subjects={sorted(subject_set(declared))} "
        f"actual subjects={sorted(subject_set(actual))}. "
        f"Refusing to delete and recreate the consumer: that would reset the "
        f"ack floor and replay the whole stream. Resolve by hand — widen the "
        f"consumer with `nats consumer edit`, or rename the consumer group."
    )
    if cause is not None:
        error.__cause__ = cause
    return error


async def _consumer_info(js, stream: str, durable: str):
    """Live consumer info, or None when the durable does not exist yet."""
    from nats.js.errors import NotFoundError

    try:
        return await js.consumer_info(stream, durable)
    except NotFoundError:
        return None


def _keep_start_position(declared, actual):
    """*declared* with the start position the live consumer was created with."""
    config = copy.copy(declared)
    for field in START_POSITION_FIELDS:
        setattr(config, field, getattr(actual, field, None))
    return config


async def reconcile_durable(js, stream: str, durable: str, declared) -> str:
    """Make the live consumer *durable* match *declared* before binding.

    Returns ``"absent"`` (nothing to reconcile — pull_subscribe will create
    it), ``"matched"`` or ``"reconciled"``. Raises `ConsumerConfigConflict`
    when the drift cannot be applied in place.
    """
    info = await _consumer_info(js, stream, durable)
    if info is None:
        return "absent"

    actual = info.config
    drift = consumer_drift(declared, actual)
    if not drift:
        return "matched"

    blocked = sorted(set(drift) & set(IMMUTABLE_FIELDS))
    if blocked:
        raise _conflict(
            durable, declared, actual, drift,
            f"immutable field(s) differ: {', '.join(blocked)}",
        )

    logger.warning(
        "NatsJetStreamBus reconciling durable=%s in place — drift: %s. "
        "Subjects before=%s after=%s. Ack floor is preserved (in-place "
        "update, not recreate).",
        durable,
        {field: {"declared": want, "actual": got} for field, (want, got) in sorted(drift.items())},
        sorted(subject_set(actual)),
        sorted(subject_set(declared)),
    )

    # nats-py has no update_consumer(); add_consumer() against an existing
    # durable maps to CONSUMER.DURABLE.CREATE, which the server treats as an
    # in-place edit. Newer clients may expose update_consumer() — prefer it.
    update = getattr(js, "update_consumer", None) or js.add_consumer
    try:
        await update(stream, config=_keep_start_position(declared, actual))
    except Exception as exc:  # server rejected the edit — never fall through
        raise _conflict(
            durable, declared, actual, drift,
            f"the server rejected the in-place update: {exc}", cause=exc,
        ) from exc

    return "reconciled"


async def assert_consumer_matches(js, stream: str, durable: str, declared) -> None:
    """Startup invariant: declared == actual, verified against the server.

    Runs after the subscription is bound, for freshly created durables too,
    so "the consumer really is filtering what this worker thinks it is" is
    an observable fact in the logs rather than an assumption.
    """
    info = await _consumer_info(js, stream, durable)
    if info is None:  # pragma: no cover — bound, so it exists
        raise ConsumerConfigConflict(
            f"JetStream durable {durable!r} vanished right after it was bound"
        )
    drift = consumer_drift(declared, info.config)
    if drift:
        raise _conflict(
            durable, declared, info.config, drift,
            "still differs after setup — the server accepted the update "
            "without applying it",
        )
    logger.info(
        "NatsJetStreamBus durable=%s verified against the server: subjects=%s",
        durable, sorted(subject_set(info.config)),
    )


class NatsJetStreamBus(BusBackend):
    """JetStream-backed bus with a sync facade.

    nats-py is asyncio-only while publish() is called from synchronous
    Django code (views, the outbox relay), so the backend owns one
    event-loop thread and one connection per process. consume() blocks
    the calling thread (management command) and runs its own loop.
    """

    def __init__(self) -> None:
        self._loop = None
        self._nc = None
        self._js = None
        self._lock = threading.Lock()
        #: Set while the last connect attempt is a failed one: when the next
        #: is due (monotonic clock), and what a publish raises until then.
        self._retry_at: float | None = None
        self._refusal: tuple[type[BrokerUnavailable], str] = (BrokerUnavailable, "")

    # ------------------------------------------------------------------
    # Sync bridge
    # ------------------------------------------------------------------

    def _run(self, coro, timeout: float):
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout)
        except TimeoutError:
            # Otherwise the coroutine outlives the caller: a first connect
            # with max_reconnect_attempts=-1 retries for ever.
            future.cancel()
            raise

    def _is_open(self) -> bool:
        return self._js is not None and not self._nc.is_closed

    def _ensure_connected(self):
        if self._is_open():
            return
        # The first attempt of a process is worth waiting for. After a failed
        # one nobody waits: neither for the next to be due nor for the thread
        # that is making it.
        if not self._lock.acquire(blocking=self._retry_at is None):
            raise self._unavailable()
        try:
            if self._is_open():
                return
            if self._retry_at is not None:
                left = self._retry_at - time.monotonic()
                if left > 0:
                    raise self._unavailable(left)
            self._connect()
        finally:
            self._lock.release()

    def _unavailable(self, retry_in: float | None = None) -> BrokerUnavailable:
        """The failed connect again: one outage, one message."""
        error, message = self._refusal
        return error(message, retry_in=retry_in)

    def _connect(self) -> None:
        import nats

        from .._config import NatsBusConfig

        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            threading.Thread(
                target=self._loop.run_forever, name="stapel-bus-nats", daemon=True
            ).start()

        nc = nats.NATS()
        conn_log = ConnectionLog("bus publisher")
        timeout = NatsBusConfig.connect_timeout()

        async def _open():
            try:
                # Bounded here, on the loop: a connection made at the last
                # moment is then either used or closed, never forgotten.
                await asyncio.wait_for(
                    nc.connect(
                        NatsBusConfig.url(),
                        max_reconnect_attempts=-1,
                        reconnect_time_wait=1,
                        **conn_log.callbacks(),
                    ),
                    timeout,
                )
            except BaseException:
                conn_log.mark_closing()
                await nc.close()
                raise

        try:
            try:
                self._run(_open(), timeout + CALL_GRACE)
            except TimeoutError as exc:
                raise BrokerConnectTimeout(
                    f"no NATS connection within {timeout:g}s"
                ) from exc
        except Exception as exc:
            window = NatsBusConfig.connect_retry_seconds()
            self._retry_at = time.monotonic() + window if window else None
            if isinstance(exc, BrokerConnectTimeout):
                exc.retry_in = window or None
                self._refusal = (type(exc), str(exc))
            else:
                self._refusal = (
                    BrokerUnavailable,
                    f"no NATS connection; the last connect failed: {type(exc).__name__}",
                )
            raise

        js = nc.jetstream()
        try:
            self._run(
                self._ensure_stream(js), NatsBusConfig.publish_timeout() + CALL_GRACE
            )
        except TimeoutError:
            # The publish that follows tells whether JetStream answers.
            logger.debug("JetStream did not answer the stream request in time")
        self._nc, self._js = nc, js
        self._retry_at = None
        logger.info("NatsJetStreamBus connected to %s", NatsBusConfig.url())

    @staticmethod
    async def _ensure_stream(js):
        from .._config import NatsBusConfig

        stream = NatsBusConfig.stream()
        subjects = [f"{NatsBusConfig.subject_prefix()}.>"]
        try:
            await js.add_stream(name=stream, subjects=subjects)
        except Exception:
            # Already exists (possibly with tuned retention) — leave as is.
            logger.debug("JetStream stream %s already exists", stream)

    # ------------------------------------------------------------------
    # Publish
    # ------------------------------------------------------------------

    def publish(self, topic: str, event: Event) -> None:
        from .._config import NatsBusConfig

        self._ensure_connected()
        subject = NatsBusConfig.subject_for(topic)
        timeout = NatsBusConfig.publish_timeout()

        async def _publish():
            await self._js.publish(
                subject,
                event.to_bytes(),
                timeout=timeout,
                headers={"Nats-Msg-Id": event.event_id},
            )

        self._run(_publish(), timeout + CALL_GRACE)
        logger.debug("NatsJetStreamBus published subject=%s id=%s", subject, event.event_id)

    def broker_unavailable(self, exc: BaseException) -> bool:
        """A refused or lost connection, or no answer in time."""
        from nats.errors import OutboundBufferLimitError

        # The limit is reached only while the client is disconnected.
        return is_transient(exc) or isinstance(exc, OutboundBufferLimitError)

    def confirm(self, event_id: str, report, timeout: float) -> int:
        """Always 0: ``publish()`` returned on the PubAck of this event."""
        return 0

    def unacknowledged(self, timeout: float) -> int:
        """Always 0, for the same reason; no round trip as in ``flush()``."""
        return 0

    def flush(self, timeout: float = DEFAULT_FLUSH_TIMEOUT) -> int:
        """Nothing is ever in flight here — but round-trip the connection.

        ``publish()`` above awaits the JetStream PubAck, so by the time it
        returns the stream has the message on disk: unlike the Kafka backend
        this one cannot lose a published event to a process that exits, and
        the honest answer is always 0. The ``nc.flush()`` round-trip is kept
        anyway because it is cheap and it makes a broken connection surface
        here, at the point a caller asked "is everything out?", instead of on
        the next publish in some later process.
        """
        if self._js is None or self._nc is None or self._nc.is_closed:
            return 0
        try:
            self._run(self._nc.flush(), timeout=timeout)
        except Exception:
            logger.warning("NatsJetStreamBus flush failed", exc_info=True)
        return 0

    # ------------------------------------------------------------------
    # Consume
    # ------------------------------------------------------------------

    def consume(
        self,
        topics: list[str],
        group: str,
        handler: Callable[[Event], None],
        *,
        poll_timeout: float = 0.1,
    ) -> None:
        asyncio.run(self._consume(topics, group, handler))

    async def _consume(self, topics: list[str], group: str, handler) -> None:
        import nats

        from .._config import NatsBusConfig

        async def _disconnected():
            logger.warning(
                "NatsJetStreamBus consumer group=%s disconnected — reconnecting "
                "indefinitely; the heartbeat file stops being touched until it "
                "is back, so a supervisor probe can see this", group,
            )

        async def _reconnected():
            await conn_log.reconnected_cb()
            logger.info("NatsJetStreamBus consumer group=%s reconnected", group)

        conn_log = ConnectionLog(f"bus consumer group={group}")
        nc = await nats.connect(
            NatsBusConfig.url(),
            max_reconnect_attempts=-1,
            reconnect_time_wait=1,
            error_cb=conn_log.error_cb,
            closed_cb=conn_log.closed_cb,
            disconnected_cb=_disconnected,
            reconnected_cb=_reconnected,
        )
        js = nc.jetstream()
        await self._ensure_stream(js)

        from nats.js.api import ConsumerConfig

        start = new_group_start()
        position = {}
        if start == LATEST:
            from nats.js.api import DeliverPolicy

            # Read by the server once, when the durable is created. Undeclared,
            # nats-py sends "all": the oldest retained message.
            position["deliver_policy"] = DeliverPolicy.NEW
        subjects = [NatsBusConfig.subject_for(t) for t in topics]
        durable = _durable_name(group)
        stream = NatsBusConfig.stream()
        declared = ConsumerConfig(
            durable_name=durable,
            filter_subjects=subjects,
            max_deliver=-1,
            # Retries inside _process sleep up to 14s per message and a
            # batch of 10 is handled sequentially — far beyond the 30s
            # default ack_wait, after which JetStream would redeliver
            # messages we are still processing.
            ack_wait=300,
            **position,
        )
        # An existing durable ignores `config` on bind — reconcile first.
        outcome = await reconcile_durable(js, stream, durable, declared)
        sub = await js.pull_subscribe(
            "",  # subjects come from the consumer config
            durable=durable,
            stream=stream,
            config=declared,
        )
        await assert_consumer_matches(js, stream, durable, declared)
        if outcome == "absent":
            info = await _consumer_info(js, stream, durable)
            announce_new_group(
                "NatsJetStreamBus", durable, subjects, start,
                # Entries matching the filter that the consumer will deliver;
                # with "latest" the skipped ones are not counted anywhere.
                None if start == LATEST else getattr(info, "num_pending", None),
            )
        logger.info(
            "NatsJetStreamBus consuming durable=%s (%s) subjects=%s",
            durable, outcome, subjects,
        )

        # Liveness, but only the reporting half — see the module docstring's
        # verdict. The Kafka backend can be a group member of nothing while
        # looking busy; this one cannot. A pull consumer ASKS for messages on
        # a connection it owns, so a broken connection surfaces as an
        # exception from `fetch` rather than as silence, nats-py reconnects
        # indefinitely and announces both halves (`disconnected_cb` /
        # `reconnected_cb`), and a durable that disappeared server-side makes
        # `fetch` raise out of this loop, which ends the process non-zero
        # already. So there is nothing here for a stall exit to fix
        # (`stall_window=0`); what was missing was the heartbeat, and a
        # heartbeat that stops while the connection is down.
        liveness = ConsumerLiveness(
            group=group, topics=topics, backend="nats", stall_window=0,
        )
        liveness.on_assign(subjects)
        liveness.declare_metrics()

        stopping = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stopping.set)
            except (NotImplementedError, ValueError):  # non-main thread / platform
                pass

        while not stopping.is_set():
            liveness.record_poll(
                len(subjects) if getattr(nc, "is_connected", True) else 0
            )
            liveness.touch_heartbeat()
            liveness.check()
            try:
                msgs = await sub.fetch(batch=10, timeout=5)
            except asyncio.TimeoutError:
                continue
            except nats.errors.TimeoutError:
                continue
            for msg in msgs:
                liveness.record_message()
                with liveness.handling():
                    outcome = await loop.run_in_executor(
                        None, self._process, msg.data, handler
                    )
                if outcome is None:
                    await msg.ack()
                else:
                    dlq_subject, payload = outcome
                    try:
                        # Deterministic msg-id so a redelivery after a failed
                        # ack does not duplicate the DLQ entry.
                        try:
                            dlq_headers = {
                                "Nats-Msg-Id": Event.from_bytes(payload).event_id + ".dlq"
                            }
                        except Exception:
                            dlq_headers = None
                        await js.publish(dlq_subject, payload, headers=dlq_headers)
                        await msg.ack()
                    except Exception:
                        logger.exception(
                            "NatsJetStreamBus failed to DLQ %s — leaving unacked "
                            "for redelivery", dlq_subject,
                        )
                        await msg.nak(delay=5)

        conn_log.mark_closing()
        await nc.drain()

    def _process(self, data: bytes, handler) -> tuple[str, bytes] | None:
        """Run *handler* with retries.

        Returns None when the message is fully handled, or
        ``(dlq_subject, payload)`` when it must be parked in the DLQ.
        Runs in an executor thread — safe for Django ORM handlers.
        """
        from .._config import NatsBusConfig

        # `close_old_connections` alone cannot see a connection the SERVER
        # dropped while this loop was idle — it closes only what already
        # errored or aged out. `close_stale_connections` probes and is
        # therefore the one that keeps a retry meaningful (see
        # stapel_core.django.db).
        from ...django.db import close_stale_connections
        from ..dlq import record_parked

        try:
            event = Event.from_bytes(data)
        except Exception:
            record_parked("__undecodable__", reason="undecodable")
            wrapper = Event(
                event_type="__undecodable__",
                service="bus",
                payload={"raw": data.decode("utf-8", errors="replace")},
            )
            return (
                NatsBusConfig.subject_for("__undecodable__") + DLQ_SUFFIX,
                wrapper.to_bytes(),
            )

        retries = 0
        while retries <= MAX_HANDLER_RETRIES:
            close_stale_connections()
            try:
                handler(event)
                return None
            except Exception:
                retries += 1
                if retries > MAX_HANDLER_RETRIES:
                    record_parked(NatsBusConfig.subject_for(event.event_type), event)
                    return (
                        NatsBusConfig.subject_for(event.event_type) + DLQ_SUFFIX,
                        event.to_bytes(),
                    )
                time.sleep(2 ** retries)
            finally:
                close_stale_connections()
        return None  # pragma: no cover


# Convenience for debugging DLQ contents from a shell:
#   nats stream view stapel-events --filter 'stapel.evt.*.dlq'
def dlq_subject_for(topic: str) -> str:
    from .._config import NatsBusConfig

    return NatsBusConfig.subject_for(topic) + DLQ_SUFFIX


__all__ = [
    "ConsumerConfigConflict",
    "IMMUTABLE_FIELDS",
    "NatsJetStreamBus",
    "RECONCILABLE_FIELDS",
    "START_POSITION_FIELDS",
    "assert_consumer_matches",
    "consumer_drift",
    "dlq_subject_for",
    "reconcile_durable",
    "subject_set",
]
