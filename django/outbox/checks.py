"""System checks of the outbox (tag ``stapel_outbox``).

- ``E001`` — a retention, parking or stall setting is malformed. The sweep
  refuses to run on it.
- ``I001`` — the host has not chosen a retention, and this process runs a beat
  schedule without the retention sweep.
- ``I002`` — the host has not chosen a retention, and dispatched rows past the
  default one (plus two days) exist.
- ``W003`` — parked rows: events that were given up on.
- ``W004`` — rows due for longer than ``OUTBOX_STALLED_MINUTES``: no relay
  runs, or it does not keep up.
- ``I005`` — ``OUTBOX_RETENTION_STREAMS`` keeps a prefix for ever that no topic
  in the table starts with.

``OUTBOX_RETENTION_DAYS`` in the settings, whatever its value, or any entry in
``OUTBOX_RETENTION_STREAMS`` is a choice and silences I001 and I002. Until then
they inform and do not warn: the host has a decision to make, not a fault.

The checks of rows (I002, W003, W004, I005) read what the running system
produces, so they never stop a start. Without a database (or before
``migrate``) they say nothing.
"""
from __future__ import annotations

from datetime import timedelta

from django.core import checks
from django.core.exceptions import ImproperlyConfigured

from .beat import SWEEP_BEAT_KEY, SWEEP_TASK_NAME

E001_MALFORMED_SETTING = "stapel_outbox.E001"
I001_SWEEP_NOT_SCHEDULED = "stapel_outbox.I001"
I002_RETENTION_NOT_APPLIED = "stapel_outbox.I002"
W003_PARKED_ROWS = "stapel_outbox.W003"
W004_RELAY_BEHIND = "stapel_outbox.W004"
I005_PREFIX_MATCHES_NOTHING = "stapel_outbox.I005"

#: A daily sweep leaves rows up to a day past the limit; that is not a fault.
GRACE = timedelta(days=2)


@checks.register("stapel_outbox")
def check_outbox_settings(app_configs=None, **kwargs):
    from .retention import parking_policy, retention_policy, stalled_after

    findings = []
    for read in (retention_policy, parking_policy, stalled_after):
        try:
            read()
        except ImproperlyConfigured as exc:
            findings.append(checks.Error(
                str(exc),
                hint="Days (or minutes) as a number above 0. None keeps "
                     "dispatched rows, or retries failing ones, for ever.",
                id=E001_MALFORMED_SETTING,
            ))
    return findings


@checks.register("stapel_outbox")
def check_sweep_is_scheduled(app_configs=None, **kwargs):
    from django.conf import settings

    from .retention import retention_is_decided

    if retention_is_decided():
        return []
    schedule = getattr(settings, "CELERY_BEAT_SCHEDULE", None) or {}
    if not schedule or SWEEP_BEAT_KEY in schedule or any(
        isinstance(entry, dict) and entry.get("task") == SWEEP_TASK_NAME
        for entry in schedule.values()
    ):
        return []
    return [checks.Info(
        "This process runs a Celery beat schedule and the outbox retention "
        "sweep is not in it: delivered events stay in the outbox table with "
        "their payload.",
        hint="Run `manage.py sweep_outbox` to see what it would delete, then add "
             "**get_outbox_beat_schedule() from stapel_core.django.outbox.beat to "
             "CELERY_BEAT_SCHEDULE, or run `manage.py sweep_outbox --apply` from "
             'cron. STAPEL_COMM["OUTBOX_RETENTION_DAYS"] = None keeps every row.',
        id=I001_SWEEP_NOT_SCHEDULED,
    )]


@checks.register("stapel_outbox")
def check_outbox_rows(app_configs=None, **kwargs):
    """I002-I005 in one function: with no database it costs one failed query."""
    from django.utils import timezone

    from .retention import (
        expired_groups,
        retention_is_decided,
        retention_policy,
        unmatched_prefixes,
    )
    from .status import backlog, overdue_rows, parked_rows

    findings = []
    try:
        parked = backlog(parked_rows())
        overdue = backlog(overdue_rows())
        policy = retention_policy()
        late = not retention_is_decided() and any(
            queryset.exists()
            for queryset, _ in expired_groups(policy, timezone.now(), grace=GRACE)
        )
        unmatched = [
            prefix for prefix, keep in unmatched_prefixes(policy) if keep is None
        ] if policy.streams else []
    except Exception:  # noqa: BLE001 - before migrate, no database, E001
        return []
    if late:
        findings.append(checks.Info(
            "The outbox holds delivered events, with their payload, past the "
            "default retention, and nothing runs the sweep.",
            hint="`manage.py sweep_outbox` counts them per stream; `--apply` "
                 "deletes them. Choose STAPEL_COMM[\"OUTBOX_RETENTION_DAYS\"] "
                 "(days, or None to keep them) and schedule the sweep: "
                 "get_outbox_beat_schedule() from "
                 "stapel_core.django.outbox.beat, or cron.",
            id=I002_RETENTION_NOT_APPLIED,
        ))
    if parked:
        findings.append(checks.Warning(
            f"The outbox gave up on events: {parked.describe()}. They were not "
            "delivered.",
            hint="`manage.py redrive_outbox` lists them with their last error; "
                 "with ids it sends them again.",
            id=W003_PARKED_ROWS,
        ))
    if overdue:
        findings.append(checks.Warning(
            f"The outbox holds events nobody tried to deliver in time: "
            f"{overdue.describe()}.",
            hint="Is the relay running? `manage.py dispatch_outbox` in a worker, "
                 "or `dispatch_outbox --once` from cron or beat, more often than "
                 'STAPEL_COMM["OUTBOX_STALLED_MINUTES"]. With a running relay: can '
                 "it reach the broker? Its log names the backend that cannot.",
            id=W004_RELAY_BEHIND,
        ))
    if unmatched:
        findings.append(checks.Info(
            'STAPEL_COMM["OUTBOX_RETENTION_STREAMS"] keeps '
            f"{', '.join(map(repr, unmatched))} for ever, and no topic in the "
            "outbox starts with that.",
            hint="Check the spelling before the next `sweep_outbox --apply`: "
                 "events of a misspelled stream fall under the default "
                 "retention. A stream that has no rows yet is reported as well.",
            id=I005_PREFIX_MATCHES_NOTHING,
        ))
    return findings
