"""The beat entry that applies event-store retention and prunes claims.

Wire it in::

    from stapel_core.django.eventstore.beat import get_eventstore_beat_schedule

    CELERY_BEAT_SCHEDULE = {
        **get_eventstore_beat_schedule(),
        ...
    }

Raw events are deleted only for streams ``STAPEL_EVENTSTORE["RETENTION"]``
gives a number of days. Celery is optional: ``manage.py sweep_eventstore`` is a
plain command for cron or a k8s CronJob.
"""
from __future__ import annotations

#: The task name a beat schedule references (stable across refactors).
SWEEP_TASK_NAME = "stapel_core.django.eventstore.sweep_eventstore"

#: Key of the shipped entry; a host overrides the cadence by writing the same
#: key after the splat.
SWEEP_BEAT_KEY = "eventstore-sweep"

SWEEP_INTERVAL_SECONDS = 24 * 60 * 60


def sweep_eventstore() -> None:
    """Delete raw events, rollups and claims past their retention."""
    from django.core.management import call_command

    call_command("sweep_eventstore")


def get_eventstore_beat_schedule(*, seconds: int = SWEEP_INTERVAL_SECONDS) -> dict:
    """Beat entry for event-store retention. Add to ``CELERY_BEAT_SCHEDULE``."""
    return {
        SWEEP_BEAT_KEY: {"task": SWEEP_TASK_NAME, "schedule": float(seconds)},
    }


try:  # pragma: no cover — exercised by whichever profile the host installs
    from celery import shared_task
except ImportError:
    pass
else:
    sweep_eventstore = shared_task(name=SWEEP_TASK_NAME)(sweep_eventstore)


__all__ = [
    "SWEEP_BEAT_KEY",
    "SWEEP_INTERVAL_SECONDS",
    "SWEEP_TASK_NAME",
    "get_eventstore_beat_schedule",
    "sweep_eventstore",
]
