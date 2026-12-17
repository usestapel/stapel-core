"""Write-time de-duplication of client event ids — the claim table.

Clients deliver events at least once: a request whose answer never reached
the sender (network error after the write, a page killed with the request in
flight) is sent again with the SAME event id. The guarantee this module
gives: for one stream, an event whose ``(source, event_id)`` is already
stored is not stored again, and the caller learns which events those were.

Why a separate table and not a unique key on the event table:

- On PostgreSQL the event table is partitioned by ``ts``, and a unique index
  on a partitioned table must include the partition key. ``ts`` is not stable
  across a re-send — an ingest that replaces a client clock running ahead
  with server time gives the retry a different ``ts`` — so
  ``UNIQUE (stream, source, event_id, ts)`` misses exactly the duplicates it
  is for.
- Event writes are buffered (``WriteBuffer``): the INSERT runs later, often in
  another thread, so a conflict there could not be reported to the sender.

So ids are claimed in a small UNPARTITIONED table
(:class:`~stapel_core.django.eventstore.models.EventIdClaim`, unique on
``(stream, source, event_id)``) with one ``INSERT … ON CONFLICT DO NOTHING
RETURNING`` per batch, identical SQL on PostgreSQL and SQLite (3.35+).

Atomicity with the append (see :func:`stapel_core.eventstore.append_unique`):
the claim and the INSERT of the newly claimed events run in ONE database
transaction, the events written through rather than buffered. A crash
between the two steps rolls the claim back with the transaction, so the
re-send is accepted as new; a claim can never outlive a lost event.

Retention: a claim only has to outlive the window in which a re-send can
still arrive. :func:`prune` deletes claims older than
``STAPEL_EVENTSTORE["CLAIM_RETENTION_DAYS"]`` (default 7, the analytics
ingest's maximum event age) and runs from ``manage.py sweep_eventstore``.
After the window the same key is accepted again.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Iterable

#: Column width of ``stream``/``source``/``event_id``. Checked here because
#: SQLite does not enforce varchar widths, and truncating would merge two
#: different ids into one (a false duplicate is a lost event).
MAX_KEY_LENGTH = 255

#: Rows per INSERT statement: one statement covers any ingest batch (the
#: analytics default is 500) while staying far below SQLite's 32766 and
#: PostgreSQL's 65535 bind-parameter limits (4 per row).
STATEMENT_ROWS = 1000

Key = tuple[str, str, str]


def _model():
    from stapel_core.django.eventstore.models import EventIdClaim

    return EventIdClaim


def database_alias() -> str:
    """The database the claim table is written to (router-aware).

    The one-transaction guarantee of ``append_unique`` (claim and event row
    commit together) holds only while ``EventIdClaim`` and ``EventRecord``
    route to the SAME database — the default. A router that splits them
    turns it into at-least-once (never lost, a crash between the event write
    and the claim commit stores the re-send again); ``stapel_eventstore.W002``
    warns about that split.
    """
    from django.db import router

    return router.db_for_write(_model()) or "default"


#: Oldest SQLite with ``INSERT … ON CONFLICT DO NOTHING RETURNING``.
MIN_SQLITE = (3, 35, 0)


def unsupported_reason(alias: str | None = None) -> str | None:
    """Why claims cannot run on the claim table's database, or ``None``."""
    from django.db import connections

    connection = connections[alias or database_alias()]
    if connection.vendor == "postgresql":
        return None
    if connection.vendor == "sqlite":
        import sqlite3

        if sqlite3.sqlite_version_info >= MIN_SQLITE:
            return None
        return (
            f"SQLite {sqlite3.sqlite_version} has no INSERT … RETURNING "
            f"(needs {'.'.join(map(str, MIN_SQLITE))}+)"
        )
    return (
        f"the {connection.vendor!r} database backend is not supported (event id "
        "claims need INSERT … ON CONFLICT DO NOTHING RETURNING: PostgreSQL or "
        "SQLite 3.35+)"
    )


def supported(alias: str | None = None) -> bool:
    """Whether claims work on the claim table's database."""
    return unsupported_reason(alias) is None


