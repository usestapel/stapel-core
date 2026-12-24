"""The beat entry that applies outbox retention.

Wire it in, after a look at ``manage.py sweep_outbox`` (it only counts)::

    from stapel_core.django.outbox.beat import get_outbox_beat_schedule

    CELERY_BEAT_SCHEDULE = {
        **get_outbox_beat_schedule(),
        ...
    }

Celery is optional: ``manage.py sweep_outbox --apply`` is a plain command for
cron or a k8s CronJob. The entry does not deliver events; that is the relay,
``manage.py dispatch_outbox``.
"""
from __future__ import annotations

#: The task name a beat schedule references (stable across refactors).
SWEEP_TASK_NAME = "stapel_core.django.outbox.sweep_outbox"

#: Key of the shipped entry; a host overrides the cadence by writing the same
#: key after the splat.
SWEEP_BEAT_KEY = "comm-outbox-sweep"

#: Hourly: each run deletes little, and a beat that restarts on every deploy
#: still gets to it (an interval entry starts over with a lost schedule file).
SWEEP_INTERVAL_SECONDS = 60 * 60


def sweep_outbox() -> None:
    """Delete dispatched rows past retention."""
    from django.core.management import call_command

    call_command("sweep_outbox", apply=True)


def get_outbox_beat_schedule(*, seconds: int = SWEEP_INTERVAL_SECONDS) -> dict:
    """Beat entry for outbox retention. Add to ``CELERY_BEAT_SCHEDULE``."""
    return {
        SWEEP_BEAT_KEY: {"task": SWEEP_TASK_NAME, "schedule": float(seconds)},
    }


try:  # pragma: no cover — exercised by whichever profile the host installs
    from celery import shared_task
except ImportError:
    pass
else:
    sweep_outbox = shared_task(name=SWEEP_TASK_NAME)(sweep_outbox)


__all__ = [
    "SWEEP_BEAT_KEY",
    "SWEEP_INTERVAL_SECONDS",
    "SWEEP_TASK_NAME",
    "get_outbox_beat_schedule",
    "sweep_outbox",
]
