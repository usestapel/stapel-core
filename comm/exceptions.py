"""Exceptions for the comm layer."""
from __future__ import annotations


class CommError(Exception):
    """Base class for comm-layer errors."""


class FunctionNotRegistered(CommError):
    """No provider registered (or reachable) for the function name."""


class FunctionRouteNotConfigured(CommError):
    """HTTP transport is active but no route matches the function name."""


class FunctionCallError(CommError):
    """The provider raised / the remote call failed."""


class FunctionLookupError(FunctionCallError, LookupError):
    """The provider answered "no such entity" (it raised ``LookupError``).

    A ``LookupError`` as well as a ``FunctionCallError``, so a caller written
    against the provider's documented ``LookupError`` catches it through
    ``call()``, and one that catches every call failure still does.
    """


class FunctionPayloadTooLarge(FunctionCallError):
    """A request or reply exceeds the transport's per-message size limit.

    NATS caps a single message (1 MiB by default) and REFUSES to send an
    oversized one. Before this class existed the failure was invisible in the
    worst possible way: the server had already RUN the function, then
    ``msg.respond()`` raised ``MaxPayloadError`` inside the subscription
    callback, nothing was ever sent back, and the caller sat until its timeout
    and reported a generic failure. The work was done, the answer thrown away,
    and the log line naming the real cause lived on the other host.

    Measured on a client stand (2026-08-06): ``llm.complete`` over a meeting
    transcript, upload path, exactly this shape.

    A function is a request/response seam, not a file transfer. If a payload
    legitimately grows past the limit, the answer is a reference — an object
    key the caller fetches — not a bigger message. Raising the broker's
    ``max_payload`` buys headroom, not a different answer.
    """

    def __init__(self, name: str, size: int, limit: int, *, direction: str):
        self.function = name
        self.size = size
        self.limit = limit
        self.direction = direction  # "request" | "reply"
        super().__init__(
            f"function '{name}': {direction} is {size} bytes, over the "
            f"transport limit of {limit} bytes. The broker refuses to send it, "
            f"so the call cannot complete, and RETRYING CANNOT HELP: the same "
            f"input produces the same oversized answer, at the provider's "
            f"price (comm/tasks.py parks this instead of spending the retry "
            f"ladder). Set "
            f'STAPEL_COMM["LARGE_REPLY"]["STORE"] (the same store on both '
            f"ends) and comm sends a REFERENCE the other end resolves, which "
            f"no caller has to know about; or return a reference of your own "
            f"(an object key or a presigned URL, the shape stapel-recordings "
            f"uses for transcripts); or raise the broker's max_payload if "
            f"this size is genuinely expected."
        )


class FunctionReferenceError(FunctionCallError):
    """A payload that travelled by reference could not be resolved.

    The overflow seam (``comm/overflow.py``) is only an improvement if its
    failures are louder than the one it replaced. Raised when this process
    has no store configured to fetch a reference the other end wrote, when
    the reference names a different store or a key outside this deployment's
    prefix, when the object is gone (expired, swept), and — the one that
    would otherwise be invisible — when the bytes read back do not match the
    length or the sha256 the producer recorded. Delivering a payload short is
    worse than not delivering it at all: a truncated transcript reads as a
    meeting that ended early.
    """


class ActionDeliveryError(CommError):
    """One or more subscribers failed; the outbox will retry the event."""

    def __init__(self, topic: str, errors: list[Exception]):
        self.topic = topic
        self.errors = errors
        super().__init__(
            f"{len(errors)} handler(s) failed for action '{topic}': "
            + "; ".join(repr(e) for e in errors)
        )


class SchemaValidationError(CommError):
    """Payload does not match the registered schema.

    The message names the field path and the violated rule, never the value
    (payloads carry codes and phone numbers). ``path`` and ``rule`` hold the
    same two parts.
    """

    def __init__(self, message: str = "", *, path: str = "", rule: str = ""):
        super().__init__(message)
        self.path = path
        self.rule = rule


class SchemaValidatorUnavailable(CommError):
    """A schema is registered and enforced, but ``jsonschema`` is not installed.

    Previously this was a ``logger.debug`` and a silent pass-through: the
    schema was declared, the operator believed payloads were checked, and
    nothing was. A validator that cannot run must say so rather than report
    success — same stance as the privilege gateway (``gateway/service.py``),
    which refuses to degrade to best-effort.
    """


class ProjectionError(CommError):
    """A projection failed to apply an event or rebuild (runtime)."""


class ProjectionConfigError(CommError):
    """A Projection declaration is invalid (missing attribute, two
    projections targeting one table, a model not derived from
    ProjectionModel, rebuild without a source_of_truth). Raised loudly at
    app-ready validation — a misdeclared read-model never silently drifts."""


class SignalError(CommError):
    """Base class for Signal-primitive contract violations.

    Raised for a malformed address only. Delivery failures are never raised:
    a Signal is a courtesy to a live observer whose loss is legal by contract
    (stapel-realtime-design §3.2), so it must not break the caller.
    """


class InvalidStreamKey(SignalError):
    """A stream key is not ``<mod>:<scope_type>:<scope_id>[:<topic>]``.

    The scope is part of the name so that a group physically cannot cross a
    workspace/conversation — a free-form key would put that guarantee back in
    the hands of whoever writes the f-string. Raised even with no transport
    configured: the no-op default still gates the canon.
    """


class InvalidSignalType(SignalError):
    """A signal type is malformed, or claims a reserved wire-protocol frame
    type (hello/welcome/replay/replay_done/live/ephemeral/ping/pong/resync/
    kick/error) — a consumer would read the courtesy frame as protocol."""


class EmitOutsideAtomicError(CommError):
    """emit() was called outside transaction.atomic() while the outbox is on.

    The outbox guarantee — the event leaves iff the surrounding transaction
    commits — only holds when the outbox row is written inside the same
    transaction as the business mutation. Outside atomic the row commits on
    its own, detached from whatever mutation it describes. Raised only when
    ``STAPEL_COMM["EMIT_OUTSIDE_ATOMIC"] = "error"``; the default is a
    logged warning.
    """


class MultiDatabaseEmitError(CommError):
    """mutate_and_emit() was asked for a database other than the default.

    The outbox lives on the default database; a mutation on another alias
    would commit or roll back independently of its event.
    """
