"""stapel_core.eventstore — append-only stream primitive as a core seam.

Several high-volume, append-only streams share one nature — LLM-call ledger,
gateway audit, analytics, delivery logs: written often, read as aggregates,
grow without bound, out of band with business transactions. So they are one
core primitive, not N bespoke tables (docs/data-storage-and-observability.md
§1; docs/studio-design.md §3, three storage contours).

Usage — modules write through the facade, never touching a backend::

    from stapel_core import eventstore

    eventstore.append("llm.call", {"model": "opus", "output": 1200},
                      project="brave-falcon-1042", task="T-001")

    page = eventstore.query("llm.call", limit=100)
    for event in page:
        ...
    if page.has_more:
        page = eventstore.query("llm.call", after=page.cursor)

    rows = eventstore.rollup("llm.call", group_by=["model"],
                             sum_fields=["output"], into="llm_cost")

Design rules:

- **Backend seam** — ``STAPEL_EVENTSTORE["BACKEND"]`` (dotted path); default
  :class:`~stapel_core.eventstore.backends.postgres.PostgresEventStore`.
  Per-stream override via ``STAPEL_EVENTSTORE["ROUTES"]`` (merge-routing by
  stream name). ClickHouse is the documented evolution point — the ABC
  already permits it; it is not implemented here.
- **Buffered writes** — appends batch through a :class:`WriteBuffer`; reads
  flush first, so a caller always sees its own writes.
- **Retention/rollup are settings**, applied by ``manage.py sweep_eventstore``.
- **Write-time de-duplication** — :func:`append_unique` stores an event whose
  ``(stream, source, event_id)`` was already stored at most once
  (``claims.py``); keyless events take the buffered path as before.
"""
from __future__ import annotations

import atexit
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable, Mapping, Sequence

from .base import (
    IDENTITY_FIELDS,
    Cursor,
    Event,
    EventPage,
    EventStore,
    PurgeFiltersUnsupported,
    RekeyUnsupported,
    RollupRow,
    purge_accepts_filters,
    rekey_supported,
)
from .buffer import WriteBuffer

_lock = threading.Lock()
_buffer: WriteBuffer | None = None
_backends: dict[str, EventStore] = {}
_default_backend: EventStore | None = None


def _reset_state(*, setting=None, **kwargs) -> None:
    """Drop the buffer and cached backends on a config change / test override.

    Flushes any buffered events first so a settings swap never silently drops
    writes. Only reacts to eventstore-relevant settings.
    """
    from .conf import eventstore_settings

    if setting is not None and setting != eventstore_settings.namespace \
            and setting not in eventstore_settings.defaults:
        return
    global _buffer, _default_backend
    with _lock:
        buf, _buffer = _buffer, None
        _backends.clear()
        _default_backend = None
    if buf is not None:
        buf.flush()


try:  # keep the singletons honest across override_settings in tests
    from django.test.signals import setting_changed

    setting_changed.connect(_reset_state, weak=False)
except Exception:  # pragma: no cover - Django not importable at import time
    pass


def _load_backend(dotted_or_obj) -> EventStore:
    value = dotted_or_obj
    if isinstance(value, str):
        from django.utils.module_loading import import_string

        value = import_string(value)
    if isinstance(value, type):
        value = value()
    if not isinstance(value, EventStore):
        raise TypeError(
            f"STAPEL_EVENTSTORE backend resolved to {value!r}, "
            "which is not an EventStore"
        )
    return value


def _get_default_backend() -> EventStore:
    global _default_backend
    backend = _default_backend
    if backend is not None:
        return backend
    with _lock:
        if _default_backend is None:
            from .conf import eventstore_settings

            _default_backend = _load_backend(eventstore_settings.BACKEND)
        return _default_backend


def resolve_backend(stream: str) -> EventStore:
    """The backend a *stream* routes to (``ROUTES`` override → default)."""
    from .conf import eventstore_settings

    routes = eventstore_settings.ROUTES or {}
    dotted = routes.get(stream)
    if not dotted:
        return _get_default_backend()
    with _lock:
        backend = _backends.get(stream)
        if backend is None:
            backend = _load_backend(dotted)
            _backends[stream] = backend
        return backend


def _flush_batch(events: Sequence[Event]) -> None:
    """Group a flushed batch by resolved backend and append per backend."""
    by_backend: dict[int, tuple[EventStore, list[Event]]] = {}
    for event in events:
        backend = resolve_backend(event.stream)
        bucket = by_backend.setdefault(id(backend), (backend, []))
        bucket[1].append(event)
    for backend, batch in by_backend.values():
        backend.append_batch(batch)


