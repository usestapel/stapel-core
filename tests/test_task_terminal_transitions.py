"""A Task has exactly one accepted terminal outcome.

The worker, the deadline sweep, a second sweep and a newer attempt after a
recovery can all try to finish the same row. Every transition out of a claimed
run is a conditional UPDATE on the claim token ``(state, attempts)``; the
party that loses finds no row to update, writes nothing and announces
nothing. The interleavings are driven deterministically from inside the
handler and from inside the sweep, between its read and its write.
"""
from __future__ import annotations

import pytest
from django.core.management import call_command
from django.utils import timezone

from stapel_core.comm import tasks
from stapel_core.django.taskstore.management.commands import sweep_tasks
from stapel_core.django.taskstore.models import TaskRecord

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(settings, monkeypatch):
    settings.STAPEL_COMM = {
        "OUTBOX_ENABLED": False,
        "ACTION_TRANSPORT": "inprocess",
        "VALIDATE_SCHEMAS": False,
        "TASK_RETRY_BACKOFF_BASE": 0,
    }
    emitted: list[str] = []
    callbacks: list[str] = []
    metrics: list[tuple] = []
    monkeypatch.setattr(
        "stapel_core.comm.actions.deliver", lambda event: emitted.append(event.event_type)
    )
    monkeypatch.setattr(tasks, "_run_callback", lambda record: callbacks.append(record.state))
    monkeypatch.setattr(
        tasks, "_metric", lambda fn, name, *a, **kw: metrics.append((name, kw.get("labels")))
    )
    tasks.clear_handlers()
    yield {"emitted": emitted, "callbacks": callbacks, "metrics": metrics}
    tasks.clear_handlers()


def _terminal(emitted):
    return [e for e in emitted if e in (tasks.TASK_COMPLETED, tasks.TASK_FAILED)]


def _late(metrics):
    return [labels for name, labels in metrics if name == tasks.TASK_LATE_OUTCOME_METRIC]


def test_worker_finishing_after_the_sweep_failed_it_does_not_rewrite(world):
    row = TaskRecord.objects.create(kind="t.slow", deadline=timezone.now())

    def handler(payload):
        call_command("sweep_tasks", verbosity=0)
        assert TaskRecord.objects.get(pk=row.pk).state == TaskRecord.FAILED
        return {"ok": True}

    tasks.register_task("t.slow", handler)
    tasks.execute(str(row.pk))

    row.refresh_from_db()
    assert row.state == TaskRecord.FAILED
    assert row.failure_reason == TaskRecord.REASON_DEADLINE
    assert row.result is None
    assert _terminal(world["emitted"]) == [tasks.TASK_FAILED]
    assert world["callbacks"] == []
    assert _late(world["metrics"]) == [{"kind": "t.slow", "outcome": "done"}]


def test_handler_failing_after_the_sweep_failed_it_does_not_requeue(world):
    row = TaskRecord.objects.create(kind="t.slow", deadline=timezone.now())

    def handler(payload):
        call_command("sweep_tasks", verbosity=0)
        raise RuntimeError("provider down")

    tasks.register_task("t.slow", handler)
    tasks.execute(str(row.pk))

    row.refresh_from_db()
    assert row.state == TaskRecord.FAILED
    assert row.failure_reason == TaskRecord.REASON_DEADLINE
    assert tasks.TASK_REQUESTED not in world["emitted"]
    assert _late(world["metrics"]) == [{"kind": "t.slow", "outcome": "retry"}]


def _between_read_and_write(monkeypatch, action):
    """Run *action* once, after the sweep has read the row, before it writes."""
    fired = {"done": False}

    def probe(record):
        if not fired["done"]:
            fired["done"] = True
            action()
        return []

    monkeypatch.setattr(sweep_tasks, "recoverable_replies", probe)


def test_stale_sweep_after_the_worker_finished_announces_nothing(world, monkeypatch):
    row = TaskRecord.objects.create(kind="t.quick", deadline=timezone.now())
    tasks.register_task("t.quick", lambda payload: {"ok": True})
    _between_read_and_write(monkeypatch, lambda: tasks.execute(str(row.pk)))

    call_command("sweep_tasks", verbosity=0)

    row.refresh_from_db()
    assert row.state == TaskRecord.DONE
    assert row.failure_reason == ""
    assert _terminal(world["emitted"]) == [tasks.TASK_COMPLETED]


