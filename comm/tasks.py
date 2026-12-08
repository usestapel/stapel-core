"""Task primitive — asynchronous named operation with persistent state.

The third comm primitive (docs: module-communication.md §2.1): "start work
now, the result arrives later" — long LLM jobs, media processing, exports.
Not a Future over the bus: the waiter is the SYSTEM, not a caller instance,
so state lives in a table and completion is announced with ordinary Actions.

    # caller — returns immediately
    task_id = start("llm.summarize", {"doc_id": 42})

    # owner of the name — registers the executor
    @task_handler("llm.summarize")
    def summarize(payload: dict) -> dict: ...

    # result: poll, subscribe, or callback
    status(task_id)                       # TaskStatus dataclass
    @on_action("task.completed")          # filter by payload["kind"]
    start(..., callback="notify.user")    # Function called with the result

Guarantees: start() persists the record and emits ``task.requested``
through the outbox — the task exists iff the caller's transaction
committed. Execution claims the record atomically (a redelivered
``task.requested`` is a no-op unless the task is PENDING), retries up to
``max_attempts`` and then parks it FAILED with a ``task.failed`` Action.
``manage.py sweep_tasks`` fails tasks past their deadline.

**A retry is bound to a STEP, not to the handler.** The ladder re-runs the
whole handler, so a handler with more than one significant step re-does the
ones that had already succeeded — and if one of them calls a paid provider,
it pays again. Any handler with a priced step records it::

    @task_handler("llm.transcribe")
    def transcribe(payload):
        transcript = resume("transcript")
        if transcript is None:
            transcript = call("stt.run", payload)   # the expensive step
            checkpoint("transcript", transcript)
        return persist(transcript)                  # the step that fails

``checkpoint(name, value)`` writes to the task row immediately (a value too
large for the column travels by reference through the overflow store);
``resume(name)`` reads back what an earlier attempt recorded, or None.
Cleared when the task succeeds. This is the rule for every priced step, not
an optimization: the 2026-09-09 incident billed six transcriptions of one
148-minute meeting because the step AFTER transcription was the one failing.

Two orthogonal settings control the pipeline:

Dispatch (STAPEL_COMM["TASK_DISPATCH"]) — how ``task.requested`` REACHES
the worker process: "action" (default) rides ACTION_TRANSPORT like any
other Action; "bus" publishes ``task.*`` events directly via
``stapel_core.bus`` regardless of ACTION_TRANSPORT, so a monolith can keep
Actions in-process while Tasks go through a broker to a dedicated worker
(the outbox row is still written — the transactional guarantee stands);
"inline" makes start() execute the task synchronously via the inline
executor path — for tests and scripts only.

Executors (STAPEL_COMM["TASK_EXECUTOR"]) — how the worker RUNS the handler
once the requested-event arrived: "inline" runs it where the event is
consumed (outbox relay / bus consumer — NOT the web request); "celery"
dispatches to a Celery worker; a dotted path receives ``(task_id)`` for
anything else.
"""
from __future__ import annotations

import contextvars
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

from .backoff import DEFAULT_BASE_SECONDS, DEFAULT_CAP_SECONDS, retry_delay
from .config import comm_setting
from .exceptions import CommError, FunctionNotRegistered, FunctionPayloadTooLarge

logger = logging.getLogger(__name__)

TASK_REQUESTED = "task.requested"
TASK_COMPLETED = "task.completed"
TASK_FAILED = "task.failed"

#: Reserved ledger entry: the Function calls this task has made, as
#: ``{reply_key: function}``. Not a checkpoint — a checkpoint says what a
#: step PRODUCED, this says what a step ASKED FOR and where the answer will
#: be if it was produced and never delivered. The ``$`` cannot collide with
#: a handler's own checkpoint names for the same reason overflow chose it.
CALLS_LEDGER = "$calls"

#: Extra time a task past its deadline is given when a finished reply is
#: found waiting for it. One more attempt, which now costs a read.
DEFAULT_RECOVERY_GRACE_SECONDS = 300

# ─── Metrics ──────────────────────────────────────────────────────────
#
# The Task primitive shipped with none, and the consequence is measurable:
# on a client fleet's stand 215 of 276 `moderation.screen` tasks are parked
# FAILED — a 78% failure rate, running since 2026-08-21 — and no dashboard
# could show it, because nothing counted. The rows were there the whole
# time. Finding them required knowing to run the query.
#
# `bus_dlq_total` is reused for the give-up rather than a fourth
# task-specific counter: a deployment already alerts on it (it is the
# metric a client outage produced), and "work this system gave up on"
# is one question whether the work was an Action or a Task. The topic label
# is `task.<kind>` so the two producers stay separable in a query.
TASK_STARTED_METRIC = "comm_task_started_total"
TASK_COMPLETED_METRIC = "comm_task_completed_total"
TASK_RETRIED_METRIC = "comm_task_retried_total"
TASK_FAILED_METRIC = "comm_task_failed_total"
TASK_DURATION_METRIC = "comm_task_duration_seconds"
#: An attempt that finished after its claim was taken (deadline sweep,
#: recovery, a newer attempt): its outcome was dropped, not announced.
TASK_LATE_OUTCOME_METRIC = "comm_task_late_outcome_total"


