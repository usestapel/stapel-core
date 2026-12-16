"""The daily beat entry that re-asserts CDN claims.

A claim is published after commit, so a process that dies between the commit
and the publish (or a broker outage longer than its retention) leaves a row
whose refs nobody claimed. ``manage.py cdn_claims_sync`` re-asserts claims
additively. Two entries:

* daily, over the rows whose ``auto_now`` timestamp is inside the last 72 h —
  cheap, and it catches lost publishes of ordinary writes;
* weekly, a full scan with no window — ``--since`` cannot see a row changed by
  a path that does not bump ``auto_now`` (an ``F()`` update, raw SQL, a
  sanctioned ``claims.update`` that does not set the timestamp).

Neither ever releases anything, so both are independent of the CDN's
unclaimed TTL.

Wire it in::

    from stapel_core.django.cdn.tasks import get_cdn_claims_beat_schedule

    CELERY_BEAT_SCHEDULE = {
        **get_cdn_claims_beat_schedule(),
        ...
    }

Celery is optional: ``manage.py cdn_claims_sync --since 72h`` is a plain
command for cron or a k8s CronJob.
"""
from __future__ import annotations

#: The task name a beat schedule references (stable across refactors).
CLAIMS_SYNC_TASK_NAME = "stapel_core.django.cdn.cdn_claims_sync"

#: Key of the shipped entry; a host overrides the cadence by writing the same
#: key after the splat.
CLAIMS_SYNC_BEAT_KEY = "cdn-claims-sync"

#: Key of the weekly full scan.
CLAIMS_FULL_SYNC_BEAT_KEY = "cdn-claims-sync-full"

CLAIMS_SYNC_INTERVAL_SECONDS = 24 * 60 * 60
CLAIMS_FULL_SYNC_INTERVAL_SECONDS = 7 * 24 * 60 * 60
CLAIMS_SYNC_SINCE = "72h"


def cdn_claims_sync(since: str | None = CLAIMS_SYNC_SINCE) -> None:
    """Re-assert claims of rows written inside *since* (all rows when None)."""
    from django.core.management import call_command

    if since:
        call_command("cdn_claims_sync", since=since)
    else:
        call_command("cdn_claims_sync")


def get_cdn_claims_beat_schedule(
    *,
    seconds: int = CLAIMS_SYNC_INTERVAL_SECONDS,
    since: str = CLAIMS_SYNC_SINCE,
    full_seconds: int = CLAIMS_FULL_SYNC_INTERVAL_SECONDS,
) -> dict:
    """Beat entries for the claim reconcile. Add to ``CELERY_BEAT_SCHEDULE``."""
    return {
        CLAIMS_SYNC_BEAT_KEY: {
            "task": CLAIMS_SYNC_TASK_NAME,
            "schedule": float(seconds),
            "kwargs": {"since": since},
        },
        CLAIMS_FULL_SYNC_BEAT_KEY: {
            "task": CLAIMS_SYNC_TASK_NAME,
            "schedule": float(full_seconds),
            "kwargs": {"since": None},
        },
    }


try:  # pragma: no cover — exercised by whichever profile the host installs
    from celery import shared_task
except ImportError:
    pass
else:
    cdn_claims_sync = shared_task(name=CLAIMS_SYNC_TASK_NAME)(cdn_claims_sync)


__all__ = [
    "CLAIMS_FULL_SYNC_BEAT_KEY",
    "CLAIMS_FULL_SYNC_INTERVAL_SECONDS",
    "CLAIMS_SYNC_BEAT_KEY",
    "CLAIMS_SYNC_INTERVAL_SECONDS",
    "CLAIMS_SYNC_SINCE",
    "CLAIMS_SYNC_TASK_NAME",
    "cdn_claims_sync",
    "get_cdn_claims_beat_schedule",
]
