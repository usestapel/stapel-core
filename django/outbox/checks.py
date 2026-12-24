"""System checks of the outbox (tag ``stapel_outbox``).

- ``E001`` — a retention, parking or stall setting is malformed. The sweep
  refuses to run on it.
- ``W001`` — this process runs a beat schedule without the retention sweep.
- ``W002`` — dispatched rows past their retention (plus two days) exist:
  nothing runs the sweep.
- ``W003`` — parked rows: events that were given up on.
- ``W004`` — rows due for longer than ``OUTBOX_STALLED_MINUTES``: no relay
  runs, or it does not keep up.

W002-W004 read rows the running system produces, so they warn and never stop a
start. Without a database (or before ``migrate``) they say nothing.
"""
from __future__ import annotations

from datetime import timedelta

from django.core import checks
from django.core.exceptions import ImproperlyConfigured

from .beat import SWEEP_BEAT_KEY, SWEEP_TASK_NAME

E001_MALFORMED_SETTING = "stapel_outbox.E001"
W001_SWEEP_NOT_SCHEDULED = "stapel_outbox.W001"
W002_RETENTION_NOT_APPLIED = "stapel_outbox.W002"
W003_PARKED_ROWS = "stapel_outbox.W003"
W004_RELAY_BEHIND = "stapel_outbox.W004"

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

    from .retention import retention_policy

    schedule = getattr(settings, "CELERY_BEAT_SCHEDULE", None) or {}
    if not schedule or SWEEP_BEAT_KEY in schedule or any(
        isinstance(entry, dict) and entry.get("task") == SWEEP_TASK_NAME
        for entry in schedule.values()
    ):
        return []
    try:
        policy = retention_policy()
    except ImproperlyConfigured:
        return []
    if policy.default is None and all(keep is None for _, keep in policy.streams):
        return []
    return [checks.Warning(
        "This process runs a Celery beat schedule and the outbox retention "
        "sweep is not in it: delivered events stay in the outbox table with "
        "their payload.",
        hint="Run `manage.py sweep_outbox` to see what it would delete, then add "
             "**get_outbox_beat_schedule() from stapel_core.django.outbox.beat to "
             "CELERY_BEAT_SCHEDULE, or run `manage.py sweep_outbox --apply` from "
             'cron. STAPEL_COMM["OUTBOX_RETENTION_DAYS"] = None keeps every row.',
        id=W001_SWEEP_NOT_SCHEDULED,
    )]


@checks.register("stapel_outbox")
def check_outbox_rows(app_configs=None, **kwargs):
    """W002-W004 in one function: with no database it costs one failed query."""
    from django.utils import timezone

    from .retention import expired_groups, retention_policy
    from .status import backlog, overdue_rows, parked_rows

    findings = []
    try:
        parked = backlog(parked_rows())
        overdue = backlog(overdue_rows())
        late = any(
            queryset.exists()
            for queryset, _ in expired_groups(
                retention_policy(), timezone.now(), grace=GRACE
            )
        )
    except Exception:  # noqa: BLE001 - before migrate, no database, E001
        return []
    if late:
        findings.append(checks.Warning(
            "The outbox holds delivered events past their retention "
            '(STAPEL_COMM["OUTBOX_RETENTION_DAYS"]): nothing runs the sweep.',
            hint="`manage.py sweep_outbox` counts them per stream; `--apply` "
                 "deletes them. Schedule it: get_outbox_beat_schedule() from "
                 "stapel_core.django.outbox.beat, or cron.",
            id=W002_RETENTION_NOT_APPLIED,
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
                 'STAPEL_COMM["OUTBOX_STALLED_MINUTES"].',
            id=W004_RELAY_BEHIND,
        ))
    return findings