def _metric(fn_name: str, name: str, *args, **kwargs) -> None:
    """Record one metric. Never raises — every call site is on a path whose
    job is something else, and half of them are already failure paths."""
    try:
        from ..observability import metrics

        getattr(metrics, fn_name)(name, *args, **kwargs)
    except Exception:  # pragma: no cover - the facade already guards itself
        logger.debug("comm: task metric %s not recorded", name, exc_info=True)


def _park_in_dlq(kind: str, reason: str) -> None:
    """Count a given-up task in the same series the bus parks Actions in."""
    try:
        from ..bus.dlq import record_parked

        record_parked(f"task.{kind}", reason=reason)
    except Exception:  # pragma: no cover
        logger.debug("comm: task DLQ not recorded", exc_info=True)

_handlers: dict[str, Callable[[dict], Any]] = {}

# ─── Checkpoints ──────────────────────────────────────────────────────
#
# "A retry must be bound to each significant stage" (owner, 2026-09-12).
#
# A task's retry ladder re-runs the HANDLER, not the step that failed, and a
# handler that transcribes, then summarizes, then writes rows pays the
# provider again for the two steps that had already succeeded. That is not a
# hypothetical: the 2026-09-09 incident billed six transcriptions of one
# meeting, and only the step after transcription was ever failing.
#
# A checkpoint is the handler's own statement that a step is DONE and what it
# produced. It is persisted on the task row the moment it is taken, so it
# survives the crash, the redeploy and the redelivery — the same reason the
# backoff lives in a column rather than in a sleeping worker. The next
# attempt reads it back and skips the step.
#
#     def transcribe(payload):
#         transcript = resume("transcript")
#         if transcript is None:                 # the expensive, priced step
#             transcript = call("llm.transcribe", payload)
#             checkpoint("transcript", transcript)
#         return persist(transcript)             # the step that may fail
#
# Ambient rather than an extra handler argument: every handler in the fleet
# is already ``handler(payload)``, and a primitive nobody can adopt without
# changing a signature is a primitive nobody adopts.
_current_task: "contextvars.ContextVar[TaskContext | None]" = contextvars.ContextVar(
    "stapel_comm_current_task", default=None
)

_MISSING = object()


class NoCurrentTask(CommError):
    """checkpoint()/resume() called outside a running task handler."""


@dataclass
class TaskContext:
    """The task a handler is running inside, and its checkpoint ledger."""

    id: str
    kind: str
    attempts: int
    checkpoints: dict

    def checkpoint(self, name: str, value: Any = True) -> None:
        """Record that step *name* is done, and what it produced.

        Written to the row immediately — a checkpoint that lived only in
        memory would be worth nothing on the crash it exists for. A value
        too large to sit in the JSON column travels by reference through the
        overflow store (comm/overflow.py) exactly like an oversized reply.

        Never raises out of a working handler: if the ledger cannot be
        written, the task simply repeats the step next time, which is what
        it did before checkpoints existed.
        """
        entry = _encode_checkpoint(self.kind, name, value)
        self.checkpoints[name] = entry
        try:
            self._persist(f"checkpoint {name!r}")
        except Exception:  # pragma: no cover — belt and braces
            logger.warning(
                "task %s (%s): checkpoint %r not persisted; the step will be "
                "repeated on the next attempt", self.id, self.kind, name,
                exc_info=True,
            )

    def _persist(self, what: str) -> bool:
        """Write the ledger to the row while this attempt still holds the claim.

        The same ``(RUNNING, attempts)`` condition as every terminal
        transition (see :func:`_claim`): an attempt that lost its claim must
        not rewrite a row another party has finished, nor the ledger of the
        attempt that now owns it. Zero rows updated is logged, never raised.
        """
        from ..django.taskstore.models import TaskRecord

        updated = TaskRecord.objects.filter(
            pk=self.id, state=TaskRecord.RUNNING, attempts=self.attempts
        ).update(checkpoints=self.checkpoints)
        if not updated:
            logger.warning(
                "task %s (%s): attempt %s no longer holds its claim — %s not "
                "written to the row", self.id, self.kind, self.attempts, what,
            )
        return bool(updated)

    def resume(self, name: str, default: Any = None) -> Any:
        """What step *name* produced on an earlier attempt, or *default*."""
        entry = self.checkpoints.get(name, _MISSING)
        if entry is _MISSING:
            return default
        return _decode_checkpoint(entry, self.kind, name, default)

    def name_call(self, function: str, payload: dict) -> str:
        """The reply key for one Function call made inside this task.

        Derived from the task id and the call itself, so every attempt of
        the same call computes the SAME key — that is what lets attempt two
        read the answer attempt one was never told about. Recorded on the
        row as well, so a sweep that has only the task can still ask
        whether a finished reply is waiting (see :func:`recoverable_replies`).

        Never raises: a task whose ledger cannot be written behaves exactly
        as it did before this existed.
        """
        import hashlib
        import json

        try:
            fingerprint = json.dumps(
                {"fn": function, "payload": payload}, sort_keys=True, default=str
            ).encode()
        except Exception:  # pragma: no cover - default=str takes everything
            return ""
        key = f"{self.id}.{hashlib.sha256(fingerprint).hexdigest()[:16]}"

        ledger = dict(self.checkpoints.get(CALLS_LEDGER) or {})
        if ledger.get(key) == function:
            return key
        ledger[key] = function
        self.checkpoints[CALLS_LEDGER] = ledger
        try:
            self._persist(f"call ledger for {function}")
        except Exception:
            # The call still gets its key — the provider will persist the
            # reply and this attempt will read it back. Only the sweep's
            # ability to find it later is lost.
            logger.warning(
                "task %s (%s): the call ledger for %s was not persisted; a "
                "reply lost after this point will not be recoverable by the "
                "deadline sweep", self.id, self.kind, function, exc_info=True,
            )
        return key


