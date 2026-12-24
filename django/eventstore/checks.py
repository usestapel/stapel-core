"""System checks of the event store's write-time de-duplication (claims).

- ``stapel_eventstore.W001`` — the claim table's database cannot run claims
  (not PostgreSQL, or SQLite older than 3.35): ``append_unique`` /
  ``claim_event_ids`` raise ``NotImplementedError`` at first use. A Warning,
  not an Error: the store itself works there, and a consumer that uses
  claims asks ``eventstore.claims_supported()`` first.
- ``stapel_eventstore.W002`` — ``EventIdClaim`` and ``EventRecord`` route to
  different databases: claim and event row no longer commit together.
- ``stapel_eventstore.W003`` — claims older than twice
  ``CLAIM_RETENTION_DAYS`` exist: nothing runs ``sweep_eventstore`` and the
  claim table grows without bound. One ``EXISTS`` query on the
  ``claimed_at`` index; skipped when the table is not there yet.
- ``stapel_eventstore.I004`` — streams whose raw events are kept for ever
  because ``RETENTION`` does not name them. ``{"stream": None}`` states that
  this is intended, or that another module deletes them by its own setting,
  which this check cannot see. It informs and does not warn: the host has a
  decision to make, not a fault.
- ``stapel_eventstore.W005`` — raw events past their stream's ``RETENTION``
  (plus two days) exist: nothing runs ``sweep_eventstore``.

I004 and W005 see only streams stored in the default table (not a stream
``ROUTES`` sends to another engine).
"""
from datetime import timedelta

from django.core import checks


@checks.register("stapel_eventstore")
def check_claims_engine(app_configs, **kwargs):
    from stapel_core.eventstore import claims

    try:
        reason = claims.unsupported_reason()
    except Exception:  # noqa: BLE001 — a broken DATABASES is reported by Django
        return []
    if reason is None:
        return []
    return [checks.Warning(
        f"event id claims (eventstore.append_unique / claim_event_ids) cannot "
        f"run here: {reason}. Any consumer that de-duplicates through them "
        "fails at its first write.",
        hint="Run the event store on PostgreSQL (or SQLite 3.35+), or turn the "
             "consumer's de-duplication off.",
        id="stapel_eventstore.W001",
    )]


@checks.register("stapel_eventstore")
def check_claims_colocated(app_configs, **kwargs):
    from stapel_core.eventstore import claims

    try:
        split = claims.split_from_events()
    except Exception:  # noqa: BLE001
        return []
    if not split:
        return []
    return [checks.Warning(
        "EventIdClaim and EventRecord route to different databases: a claim "
        "and the event it admits no longer commit in one transaction, so a "
        "crash between them stores the re-send again (at-least-once).",
        hint="Route both models of stapel_eventstore to the same database.",
        id="stapel_eventstore.W002",
    )]


@checks.register("stapel_eventstore")
def check_claims_pruned(app_configs, **kwargs):
    from django.db import DatabaseError
    from django.utils import timezone

    from stapel_core.django.eventstore.models import EventIdClaim
    from stapel_core.eventstore import claims

    try:
        horizon = timezone.now() - 2 * claims.retention()
        stale = (
            EventIdClaim.objects.using(claims.database_alias())
            .filter(claimed_at__lt=horizon).exists()
        )
    except (DatabaseError, Exception):  # noqa: B014 — before migrate, broken config
        return []
    if not stale:
        return []
    return [checks.Warning(
        "event id claims older than twice STAPEL_EVENTSTORE"
        "['CLAIM_RETENTION_DAYS'] exist: nothing runs `manage.py "
        "sweep_eventstore`, and the claim table grows without bound.",
        hint="Schedule `manage.py sweep_eventstore` (cron or celery beat), "
             "daily is enough.",
        id="stapel_eventstore.W003",
    )]


#: A daily sweep leaves rows up to a day past the limit; that is not a fault.
GRACE = timedelta(days=2)
#: Streams looked at per start (one index seek each).
MAX_STREAMS = 50
#: Streams named in a message.
NAMED = 10


def _named(streams) -> str:
    more = len(streams) - NAMED
    return ", ".join(streams[:NAMED]) + (f" and {more} more" if more > 0 else "")


@checks.register("stapel_eventstore")
def check_raw_retention(app_configs, **kwargs):
    from django.utils import timezone

    from stapel_core import eventstore
    from stapel_core.django.db import indexed_distinct
    from stapel_core.django.eventstore.models import EventRecord
    from stapel_core.eventstore.backends.postgres import PostgresEventStore
    from stapel_core.eventstore.conf import eventstore_settings

    undecided, late = [], []
    try:
        retention = eventstore_settings.RETENTION or {}
        now = timezone.now()
        for stream in indexed_distinct(EventRecord.objects.all(), "stream", MAX_STREAMS):
            if not isinstance(eventstore.resolve_backend(stream), PostgresEventStore):
                continue
            if stream not in retention:
                undecided.append(stream)
            elif retention[stream] is not None:
                horizon = now - timedelta(days=float(retention[stream])) - GRACE
                if EventRecord.objects.filter(stream=stream, ts__lt=horizon).exists():
                    late.append(stream)
    except Exception:  # noqa: BLE001 - before migrate, no database, broken config
        return []
    findings = []
    if undecided:
        findings.append(checks.Info(
            "STAPEL_EVENTSTORE['RETENTION'] does not name these streams, so the "
            "event store keeps their raw events, with the payload, for ever: "
            f"{_named(undecided)}.",
            hint="Decide per stream in STAPEL_EVENTSTORE['RETENTION']: days "
                 '({"delivery": 30}), or None where the stream is a record that '
                 'must stay or a module deletes its events itself '
                 '({"audit": None}).',
            id="stapel_eventstore.I004",
        ))
    if late:
        findings.append(checks.Warning(
            "The event store holds raw events past STAPEL_EVENTSTORE"
            f"['RETENTION'] in these streams: {_named(late)}. Nothing runs "
            "`manage.py sweep_eventstore`.",
            hint="Schedule `manage.py sweep_eventstore`: "
                 "get_eventstore_beat_schedule() from "
                 "stapel_core.django.eventstore.beat, or cron. Daily is enough.",
            id="stapel_eventstore.W005",
        ))
    return findings