def test_two_sweepers_fail_a_task_once(world, monkeypatch):
    row = TaskRecord.objects.create(
        kind="t.slow", deadline=timezone.now(), state=TaskRecord.RUNNING, attempts=1
    )
    _between_read_and_write(
        monkeypatch, lambda: call_command("sweep_tasks", verbosity=0)
    )

    call_command("sweep_tasks", verbosity=0)

    row.refresh_from_db()
    assert row.state == TaskRecord.FAILED
    assert _terminal(world["emitted"]) == [tasks.TASK_FAILED]


def test_old_attempt_finishing_after_a_recovered_attempt_is_late(world, monkeypatch):
    """Recovery hands the row to a new attempt; the old one's answer is late."""
    row = TaskRecord.objects.create(kind="t.paid", deadline=timezone.now(), max_attempts=3)
    calls = {"n": 0}

    def recover_once(record):
        return [("provider.call", "key")] if calls["n"] == 1 else []

    monkeypatch.setattr(sweep_tasks, "recoverable_replies", recover_once)

    def handler(payload):
        calls["n"] += 1
        if calls["n"] == 1:
            call_command("sweep_tasks", verbosity=0)  # recovery: back to PENDING
            assert TaskRecord.objects.get(pk=row.pk).state == TaskRecord.PENDING
            tasks.execute(str(row.pk))  # the new attempt claims and finishes
            return {"attempt": 1}
        return {"attempt": 2}

    tasks.register_task("t.paid", handler)
    tasks.execute(str(row.pk))

    row.refresh_from_db()
    assert row.state == TaskRecord.DONE
    assert row.attempts == 2
    assert row.result == {"attempt": 2}
    assert _terminal(world["emitted"]) == [tasks.TASK_COMPLETED]
    assert world["callbacks"] == [TaskRecord.DONE]
    assert _late(world["metrics"]) == [{"kind": "t.paid", "outcome": "done"}]


def test_late_attempt_checkpoint_does_not_rewrite_the_finished_row(world, monkeypatch):
    """Attempt 1 loses its claim to recovery; attempt 2 finishes DONE and
    clears the ledger; attempt 1 keeps running and checkpoints — into nothing."""
    row = TaskRecord.objects.create(kind="t.paid", deadline=timezone.now(), max_attempts=3)
    calls = {"n": 0}
    monkeypatch.setattr(
        sweep_tasks, "recoverable_replies",
        lambda record: [("provider.call", "key")] if calls["n"] == 1 else [],
    )

    def handler(payload):
        calls["n"] += 1
        if calls["n"] == 1:
            call_command("sweep_tasks", verbosity=0)
            tasks.execute(str(row.pk))  # attempt 2 completes
            assert TaskRecord.objects.get(pk=row.pk).state == TaskRecord.DONE
            tasks.checkpoint("late-step", {"v": 1})  # attempt 1 still working
            tasks.reply_key_for("provider.call", {"late": True})
            return {"attempt": 1}
        return {"attempt": 2}

    tasks.register_task("t.paid", handler)
    tasks.execute(str(row.pk))

    row.refresh_from_db()
    assert row.state == TaskRecord.DONE
    assert row.result == {"attempt": 2}
    assert row.checkpoints == {}


def test_the_claim_holder_still_checkpoints(world):
    row = TaskRecord.objects.create(kind="t.steps")
    seen = {}

    def handler(payload):
        tasks.checkpoint("step", {"v": 1})
        seen["ledger"] = TaskRecord.objects.get(pk=row.pk).checkpoints
        return {"ok": True}

    tasks.register_task("t.steps", handler)
    tasks.execute(str(row.pk))
    assert seen["ledger"] == {"step": {"v": 1}}


def test_the_claim_holder_still_finishes_normally(world):
    row = TaskRecord.objects.create(kind="t.quick")
    tasks.register_task("t.quick", lambda payload: {"ok": True})
    tasks.execute(str(row.pk))

    row.refresh_from_db()
    assert row.state == TaskRecord.DONE and row.result == {"ok": True}
    assert _terminal(world["emitted"]) == [tasks.TASK_COMPLETED]
    assert world["callbacks"] == [TaskRecord.DONE]
    assert _late(world["metrics"]) == []