def current_task() -> "TaskContext | None":
    """The task this thread is executing, or None outside a handler."""
    return _current_task.get()


def reply_key_for(name: str, payload: dict) -> str:
    """Name this Function call so a lost reply can be collected later.

    Empty outside a task handler: a caller with no retry ladder has nothing
    to come back with, and persisting an answer nobody will ask for again
    would leave a copy of it in the bucket for the TTL.
    """
    task = _current_task.get()
    if task is None:
        return ""
    return task.name_call(name, payload)


def recoverable_replies(record) -> list[tuple[str, str]]:
    """``(function, reply_key)`` of this task's calls that are ALREADY answered.

    The question the deadline sweep has to ask before it buries paid work:
    is there a finished result on the shelf that this task never heard
    about? Never raises — a store that cannot be reached answers "no", and
    the sweep proceeds as it always did.
    """
    ledger = (getattr(record, "checkpoints", None) or {}).get(CALLS_LEDGER) or {}
    if not ledger:
        return []
    from . import overflow

    waiting: list[tuple[str, str]] = []
    for key, function in ledger.items():
        try:
            if overflow.durable_reply_exists(str(function), str(key)):
                waiting.append((str(function), str(key)))
        except Exception:  # pragma: no cover - the helper already guards itself
            logger.debug("comm: durable reply probe failed", exc_info=True)
    return waiting


def discard_replies(record) -> None:
    """Drop the persisted replies of a finished task. Best effort.

    Same rule as the checkpoint objects: a completed task's answers have a
    permanent home now, and a second verbatim copy under no row of any
    table is a copy no erasure sweep would find.
    """
    ledger = (getattr(record, "checkpoints", None) or {}).get(CALLS_LEDGER) or {}
    if not ledger:
        return
    from . import overflow

    for key, function in ledger.items():
        overflow.discard_durable_reply(str(function), str(key))


def checkpoint(name: str, value: Any = True) -> None:
    """Record a completed step of the running task. See :class:`TaskContext`."""
    task = _current_task.get()
    if task is None:
        raise NoCurrentTask(
            f"checkpoint({name!r}) was called outside a task handler. "
            "Checkpoints live on a task row; there is nothing to write to "
            "here. Call it from the handler registered with @task_handler."
        )
    task.checkpoint(name, value)


def resume(name: str, default: Any = None) -> Any:
    """What an earlier attempt of the running task recorded for *name*."""
    task = _current_task.get()
    if task is None:
        raise NoCurrentTask(
            f"resume({name!r}) was called outside a task handler."
        )
    return task.resume(name, default)


def _checkpoint_inline_max() -> int:
    return int(comm_setting("CHECKPOINT_INLINE_MAX_BYTES", 65536) or 0)


def _encode_checkpoint(kind: str, name: str, value: Any) -> Any:
    """*value* as it is stored: inline JSON, or a reference to it."""
    import json

    blob = json.dumps(value, default=str)
    inline_max = _checkpoint_inline_max()
    if not inline_max or len(blob.encode()) <= inline_max:
        return json.loads(blob)

    from . import overflow

    try:
        ref = overflow.store_frame(
            blob.encode(), function=f"task.{kind}.{name}", direction="checkpoint"
        )
    except Exception:
        # No store, or the store refused. The row carries it anyway: a
        # JSONField holds it, it is merely large. Better a fat row than a
        # step re-run at a provider's price.
        logger.warning(
            "task %s: checkpoint %r is %d bytes and no overflow store took "
            "it — storing it inline on the row",
            kind, name, len(blob), exc_info=True,
        )
        return json.loads(blob)
    return {overflow.REFERENCE_FIELD: ref}