def _get_buffer() -> WriteBuffer:
    global _buffer
    buffer = _buffer
    if buffer is not None:
        return buffer
    with _lock:
        if _buffer is None:
            from .conf import eventstore_settings

            _buffer = WriteBuffer(
                _flush_batch,
                size=int(eventstore_settings.BUFFER_SIZE),
                interval=float(eventstore_settings.BUFFER_INTERVAL),
                sync=bool(eventstore_settings.BUFFER_SYNC),
            )
        return _buffer


def append(
    stream: str,
    payload: Mapping[str, object] | None = None,
    *,
    ts: datetime | None = None,
    project: str | None = None,
    task: str | None = None,
    container: str | None = None,
) -> None:
    """Buffer one event for *stream*. Flushed by size/interval or ``flush()``."""
    _get_buffer().add(
        Event(
            stream=stream,
            payload=dict(payload or {}),
            ts=ts,
            project=project,
            task=task,
            container=container,
        )
    )


def append_batch(events: Sequence[Event]) -> None:
    """Buffer a batch of pre-built :class:`Event` objects."""
    _get_buffer().extend(events)


def flush() -> None:
    """Force-persist everything buffered (also runs at interpreter exit)."""
    buffer = _buffer
    if buffer is not None:
        buffer.flush()


@dataclass(slots=True)
class UniqueAppend:
    """What :func:`append_unique` did with each event of the batch, by index.

    ``stored`` — written now (keyed events) or buffered (keyless events).
    ``duplicates`` — not stored: the key was already stored, or it repeats an
    earlier event of the same batch.
    """

    stored: list[int] = field(default_factory=list)
    duplicates: list[int] = field(default_factory=list)


def append_unique(
    events: Sequence[Event],
    keys: Sequence[tuple[str, str] | None],
    *,
    now: datetime | None = None,
) -> UniqueAppend:
    """Append *events*, skipping every one whose key is already stored.

    ``keys[i]`` is ``(source, event_id)`` for ``events[i]``, or ``None`` for
    an event that carries no id — those are buffered exactly like
    :func:`append_batch` (nothing to de-duplicate on). The key space is per
    stream: the same ``(source, event_id)`` in another stream, or the same id
    from another source, is a different event.

    The keyed half is ONE transaction on the claim table's database: claim
    the keys (one ``INSERT … ON CONFLICT DO NOTHING RETURNING``), then write
    the newly claimed events THROUGH (not via the buffer) with the default
    backend's INSERT. Called inside the caller's ``transaction.atomic()``, it
    joins that transaction, so an outbox emit next to it commits with it.
    A crash anywhere before the commit leaves neither claim nor row: the
    re-send is stored. A crash after it leaves both: the re-send is a
    duplicate. A claim never outlives its event.

    A stream ROUTED to a backend outside that database (``ROUTES``) is still
    written inside the transaction, before the claims commit: a failed write
    rolls the claims back (never lost), but a crash between that backend's
    write and the commit stores the re-send again — at-least-once there,
    exactly-once on the default backend.

    Concurrent batches with the same key: one transaction claims it, the
    other waits on the unique index and then reports it as a duplicate (or
    claims it, if the first rolled back).

    Isolation: claims assume READ COMMITTED (Django's default). Under
    REPEATABLE READ / SERIALIZABLE the waiting transaction gets a
    serialization failure instead of a duplicate. When this function owns
    the transaction (no ``atomic()`` around the call) it retries once, and
    the retry reports the duplicate; inside a caller's transaction the
    error propagates — retrying is the caller's (the whole transaction must
    be re-run).
    """
    from django.db import DatabaseError, connections, transaction

    from . import claims

    if len(keys) != len(events):
        raise ValueError(
            f"append_unique: {len(events)} events but {len(keys)} keys — one "
            "key (or None) per event"
        )
    first: dict[tuple[str, str, str], int] = {}
    duplicates: list[int] = []
    keyless: list[int] = []
    for index, (event, key) in enumerate(zip(events, keys)):
        if key is None:
            keyless.append(index)
            continue
        source, event_id = key
        triple = (
            claims.check_part(event.stream, "stream"),
            claims.check_part(source, "source"),
            claims.check_part(event_id, "event_id"),
        )
        if triple in first:
            duplicates.append(index)
        else:
            first[triple] = index

    stored: list[int] = []
    if first:
        alias = claims.database_alias()
        reason = claims.unsupported_reason(alias)
        if reason is not None:  # before any SQL: the caller's transaction stays usable
            raise NotImplementedError(f"event id claims: {reason}")
        owns_transaction = not connections[alias].in_atomic_block
        attempts = 2 if owns_transaction else 1
        for attempt in range(attempts):
            new: list[int] = []
            lost: list[int] = []
            try:
                with transaction.atomic(using=alias, savepoint=False):
                    claimed = claims.claim(first, now=now)
                    for triple, index in first.items():
                        (new if triple in claimed else lost).append(index)
                    new.sort()
                    if new:
                        _flush_batch([events[i] for i in new])
            except DatabaseError as exc:
                if attempt + 1 < attempts and claims.is_serialization_failure(exc):
                    continue
                raise
            stored = new
            duplicates.extend(lost)
            break
    if keyless:
        append_batch([events[i] for i in keyless])
    return UniqueAppend(
        stored=sorted(stored + keyless), duplicates=sorted(duplicates)
    )