def split_from_events() -> bool:
    """Whether ``EventIdClaim`` and ``EventRecord`` route to different
    databases (the one-transaction guarantee is then gone)."""
    from django.db import router

    from stapel_core.django.eventstore.models import EventRecord

    events = router.db_for_write(EventRecord) or "default"
    return events != database_alias()


def is_serialization_failure(exc: BaseException) -> bool:
    """A PostgreSQL serialization failure (SQLSTATE 40001)."""
    cause = exc.__cause__ or exc.__context__
    code = getattr(cause, "sqlstate", None) or getattr(cause, "pgcode", None)
    return code == "40001"


def check_part(value, what: str) -> str:
    """A key part as stored: a non-empty string within the column width."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"event id claim: {what} must be a non-empty string, got {value!r}")
    if len(value) > MAX_KEY_LENGTH:
        raise ValueError(
            f"event id claim: {what} is {len(value)} characters, the limit is "
            f"{MAX_KEY_LENGTH}; truncating would merge different ids"
        )
    return value


def claim(keys: Iterable[Key], *, now: datetime | None = None) -> set[Key]:
    """Claim ``(stream, source, event_id)`` keys; return the ones new here.

    One statement for a batch of up to :data:`STATEMENT_ROWS` keys. Runs in
    the caller's transaction: a rollback releases the claims, and a
    concurrent transaction claiming the same key waits on the unique index
    until this one commits (then it gets nothing back) or rolls back (then
    the key is its). Keys are inserted in sorted order so two batches with
    overlapping keys lock them in the same order and cannot deadlock.
    """
    from django.db import connections
    from django.utils import timezone

    unique = sorted({
        (check_part(s, "stream"), check_part(src, "source"), check_part(eid, "event_id"))
        for s, src, eid in keys
    })
    if not unique:
        return set()
    model = _model()
    alias = database_alias()
    connection = connections[alias]
    reason = unsupported_reason(alias)
    if reason is not None:
        raise NotImplementedError(f"event id claims: {reason}")
    quote = connection.ops.quote_name
    table = quote(model._meta.db_table)
    columns = ", ".join(quote(c) for c in ("stream", "source", "event_id", "claimed_at"))
    conflict = ", ".join(quote(c) for c in ("stream", "source", "event_id"))
    returning = ", ".join(quote(c) for c in ("stream", "source", "event_id"))
    claimed_at = connection.ops.adapt_datetimefield_value(now or timezone.now())

    claimed: set[Key] = set()
    with connection.cursor() as cursor:
        for start in range(0, len(unique), STATEMENT_ROWS):
            chunk = unique[start:start + STATEMENT_ROWS]
            values = ", ".join(["(%s, %s, %s, %s)"] * len(chunk))
            params: list = []
            for key in chunk:
                params.extend((*key, claimed_at))
            cursor.execute(
                f"INSERT INTO {table} ({columns}) VALUES {values} "
                f"ON CONFLICT ({conflict}) DO NOTHING RETURNING {returning}",
                params,
            )
            claimed.update((row[0], row[1], row[2]) for row in cursor.fetchall())
    return claimed


def retention() -> timedelta:
    """How long a claim is kept (``CLAIM_RETENTION_DAYS``)."""
    from .conf import eventstore_settings

    return timedelta(days=float(eventstore_settings.CLAIM_RETENTION_DAYS))


def prune(*, older_than: datetime | None = None) -> int:
    """Delete claims made before *older_than* (default: now − retention).

    One ``DELETE … WHERE claimed_at < %s``, served by ``evt_claim_at_idx``.
    A pruned key is accepted again: a re-send arriving after the window is
    stored as a new event.
    """
    from django.utils import timezone

    if older_than is None:
        older_than = timezone.now() - retention()
    deleted, _ = (
        _model().objects.using(database_alias()).filter(claimed_at__lt=older_than).delete()
    )
    return deleted


__all__ = [
    "MAX_KEY_LENGTH",
    "MIN_SQLITE",
    "STATEMENT_ROWS",
    "claim",
    "database_alias",
    "is_serialization_failure",
    "prune",
    "retention",
    "split_from_events",
    "supported",
    "unsupported_reason",
]