def _decode_checkpoint(entry: Any, kind: str, name: str, default: Any) -> Any:
    import json

    from . import overflow

    ref = overflow.reference_in(entry)
    if ref is None:
        return entry
    try:
        # consume=False: every attempt must be able to read it again. This
        # object is the one thing in the overflow store that is not a
        # postbox — it is cleared when the task succeeds instead.
        raw = overflow.dereference(ref, function=f"task.{kind}.{name}", consume=False)
        return json.loads(raw.decode())
    except Exception:
        logger.warning(
            "task %s: checkpoint %r could not be read back; the step will be "
            "repeated", kind, name, exc_info=True,
        )
        return default


def _clear_checkpoints(record) -> None:
    """Drop a finished task's ledger, and the objects it referenced.

    Kept until success on purpose: a parked task's checkpoints are the
    record of how far it got, and an operator re-running it by hand wants
    them. They are dropped the moment the task is DONE, because a completed
    task's intermediate values are a second copy of data that already has a
    permanent home.
    """
    checkpoints = record.checkpoints or {}
    if not checkpoints:
        return
    from . import overflow

    discard_replies(record)
    store = None
    try:
        store = overflow.get_store()
    except Exception:  # pragma: no cover
        pass
    if store is not None:
        for entry in checkpoints.values():
            ref = overflow.reference_in(entry)
            if ref:
                try:
                    store.delete(str(ref.get("key") or ""))
                except Exception:
                    logger.debug(
                        "comm: checkpoint object %s not discarded",
                        ref.get("key"), exc_info=True,
                    )
    record.checkpoints = {}


class TaskNotRegistered(CommError):
    """No local handler owns this task kind."""


class TaskNotFound(CommError):
    """Unknown task_id."""


def task_handler(kind: str) -> Callable:
    """Decorator: register the single executor for task *kind*."""

    def decorator(fn: Callable[[dict], Any]) -> Callable[[dict], Any]:
        register_task(kind, fn)
        return fn

    return decorator


def register_task(kind: str, fn: Callable[[dict], Any]) -> None:
    existing = _handlers.get(kind)
    if existing is not None and existing is not fn:
        raise ValueError(f"task kind '{kind}' already registered by {existing!r}")
    _handlers[kind] = fn


def registered_kinds() -> list[str]:
    return sorted(_handlers)


def clear_handlers() -> None:
    """Tests only."""
    _handlers.clear()


@dataclass
class TaskStatus:
    """Snapshot of a task's state.

    Attributes:
        task_id: UUID string. Example: "6f1f..."
        kind: Task name. Example: llm.summarize
        state: pending | running | done | failed
        result: Handler return value (done only)
        error: repr of the last failure
        attempts: Executions so far
    """

    task_id: str
    kind: str
    state: str
    result: Any = None
    error: str = ""
    attempts: int = 0