def claim_event_ids(
    stream: str,
    source: str,
    ids: Iterable[str],
    *,
    now: datetime | None = None,
) -> set[str]:
    """Claim *ids* of *source* in *stream*; return the ids claimed now.

    The primitive under :func:`append_unique`, for a caller that writes the
    events itself. One statement per batch, in the caller's transaction —
    which is the caller's whole obligation: the claim must commit or roll
    back TOGETHER with the write of the events it admits. Claiming in one
    transaction and writing in another (or through the buffer) means a crash
    in between turns every re-send of those events into a "duplicate" of an
    event that was never stored.
    """
    from . import claims

    keys = [(stream, source, event_id) for event_id in ids]
    return {event_id for _, _, event_id in claims.claim(keys, now=now)}


def claims_supported() -> bool:
    """Whether :func:`append_unique` / :func:`claim_event_ids` can run on
    the claim table's database (PostgreSQL, SQLite 3.35+). A consumer asks
    before relying on them; ``stapel_eventstore.W001`` says so at boot."""
    from . import claims

    return claims.supported()


def prune_claims(*, older_than: datetime | None = None) -> int:
    """Delete event id claims older than *older_than* (default: now −
    ``CLAIM_RETENTION_DAYS``); return how many. ``sweep_eventstore`` runs it."""
    from . import claims

    return claims.prune(older_than=older_than)


def query(
    stream: str,
    *,
    after: Cursor | None = None,
    limit: int = 100,
    time_range: tuple[datetime | None, datetime | None] | None = None,
    filters: Mapping[str, object] | None = None,
    reverse: bool = False,
) -> EventPage:
    """Read a page of *stream*. Flushes buffered writes first (read-your-writes).

    ``reverse=True`` reads newest-first; *after* then advances into the past
    (see :meth:`EventStore.query`)."""
    flush()
    return resolve_backend(stream).query(
        stream,
        after=after,
        limit=limit,
        time_range=time_range,
        filters=filters,
        reverse=reverse,
    )


def rollup(
    stream: str,
    *,
    group_by: Sequence[str],
    sum_fields: Sequence[str],
    time_range: tuple[datetime | None, datetime | None] | None = None,
    filters: Mapping[str, object] | None = None,
    into: str | None = None,
) -> list[RollupRow]:
    """Aggregate *stream* by ``group_by``, summing ``sum_fields``."""
    flush()
    return resolve_backend(stream).rollup(
        stream,
        group_by=group_by,
        sum_fields=sum_fields,
        time_range=time_range,
        filters=filters,
        into=into,
    )


def purge(
    stream: str,
    *,
    older_than: datetime | None = None,
    filters: Mapping[str, object] | None = None,
) -> int:
    """Delete raw events of *stream*; return how many were removed.

    Two bounds, at least one required:

    - ``older_than`` — the retention sweep's bound (``ts < older_than``).
    - ``filters`` — identity columns or payload keys, exactly as in
      :func:`query`. This is subject-scoped erasure:
      ``purge("ws.audit", filters={"workspace_id": wid})`` forgets one
      subject's whole history and leaves everybody else's alone.

    Neither bound is refused rather than executed: ``purge(stream)`` reads
    like "purge this stream" and would delete every row it has ever held.

    A backend whose ``purge`` predates ``filters`` raises
    :class:`~stapel_core.eventstore.base.PurgeFiltersUnsupported` when one is
    given — an erasure that silently became a retention sweep is worse than
    an erasure that stopped."""
    if older_than is None and filters is None:
        raise ValueError(
            f"purge({stream!r}) needs a bound: older_than=… (retention) or "
            "filters=… (subject-scoped erasure). Unbounded, this deletes the "
            "whole stream — say so with older_than=timezone.now() if that is "
            "really what you mean."
        )
    flush()
    backend = resolve_backend(stream)
    if not purge_accepts_filters(backend):
        if filters is not None:
            raise PurgeFiltersUnsupported(
                f"event-store backend {type(backend).__name__} cannot purge "
                f"{stream!r} by filters {sorted(filters)} — its purge() takes "
                "only a time bound. Purging by time instead would erase rows "
                "nobody asked about and keep the ones somebody did."
            )
        # Retention still works against a pre-filters backend: don't hand it
        # an argument its signature never had.
        return backend.purge(stream, older_than=older_than)
    return backend.purge(stream, older_than=older_than, filters=filters)


