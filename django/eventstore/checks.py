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
"""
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