def start(
    kind: str,
    payload: dict | None = None,
    *,
    max_attempts: int = 3,
    deadline_seconds: int | None = None,
    correlation_id: str = "",
    callback: str = "",
    dedupe_key: str = "",
) -> str:
    """Create the task and announce it. Returns task_id immediately.

    Inside transaction.atomic() the record and its requested-event commit
    (or roll back) with the caller's changes.

    *dedupe_key* makes the call idempotent: while a task with that key is
    still PENDING or RUNNING, a second ``start()`` returns the FIRST
    task's id and creates nothing. This is the difference between a
    double-clicked publish costing one vision draft and costing two —
    priced surfaces make "the caller retried" a line on an invoice, and
    the caller is often a redelivered message rather than a person.

    The key is deliberately released once the task reaches DONE or
    FAILED: it deduplicates work IN FLIGHT, and does not claim to
    remember forever that some payload was ever run. A caller that needs
    "exactly once, ever" owns a unique constraint on its own table —
    that is a business fact, and this table is a journal.
    """
    from django.db import IntegrityError, transaction
    from django.utils import timezone

    from ..django.taskstore.models import TaskRecord
    from .actions import mutate_and_emit

    deadline = None
    if deadline_seconds:
        from datetime import timedelta

        deadline = timezone.now() + timedelta(seconds=deadline_seconds)

    if dedupe_key:
        live = (
            TaskRecord.objects.filter(
                dedupe_key=dedupe_key,
                state__in=[TaskRecord.PENDING, TaskRecord.RUNNING],
            )
            .values_list("pk", flat=True)
            .first()
        )
        if live is not None:
            logger.info(
                "task %s (%s) already live for dedupe_key=%s — reusing it",
                live, kind, dedupe_key,
            )
            return str(live)

    # Record + requested-event are one transaction (joining the caller's
    # atomic block when present): a task must never exist unannounced, nor
    # be announced without existing.
    try:
        with mutate_and_emit() as emit_event:
            record = TaskRecord.objects.create(
                kind=kind,
                payload=payload or {},
                max_attempts=max_attempts,
                deadline=deadline,
                correlation_id=correlation_id,
                callback=callback,
                dedupe_key=dedupe_key,
            )
            emit_event(
                TASK_REQUESTED,
                {"task_id": str(record.pk), "kind": kind},
                key=correlation_id or str(record.pk),
            )
    except IntegrityError:
        # Two callers raced past the SELECT above. The partial unique index
        # is the arbiter — one insert wins, the loser reads the winner's id
        # rather than surfacing a database error for what is, from the
        # caller's side, the idempotency it asked for.
        if not dedupe_key:
            raise
        with transaction.atomic():
            live = (
                TaskRecord.objects.filter(
                    dedupe_key=dedupe_key,
                    state__in=[TaskRecord.PENDING, TaskRecord.RUNNING],
                )
                .values_list("pk", flat=True)
                .first()
            )
        if live is None:  # pragma: no cover - the winner finished instantly
            raise
        logger.info(
            "task %s (%s) won the dedupe_key=%s race — reusing it",
            live, kind, dedupe_key,
        )
        return str(live)

    if comm_setting("TASK_DISPATCH", "action") == "inline":
        # Tests/scripts: run right here, synchronously, via the inline
        # executor path. The emitted event above stays (outbox audit
        # trail); its redelivery is a no-op — the record is no longer
        # PENDING.
        execute(str(record.pk))
    return str(record.pk)


def status(task_id: str) -> TaskStatus:
    from ..django.taskstore.models import TaskRecord

    record = TaskRecord.objects.filter(pk=task_id).first()
    if record is None:
        raise TaskNotFound(f"no task {task_id!r}")
    return TaskStatus(
        task_id=str(record.pk),
        kind=record.kind,
        state=record.state,
        result=record.result,
        error=record.error,
        attempts=record.attempts,
    )


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def handle_task_requested(event) -> None:
    """Framework subscriber for ``task.requested`` (wired by the taskstore
    app). Kinds not registered in this process belong to another service —
    silently skipped.

    The announcer's service travels with the dispatch: a task row lives in
    the taskstore of the service that started it, and on a shared bus every
    service that registers the kind hears the announcement — including one
    whose database has never held that row (see :func:`_no_such_row`).
    """
    kind = event.payload.get("kind", "")
    task_id = event.payload.get("task_id", "")
    if not task_id or kind not in _handlers:
        return
    _dispatch(task_id, announced_by=getattr(event, "service", "") or "", kind=kind)


def _dispatch(task_id: str, *, announced_by: str = "", kind: str = "") -> None:
    executor = comm_setting("TASK_EXECUTOR", "inline")
    if executor == "inline":
        execute(task_id, announced_by=announced_by, kind=kind)
        return
    if executor == "celery":
        if _celery_execute is None:
            # Configured for celery, celery not installed. Left as an
            # AttributeError on None this surfaced as
            # `'NoneType' object has no attribute 'delay'` from inside an
            # action handler — a message that names neither the setting nor
            # the missing package, on a path whose failure mode is "no task
            # ever runs again". Say which knob is wrong.
            raise CommError(
                "STAPEL_COMM['TASK_EXECUTOR'] = 'celery' but celery is not "
                "installed in this process. Install it (or the host's "
                "[celery] extra), or set TASK_EXECUTOR to 'inline'."
            )
        _celery_execute.delay(task_id, announced_by=announced_by, kind=kind)
        return
    from django.utils.module_loading import import_string

    import_string(executor)(task_id)


try:  # celery executor is optional
    from celery import shared_task

    @shared_task(name="stapel_core.comm.tasks.execute")
    def _celery_execute(task_id: str, announced_by: str = "", kind: str = "") -> None:
        execute(task_id, announced_by=announced_by, kind=kind)

except ImportError:  # pragma: no cover
    _celery_execute = None


#: DLQ reason for an announcement this service made about a row it does
#: not have. Alert on ``bus_dlq_total{reason="orphan"}``.
REASON_ORPHAN = "orphan"


