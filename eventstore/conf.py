"""Settings namespace for the event store (``STAPEL_EVENTSTORE``)."""
from stapel_core.conf import AppSettings

eventstore_settings = AppSettings(
    "STAPEL_EVENTSTORE",
    defaults={
        # Backend seam (replace-style): dotted path to an EventStore subclass
        # (or instance). Default is the zero-infrastructure Postgres backend —
        # a partitionable table that also degrades to a plain table on the
        # SQLite minimal profile. ClickHouse is the documented scale-out point.
        "BACKEND": "stapel_core.eventstore.backends.postgres.PostgresEventStore",
        # Per-stream backend routing (merge-routing by stream name, like
        # bus-routing): {"analytics": "…ClickHouseEventStore", "audit": "…"}.
        # A stream not listed falls back to BACKEND. Values are dotted paths.
        "ROUTES": {},
        # Write buffer: never INSERT per event. Flush when the buffer reaches
        # BUFFER_SIZE rows or when BUFFER_INTERVAL seconds have elapsed since
        # the oldest buffered event (checked on append and on flush()).
        "BUFFER_SIZE": 500,
        "BUFFER_INTERVAL": 5.0,
        # Write-through mode: flush every append immediately. Turn on for
        # tests and low-volume streams where read-your-writes matters more
        # than batching. (Reads always flush first regardless.)
        "BUFFER_SYNC": False,
        # Per-stream raw retention in days: {"delivery": 30, "analytics": 90}.
        # A stream absent here is kept forever and reported by check
        # stapel_eventstore.W004; {"audit": None} keeps it on purpose. Applied
        # by `manage.py sweep_eventstore`.
        "RETENTION": {},
        # Per-stream rollup retention in days (raw retention ≠ rollup
        # retention: rollups are small and usually kept much longer).
        "RETENTION_ROLLUP": {},
        # Time-partition granularity for the Postgres backend: "month" or
        # "day". Structural only outside PostgreSQL (SQLite stays one table).
        "PARTITION_PERIOD": "month",
        # The streams `manage.py audit_trail` reads when asked for a person's
        # cross-module history. Empty (default) = discover by the naming
        # convention every audit stream follows ("audit" or "*.audit") from
        # the default backend. A deployment that routes an audit stream to a
        # separate backend (ROUTES) lists its streams here explicitly —
        # discovery cannot see across backends.
        "AUDIT_STREAMS": [],
        # How long a write-time de-duplication claim (append_unique /
        # claim_event_ids) is kept, in days. It must cover the window in which
        # a sender can still re-send an event: the analytics ingest refuses
        # events older than its MAX_EVENT_AGE_SECONDS (7 days by default), so
        # the same 7 days here. After the window the same id is accepted
        # again. Pruned by `manage.py sweep_eventstore`.
        "CLAIM_RETENTION_DAYS": 7,
    },
    # BACKEND/ROUTES pick which store code runs and where a stream lands —
    # generic names that must never be silently overridden by a stray env var.
    no_env=("BACKEND", "ROUTES"),
)

__all__ = ["eventstore_settings"]