def rekey(
    stream: str,
    *,
    field: str,
    from_value: object,
    to_value: object,
    filters: Mapping[str, object] | None = None,
    batch_size: int = 1000,
) -> int:
    """Move every row of *stream* whose *field* is *from_value* onto
    *to_value*. Returns how many moved.

    The store's one mutation, and the only one it will get. It exists
    because "these two subject keys turn out to be one person" is a fact an
    append-only store cannot express by appending::

        eventstore.rekey("analytics",
                         field="user_hash",
                         from_value=hash_user_id(guest_id),
                         to_value=hash_user_id(survivor_id))

    What it replaces is read-all → append-under-the-new-key → purge-the-old:
    three calls, no transaction across them, run by an at-least-once
    consumer. Interrupted between the append and the purge, that sequence
    leaves one person's history counted twice — permanently, invisibly, in a
    store whose whole job is arithmetic. This is one transaction, so the
    interruption leaves nothing behind.

    Three properties the backend contract requires and this facade relies on:

    - **Atomic** — all matching rows, or none.
    - **Idempotent** — a redelivered ``user.merged`` moves 0 rows the second
      time, because nothing reads *from_value* any more.
    - **Silent** — no event is emitted and no row is appended. A re-key is
      bookkeeping about a fact somebody else already announced; announcing
      it again is how a consumer loop starts.

    *field* resolves the way a filter key does — an identity column when it
    names one (``project``/``task``/``container``), otherwise a payload key.
    *filters* narrows the population exactly as in :func:`query`.

    Refused rather than guessed at:

    - ``from_value``/``to_value`` of ``None`` — "the rows with no subject" is
      not a subject, and "move this subject to nobody" is
      :func:`purge`, which returns an erasure count instead of a move count.
    - equal values — returns 0 without touching the store, so a caller that
      cannot cheaply tell a self-merge from a merge does not have to.

    A backend that does not implement it raises
    :class:`~stapel_core.eventstore.base.RekeyUnsupported` rather than
    falling back to the read-append-purge this replaces."""
    if not isinstance(field, str) or not field:
        raise ValueError(
            f"rekey({stream!r}) needs a field name to move — got {field!r}."
        )
    if from_value is None or to_value is None:
        raise ValueError(
            f"rekey({stream!r}, field={field!r}) needs two real subject keys; "
            f"got from_value={from_value!r}, to_value={to_value!r}. Removing a "
            "subject is purge(filters=…), which counts erasures, not moves."
        )
    if from_value == to_value:
        # A self-merge. Not an error — a consumer often cannot tell one from
        # a real merge without a round trip, and 0 is the honest answer.
        return 0
    flush()
    backend = resolve_backend(stream)
    if not rekey_supported(backend):
        raise RekeyUnsupported(
            f"event-store backend {type(backend).__name__} cannot re-key "
            f"{stream!r} by {field!r} — it does not implement rekey(). Doing "
            "it by hand (read, re-append, purge) is not the same operation: "
            "interrupted, it counts the moved history twice."
        )
    return backend.rekey(
        stream,
        field=field,
        from_value=from_value,
        to_value=to_value,
        filters=filters,
        batch_size=batch_size,
    )


atexit.register(flush)


__all__ = [
    "IDENTITY_FIELDS",
    "Cursor",
    "Event",
    "EventPage",
    "EventStore",
    "PurgeFiltersUnsupported",
    "RekeyUnsupported",
    "RollupRow",
    "UniqueAppend",
    "WriteBuffer",
    "append",
    "append_batch",
    "append_unique",
    "claim_event_ids",
    "claims_supported",
    "flush",
    "purge",
    "prune_claims",
    "purge_accepts_filters",
    "query",
    "rekey",
    "rekey_supported",
    "resolve_backend",
    "rollup",
]