def _no_such_row(task_id: str, *, announced_by: str, kind: str) -> None:
    """An announcement arrived for a task id that matches NO ROW here.

    Two situations produce it, and they must not share a log line:

    * **Another service's task.** Services share one bus and separate
      databases. A recordings service starts ``llm.transcribe`` in ITS
      taskstore and executes it through a bridge; the agent service, which
      registers the same kind, hears the same announcement and finds
      nothing — because there is nothing to find. Measured on a client
      fleet: 32 ERROR lines a week, one per transcription, every one of
      them about a task that was running fine next door. That is not an
      error in this service; it is the topology. Logged at INFO and
      skipped: the announcer executes its own row.

    * **This service's own announcement.** An announcement leaves the
      outbox only after the row committed (``comm/actions.py``:
      ``on_commit``), so a missing own row means it was deleted while in
      flight, or this consumer is connected to a database other than the
      one the announcer wrote to. Redelivery cannot repair either. Parked
      in the DLQ series a deployment already alerts on, with its own
      reason, and logged as the error it is.

    An announcement with no service attribution (a hand-built event, an
    ``execute()`` called directly) cannot be told apart from the second
    case and is treated as it.
    """
    from .config import service_name

    own = service_name()
    if announced_by and own and announced_by != own:
        logger.info(
            "comm: task %s (%s) was announced by service %r and has no row in "
            "this service's (%r) taskstore — it is that service's task, in "
            "that service's database, and that service executes it. Skipped.",
            task_id, kind or "?", announced_by, own,
        )
        return
    logger.error(
        "comm: task %s (%s) was announced by this service (%r) but no such "
        "row exists in its taskstore — the announcement cannot be recovered "
        "by redelivery: the outbox publishes only after the row committed, "
        "so the row was deleted in flight or this consumer reads a database "
        "the announcer did not write to. Parked: "
        "bus_dlq_total{topic=\"task.%s\", reason=\"%s\"}.",
        task_id, kind or "?", announced_by or own or "", kind or "unknown",
        REASON_ORPHAN,
    )
    _park_in_dlq(kind or "unknown", REASON_ORPHAN)


