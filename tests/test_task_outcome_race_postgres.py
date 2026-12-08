"""Worker and deadline sweep race on real PostgreSQL: one terminal outcome.

Two threads, two connections, released together by a barrier: the worker
finishes a task whose deadline has passed while the sweep fails it. Whatever
order the database serialises them in, exactly one of ``task.completed`` /
``task.failed`` is announced and it matches the row's final state.
"""
from __future__ import annotations

import os
import random
import threading
import time

import pytest
from django.core.management import call_command
from django.db import connections
from django.utils import timezone

from stapel_core.comm import tasks
from stapel_core.django.taskstore.models import TaskRecord

pytestmark = pytest.mark.skipif(
    not os.environ.get("STAPEL_TEST_DATABASE_URL", "").startswith("postgres"),
    reason="needs a real Postgres (two connections racing on one row)",
)


@pytest.fixture
def world(settings, monkeypatch):
    settings.STAPEL_COMM = {
        "OUTBOX_ENABLED": False,
        "ACTION_TRANSPORT": "inprocess",
        "VALIDATE_SCHEMAS": False,
        "TASK_RETRY_BACKOFF_BASE": 0,
    }
    emitted: list[str] = []
    lock = threading.Lock()

    def deliver(event):
        with lock:
            emitted.append(event.event_type)

    monkeypatch.setattr("stapel_core.comm.actions.deliver", deliver)
    monkeypatch.setattr(tasks, "_run_callback", lambda record: None)
    tasks.clear_handlers()
    yield emitted
    tasks.clear_handlers()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("round_", range(20))
def test_worker_vs_sweeper_one_outcome(world, round_):
    row = TaskRecord.objects.create(kind="t.race", deadline=timezone.now(), max_attempts=1)
    start = threading.Barrier(2)

    def handler(payload):
        start.wait()
        time.sleep(random.uniform(0, 0.06))
        return {"ok": True}

    tasks.register_task("t.race", handler)
    errors: list[Exception] = []

    def worker():
        try:
            tasks.execute(str(row.pk))
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            connections.close_all()

    def sweeper():
        try:
            start.wait()
            call_command("sweep_tasks", verbosity=0)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker), threading.Thread(target=sweeper)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not errors, errors

    row.refresh_from_db()
    terminal = [e for e in world if e in (tasks.TASK_COMPLETED, tasks.TASK_FAILED)]
    expected = tasks.TASK_COMPLETED if row.state == TaskRecord.DONE else tasks.TASK_FAILED
    assert terminal == [expected], (terminal, row.state)
