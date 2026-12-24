"""STAPEL_COMM settings namespace."""
from __future__ import annotations

from typing import Any

_DEFAULTS: dict[str, Any] = {
    # inprocess | bus | memory. "bus" delegates to stapel_core.bus
    # (Kafka/NATS selected by STAPEL_BUS_BACKEND).
    "ACTION_TRANSPORT": "inprocess",
    # Write every emit() through the transactional outbox. Disable only in
    # tests that assert synchronous delivery.
    "OUTBOX_ENABLED": True,
    # How long a DISPATCHED outbox row is kept, in days, applied by
    # `manage.py sweep_outbox --apply`. The row holds the whole event, so
    # "forever" keeps personal data nobody reads again. None keeps every row
    # (a host that replays from the outbox).
    "OUTBOX_RETENTION_DAYS": 14,
    # Per-stream overrides, longest matching prefix of the event name wins:
    # {"orders.": 30, "audit.": None}. None keeps the stream.
    "OUTBOX_RETENTION_STREAMS": {},
    # A row whose delivery still fails is parked (no more retries, listed by
    # `manage.py redrive_outbox`) once BOTH hold: this many days since its
    # first failed attempt, and at least this many attempts. The second keeps
    # a relay that was off for a week from parking a row it tried twice.
    # OUTBOX_PARK_AFTER_DAYS = None retries for ever.
    "OUTBOX_PARK_AFTER_DAYS": 7,
    "OUTBOX_PARK_MIN_ATTEMPTS": 20,
    # A row that has been due for this long without an attempt means that no
    # relay runs (or it does not keep up): check stapel_outbox.W004 and the
    # "outbox" entry of /api/health/. Longer than the relay's own cadence.
    "OUTBOX_STALLED_MINUTES": 15,
    # emit() with the outbox on but outside transaction.atomic() breaks the
    # "event leaves iff the transaction commits" guarantee (the outbox row
    # commits detached from the mutation). warn (default) | error | allow.
    "EMIT_OUTSIDE_ATOMIC": "warn",
    # inprocess | nats | http | dotted path to a transport callable.
    # nats is the recommended RPC between services: one multiplexed
    # connection per process, protocol-level timeouts, queue-group load
    # balancing, no route table. http remains as a curl-debuggable fallback.
    "FUNCTION_TRANSPORT": "inprocess",
    # For the http transport: longest-prefix match of function name → base
    # URL of the owning service, e.g. {"cdn.": "http://svc-cdn:8000/cdn"}.
    "FUNCTION_ROUTES": {},
    "FUNCTION_TIMEOUT": 5.0,
    # Per-function overrides of FUNCTION_TIMEOUT, by name or by longest
    # matching prefix — the FUNCTION_ROUTES rule, applied to seconds instead
    # of base URLs, e.g. {"moderation.": 30, "moderation.screen_draft": 60}.
    #
    # One global number is the wrong shape for a fleet whose Functions range
    # from a dictionary lookup to a vision model. A screening call takes
    # seconds against a real provider; under the 5s default it is one slow
    # model away from a TimeoutError, and a caller's response to a timeout is
    # its fail-open branch — a screening call that quietly does not screen,
    # produced by the very timeout meant to bound it.
    #
    # CALLER-SIDE and keyed by NAME, both deliberately. A default carried by
    # the provider cannot help: over nats and http the caller's process holds
    # neither the provider's registry entry nor its schema, so a slow Function
    # has no way to tell a stranger that it is slow. The one thing a caller
    # always has is the name it is about to call.
    "FUNCTION_TIMEOUTS": {},
    # A Function request or reply that does not fit ONE broker message
    # travels by reference instead: the sender writes the bytes to the
    # object store both services share and sends a small envelope naming
    # them, which the receiving transport resolves before its caller ever
    # sees a result (comm/overflow.py). Empty by default — a deployment with
    # no shared store keeps the old behaviour, a loud refusal naming this
    # setting, rather than silently depending on infrastructure it does not
    # have.
    #
    #   "STORE"           "django" (Django's default_storage — in the fleet
    #                     that is the shared S3/MinIO bucket), a dotted path
    #                     to an OverflowStore, or None (off). The SAME store
    #                     on both ends of the seam.
    #   "THRESHOLD_BYTES" send by reference above this, even when the broker
    #                     would still carry it. None = the broker's
    #                     max_payload. Never raises the effective threshold
    #                     above max_payload.
    #   "TTL_SECONDS"     how long the object is expected to live (86400).
    #                     It is read once and deleted; this is the backstop
    #                     for the read that never comes.
    #   "PREFIX"          key prefix, and the boundary a reference from
    #                     another service is not allowed to climb out of.
    "LARGE_REPLY": {},
    # For the nats transport
    "NATS_URL": "nats://nats:4222",
    "NATS_SUBJECT_PREFIX": "stapel.fn",
    # Validate payloads against schemas registered with @function/@on_action.
    # On by default: a Function payload arriving over HTTP or NATS comes from
    # another service across the network, and the schema is the only thing
    # standing between it and the handler. This used to follow settings.DEBUG,
    # which meant validation was on where payloads are hand-written and off in
    # production — dev and prod ran different code paths, and the one that
    # mattered was the unchecked one. Set False to opt out explicitly.
    "VALIDATE_SCHEMAS": True,
    # Task execution: inline (in the consumer/relay process) | celery |
    # dotted path to a callable(task_id).
    "TASK_EXECUTOR": "inline",
    # How the ``task.requested`` announcement reaches the worker:
    #   action — ride ACTION_TRANSPORT like any other Action (default);
    #   bus    — publish task.* events directly via stapel_core.bus,
    #            regardless of ACTION_TRANSPORT (monolith keeps Actions
    #            in-process while Tasks go through a broker to a worker);
    #   inline — start() executes the task synchronously (tests/scripts).
    # Orthogonal to TASK_EXECUTOR, which is HOW the worker runs the handler.
    "TASK_DISPATCH": "action",
    # Retry ladder for a Task whose handler raised. The delay is drawn with
    # FULL JITTER from [0, base * 2**(attempt-1)], capped — see comm/backoff.
    #
    # The default used to be zero, in the sense that there was no ladder at
    # all: `_requeue` re-announced instantly, so max_attempts=3 meant three
    # provider calls as fast as the loop could make them. Measured on a
    # client fleet's stand: 215 parked screening tasks, all at attempts=3,
    # mean lifetime 0.87 SECONDS. The retries never outlived the blip they
    # were retrying, and on a priced surface they tripled the bill for it.
    #
    # Set BASE to 0 to restore the old instant-retry behaviour — which is
    # what a single-process test wants, and nothing else.
    "TASK_RETRY_BACKOFF_BASE": 2.0,
    "TASK_RETRY_BACKOFF_CAP": 300.0,
    # Extra attempts a Task gets when its handler's function call found NO
    # responder (FunctionNotRegistered: nobody received the request, so no
    # work was done and nothing was billed). A rolling restart of the
    # serving worker takes seconds; with max_attempts=1 on a priced kind,
    # one unanswered call used to park the task and fail its caller for
    # good. The grace applies only to that failure: any other failure past
    # max_attempts still parks, so a provider is never called more often
    # than max_attempts allows. 0 restores the old behaviour.
    "TASK_UNANSWERED_RETRIES": 3,
    # Largest checkpoint value kept inline in the task row's JSON column.
    # Above it the value travels by reference through LARGE_REPLY["STORE"]
    # (and is stored inline anyway if there is no store — a fat row beats
    # re-running a step at a provider's price). 0 disables the split.
    "CHECKPOINT_INLINE_MAX_BYTES": 65536,
    # Signal delivery backend: "none" (default — signal() is a silent no-op,
    # the correct configuration for every HTTP-only host), a name registered
    # via comm.register_signal_transport() ("channels", registered by
    # stapel-realtime), or a dotted path to transport(stream_key, frame).
    # Closed by default on purpose: emitting must cost nothing for the 26
    # libraries that never serve a WebSocket. The future "bus" value carries
    # signals over NATS stapel.ws.* in microservice mode — same seam.
    "SIGNAL_TRANSPORT": "none",
    # What to do when an action handler lets a django ValidationError escape:
    # the payload decoded, reached working code, and that code refused its
    # values (a malformed id an ORM field cannot coerce). Redelivering it
    # produces the same refusal forever — a poison pill that blocks the
    # partition behind it. park (default) counts it in the DLQ metric and
    # acks; raise restores pre-0.53 behaviour for a deployment that would
    # rather stop the line. See comm/actions.py:deliver_to_subscribers.
    "UNPROCESSABLE_PAYLOAD": "park",
    # Service name stamped into emitted events; falls back to SERVICE_NAME.
    "SERVICE": None,
}


def comm_setting(name: str, default: Any = None) -> Any:
    from django.conf import settings

    overrides = getattr(settings, "STAPEL_COMM", {}) or {}
    if name in overrides:
        return overrides[name]
    if name in _DEFAULTS:
        value = _DEFAULTS[name]
        return default if value is None and default is not None else value
    return default


def validation_enabled() -> bool:
    """Whether registered schemas are enforced.

    Deliberately independent of ``settings.DEBUG``: tying a security control to
    the debug flag makes production the only environment that never runs it.
    """
    return bool(comm_setting("VALIDATE_SCHEMAS"))


def service_name() -> str:
    from django.conf import settings

    return (
        comm_setting("SERVICE")
        or getattr(settings, "SERVICE_NAME", "")
        or ""
    ).lower().replace(" ", "-")