def execute(task_id: str, *, announced_by: str = "", kind: str = "") -> None:
    """Claim and run one task. Safe under at-least-once redelivery: only a
    PENDING record whose backoff has expired can be claimed.

    *announced_by* / *kind* describe the announcement that led here (the
    framework subscriber passes them); they matter only when no row
    matches — see :func:`_no_such_row`.
    """
    from django.core.exceptions import ValidationError
    from django.db import transaction
    from django.db.models import Q
    from django.utils import timezone

    from ..django.taskstore.models import TaskRecord

    with transaction.atomic():
        record = (
            TaskRecord.objects.select_for_update()
            .filter(pk=task_id, state=TaskRecord.PENDING)
            .filter(Q(not_before__isnull=True) | Q(not_before__lte=timezone.now()))
            .first()
        )
        if record is None:
            # Either somebody else claimed it, or its backoff has not
            # expired. Both are ordinary: leave the row PENDING and let the
            # sweep re-announce it when it comes due. Sleeping here instead
            # would hold a worker hostage to a provider outage.
            #
            # A task id that matches NO ROW is not ordinary — unless it is
            # another service's row. Never silent either way.
            if not TaskRecord.objects.filter(pk=task_id).exists():
                _no_such_row(task_id, announced_by=announced_by, kind=kind)
            return
        record.state = TaskRecord.RUNNING
        record.attempts += 1
        record.started_at = timezone.now()
        record.save(update_fields=["state", "attempts", "started_at"])

    _metric("counter", TASK_STARTED_METRIC, labels={"kind": record.kind})

    handler = _handlers.get(record.kind)
    if handler is None:  # requested-event routed here by mistake
        _park(record, "no local handler", reason=TaskRecord.REASON_NO_HANDLER)
        return

    started = time.monotonic()
    context = TaskContext(
        id=str(record.pk),
        kind=record.kind,
        attempts=record.attempts,
        checkpoints=dict(record.checkpoints or {}),
    )
    token = _current_task.set(context)
    try:
        result = handler(record.payload)
    except ValidationError as exc:
        # The handler decoded the payload, reached working code, and that
        # code refused its VALUES. Retrying reproduces the refusal exactly,
        # three times, and on a priced surface bills for all three. Park it
        # on the first refusal with a reason that says which kind of broken
        # this is — the same rule Actions have followed since 0.53, now
        # applied to the primitive that actually calls the paid provider.
        logger.warning(
            "task %s (%s) refused its payload — parking unprocessable, not retrying",
            task_id, record.kind,
        )
        _observe_duration(record.kind, started)
        _park(record, repr(exc)[:2000], reason=TaskRecord.REASON_UNPROCESSABLE)
        return
    except FunctionPayloadTooLarge as exc:
        # The handler's work is DONE and PAID FOR, and the answer does not
        # fit one broker message. Retrying re-runs the paid work and
        # produces a reply of the same size — the ValidationError rule three
        # lines above, on the failure that bills the most.
        #
        # Measured, on the owner's stand (2026-09-09): one 148-minute
        # recording transcribed SIX times at the STT provider — three task
        # attempts inside each of two stage retries — for a reply that was
        # 8 637 982 bytes against a cap of 8 388 608 every single time. 75%
        # of a 23 736-credit quota went to retries that delivered nothing.
        #
        # The size belongs in the parked record, not only in a log line on
        # another host: it is the number that says which knob to turn.
        logger.error(
            "task %s (%s): the reply does not fit the transport (%d bytes "
            "over a %d-byte cap) — parking unprocessable, not retrying. "
            "Retrying would repeat the work that has already been done and "
            "paid for, with the same result.",
            task_id, record.kind, exc.size, exc.limit,
        )
        _observe_duration(record.kind, started)
        _park(record, repr(exc)[:2000], reason=TaskRecord.REASON_UNPROCESSABLE)
        return
    except FunctionNotRegistered as exc:
        # Nobody received the request: no work was done, nothing billed.
        # Usually the serving worker is restarting; give it the grace
        # attempts (TASK_UNANSWERED_RETRIES) on top of max_attempts.
        _observe_duration(record.kind, started)
        grace = max(int(comm_setting("TASK_UNANSWERED_RETRIES", 3) or 0), 0)
        if record.attempts < record.max_attempts + grace:
            logger.warning(
                "task %s (%s) attempt %s found no responder — retrying: %s",
                task_id, record.kind, record.attempts, exc,
            )
            _requeue(record, repr(exc)[:2000])
        else:
            logger.error(
                "task %s (%s) found no responder after %s attempt(s) — parking",
                task_id, record.kind, record.attempts,
            )
            _park(record, repr(exc)[:2000], reason=TaskRecord.REASON_HANDLER)
        return
    except Exception as exc:
        logger.exception("task %s (%s) failed", task_id, record.kind)
        _observe_duration(record.kind, started)
        if record.attempts < record.max_attempts:
            _requeue(record, repr(exc)[:2000])
        else:
            _park(record, repr(exc)[:2000], reason=TaskRecord.REASON_HANDLER)
        return
    finally:
        # Every exit above returns; the ambient task must not outlive any of
        # them, or the next handler on this thread would write into the
        # previous task's ledger.
        _current_task.reset(token)

    _observe_duration(record.kind, started)

    from .actions import mutate_and_emit

    # The handler wrote its ledger through the CONTEXT, with an UPDATE that
    # this in-memory row never saw: `record` was loaded at claim time and has
    # been stale ever since. Clearing from the stale copy emptied the column
    # and left every object it referenced in the bucket.
    record.checkpoints = context.checkpoints
    finished_at = timezone.now()
    # DONE state + completed-event commit together, and only while this
    # worker still holds the claim (see _claim).
    with mutate_and_emit() as emit_event:
        accepted = _claim(record).update(
            state=TaskRecord.DONE,
            result=result,
            error="",
            finished_at=finished_at,
            checkpoints={},
        )
        if accepted:
            # The ledger's whole purpose was to get here without paying
            # twice; past here it is a second copy of values that now have a
            # permanent home. A late result keeps it: the paid replies stay
            # recoverable for whichever outcome stands.
            _clear_checkpoints(record)
            emit_event(
                TASK_COMPLETED,
                {
                    "task_id": str(record.pk),
                    "kind": record.kind,
                    "correlation_id": record.correlation_id,
                },
                key=record.correlation_id or str(record.pk),
            )
    if not accepted:
        _late_outcome(record, TaskRecord.DONE)
        return
    record.state = TaskRecord.DONE
    record.result = result
    record.error = ""
    record.finished_at = finished_at
    _metric("counter", TASK_COMPLETED_METRIC, labels={"kind": record.kind})
    _run_callback(record)


def _claim(record):
    """The row, as long as THIS attempt still owns it.

    The claim token is ``(RUNNING, attempts)`` as written by the claim in
    :func:`execute`. Every transition out of a claimed run is a conditional
    UPDATE on it, so exactly one of the parties that may finish a task — the
    worker, a deadline sweep, a second sweep, a newer attempt after recovery —
    decides its outcome and announces it; the others find no row to update.
    """
    return type(record).objects.filter(
        pk=record.pk, state=record.RUNNING, attempts=record.attempts
    )


