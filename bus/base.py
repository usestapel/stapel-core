"""
Abstract bus backend.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Callable

from .event import Event

if TYPE_CHECKING:
    from .delivery import DeliveryReport

#: Seconds ``flush()`` waits by default; ``STAPEL_BUS_FLUSH_TIMEOUT`` (env or
#: Django setting) overrides it for the process-wide entry points.
DEFAULT_FLUSH_TIMEOUT = 5.0


class BrokerUnavailable(ConnectionError):
    """There is no connection to the broker: this says nothing about the event.

    *retry_in* is the number of seconds until the backend tries to connect
    again, ``None`` when it names no time. It is not part of the message: a
    message that differs at every attempt is a new alert at every attempt.
    """

    def __init__(self, *args, retry_in: float | None = None) -> None:
        super().__init__(*args)
        self.retry_in = retry_in


class BrokerConnectTimeout(BrokerUnavailable, TimeoutError):
    """The connection was not established in time."""


class BusBackend(ABC):
    """
    Transport-agnostic message bus.

    Implementations: MemoryBus (tests), KafkaBus (prod).
    Configured via ``STAPEL_BUS_BACKEND`` Django setting.
    """

    #: True when publisher and consumer must share one process (the queue
    #: lives in memory). Standalone consumer commands refuse to run on such
    #: a backend — see BaseBusConsumerCommand — because they would drain an
    #: empty queue, exit, and be restarted forever by the container runtime.
    in_process: bool = False

    @abstractmethod
    def publish(self, topic: str, event: Event) -> None:
        """Publish *event* to *topic*. Fire-and-forget."""

    @abstractmethod
    def consume(
        self,
        topics: list[str],
        group: str,
        handler: Callable[[Event], None],
        *,
        poll_timeout: float = 0.1,
    ) -> None:
        """
        Block indefinitely, calling *handler* for each incoming event.
        Implementations are responsible for retry, DLQ, and graceful shutdown.
        """

    def backend_for(self, topic: str) -> "BusBackend":
        """The backend that carries *topic*: this one, unless it delegates.

        ``RoutingBus`` answers with the backend of the topic's route, so a
        question about a topic (is it delivered in-process?) is asked of the
        transport that actually carries it.
        """
        return self

    def broker_unavailable(self, exc: BaseException) -> bool:
        """Does *exc*, from a publish, mean the broker cannot be reached?

        ``True`` for a refused or lost connection and a timeout, ``False`` for
        a refusal of this one message. The outbox relay then leaves the other
        events of this backend for its next pass instead of waiting for each.
        The default, ``False``, makes the relay try every row.
        """
        return False

    def certainly_unavailable(self, exc: BaseException) -> bool:
        """Is that answer beyond doubt, or can it be about this event alone?

        Asked only after :meth:`broker_unavailable` said ``True``. A timeout on
        a working connection is in doubt, and the relay then tries one more
        event of this backend before it believes in an outage.
        """
        return isinstance(exc, BrokerUnavailable)

    def confirm(self, event_id: str, report: "DeliveryReport", timeout: float) -> int:
        """Wait up to *timeout* seconds for what happened to one event.

        The event was published inside ``track_delivery()``, whose *report*
        holds the outcome afterwards. Returns what :meth:`flush` returns: a
        backend that registers nothing in the report is believed when it is 0.
        An asynchronous backend overrides this to stop waiting as soon as this
        event is resolved, whatever else is still queued.
        """
        return self.flush(timeout)

    def unacknowledged(self, timeout: float) -> int:
        """How many messages are still without an ack after up to *timeout* s.

        Asked by the outbox relay after a row whose subscribers ran in its own
        process and may have published here themselves. The default is
        :meth:`flush`; a backend whose ``publish()`` returns on the ack
        overrides it if its ``flush()`` does more than answer 0.
        """
        return self.flush(timeout)

    def flush(self, timeout: float = DEFAULT_FLUSH_TIMEOUT) -> int:
        """Wait up to *timeout* seconds for queued messages to be delivered.

        Returns how many are STILL undelivered when the wait ends — 0 means
        the transport confirmed every one of them.

        ``publish()`` is fire-and-forget, and for an asynchronous producer
        that is literally true: librdkafka accepts the message into a local
        queue and a background thread delivers it, so ``publish()`` returning
        says nothing about any broker having seen it. A process that exits
        right afterwards takes the queue with it —

            Producer terminating with 1 message (464 bytes) still in queue

        — which is a message lost, not delayed, and the commonest shape of it
        is a management command that emits after a commit and returns. So the
        ack has to be waitable, and every caller that says "delivered" on the
        strength of a publish (the outbox relay, first of all) has to wait for
        it first.

        The default is for backends whose ``publish()`` already returns on the
        broker's acknowledgement (memory, Redis Streams, NATS JetStream's
        awaited PubAck): nothing is in flight when it returns, so there is
        nothing to wait for and the answer is 0. Asynchronous producers
        override it.
        """
        return 0