def _late_outcome(record, outcome: str) -> None:
    """An attempt finished after its claim was taken from it.

    The outcome already decided stands: the row is not rewritten, nothing is
    announced and no callback runs — subscribers may already have acted on
    the first outcome (a compensation after ``task.failed``), and a second,
    contradicting one cannot be taken back. The late outcome is a log line
    and ``comm_task_late_outcome_total{kind, outcome}``; the replies this
    attempt paid for stay in the overflow store under the task's call ledger,
    where a re-run (or the deadline sweep's recovery) reads them back.
    """
    current = (
        type(record).objects.filter(pk=record.pk)
        .values("state", "attempts", "failure_reason")
        .first()
    ) or {}
    logger.error(
        "task %s (%s): attempt %s finished %s after losing its claim — the "
        "row is %s (attempt %s, reason %r) and keeps that outcome; this "
        "result is not recorded and announces nothing",
        record.pk, record.kind, record.attempts, outcome,
        current.get("state", "deleted"), current.get("attempts"),
        current.get("failure_reason", ""),
    )
    _metric(
        "counter",
        TASK_LATE_OUTCOME_METRIC,
        labels={"kind": record.kind, "outcome": outcome},
    )


def _observe_duration(kind: str, started: float) -> None:
    _metric(
        "histogram",
        TASK_DURATION_METRIC,
        time.monotonic() - started,
        labels={"kind": kind},
    )


def retry_delay_for(attempt: int) -> float:
    """Backoff for the next attempt, per this deployment's ladder.

    Exposed so a host can assert what its own configuration produces, and
    so the value is computed in ONE place rather than at each transition.
    """
    return retry_delay(
        attempt,
        base=float(comm_setting("TASK_RETRY_BACKOFF_BASE", DEFAULT_BASE_SECONDS)),
        cap=float(comm_setting("TASK_RETRY_BACKOFF_CAP", DEFAULT_CAP_SECONDS)),
    )


def _requeue(record, error: str) -> None:
    """Handled-failure transition: back to PENDING, held for a jittered
    backoff, and re-announced atomically (the re-announce rides the outbox
    so the retry survives crashes).

    The announcement still goes out immediately. It is the RECORD that is
    held: `execute()` will decline to claim it until `not_before` passes,
    and the sweep re-announces it once it comes due. Announcing late instead
    would need a broker that can schedule delivery, which NATS JetStream
    cannot; holding the row needs only a column, and it holds across a
    worker crash, which a sleeping thread does not.
    """
    from datetime import timedelta

    from django.utils import timezone

    from .actions import mutate_and_emit

    delay = retry_delay_for(record.attempts)
    not_before = timezone.now() + timedelta(seconds=delay)

    with mutate_and_emit() as emit_event:
        accepted = _claim(record).update(
            state=record.PENDING, error=error, not_before=not_before
        )
        if accepted:
            emit_event(TASK_REQUESTED, {"task_id": str(record.pk), "kind": record.kind})
    if not accepted:
        _late_outcome(record, "retry")
        return

    _metric("counter", TASK_RETRIED_METRIC, labels={"kind": record.kind})
    logger.info(
        "task %s (%s) attempt %s/%s failed — retrying in %.1fs",
        record.pk, record.kind, record.attempts, record.max_attempts, delay,
    )


def _park(record, error: str, *, reason: str = "") -> None:
    from django.utils import timezone

    from .actions import mutate_and_emit

    finished_at = timezone.now()
    with mutate_and_emit() as emit_event:
        accepted = _claim(record).update(
            state=record.FAILED,
            error=error,
            failure_reason=reason,
            finished_at=finished_at,
        )
        if accepted:
            emit_event(
                TASK_FAILED,
                {
                    "task_id": str(record.pk),
                    "kind": record.kind,
                    "error": error,
                    "reason": reason,
                    "correlation_id": record.correlation_id,
                },
                key=record.correlation_id or str(record.pk),
            )
    if not accepted:
        _late_outcome(record, record.FAILED)
        return
    record.state = record.FAILED
    record.error = error
    record.failure_reason = reason
    record.finished_at = finished_at
    _metric(
        "counter",
        TASK_FAILED_METRIC,
        labels={"kind": record.kind, "reason": reason or "unrecorded"},
    )
    _park_in_dlq(record.kind, reason or "handler")
    _run_callback(record)


def _run_callback(record) -> None:
    if not record.callback:
        return
    from .functions import call

    try:
        call(
            record.callback,
            {
                "task_id": str(record.pk),
                "kind": record.kind,
                "state": record.state,
                "result": record.result,
                "error": record.error,
            },
        )
    except Exception:
        logger.exception(
            "task %s callback %s failed", record.pk, record.callback
        )


__all__ = [
    "start",
    "status",
    "task_handler",
    "register_task",
    "registered_kinds",
    "execute",
    "retry_delay_for",
    "TaskStatus",
    "TaskNotFound",
    "TaskNotRegistered",
    "TASK_REQUESTED",
    "TASK_COMPLETED",
    "TASK_FAILED",
    "TASK_STARTED_METRIC",
    "TASK_COMPLETED_METRIC",
    "TASK_RETRIED_METRIC",
    "TASK_FAILED_METRIC",
    "TASK_DURATION_METRIC",
    "TASK_LATE_OUTCOME_METRIC",
]
