"""Outbox retention: what is counted, what is deleted, what is never deleted."""
from __future__ import annotations

from datetime import timedelta
from io import StringIO

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError, call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from stapel_core.bus.event import Event
from stapel_core.django.outbox.models import OutboxEvent

pytestmark = pytest.mark.django_db


def row(topic="profile.changed", *, dispatched_days=None, **fields):
    event = Event(event_type=topic, service="svc", payload={"email": "a@example.org"})
    if dispatched_days is not None:
        fields["dispatched_at"] = timezone.now() - timedelta(days=dispatched_days)
    return OutboxEvent.objects.create(topic=topic, event_json=event.to_json(), **fields)


def run(*args, **options):
    out = StringIO()
    call_command("sweep_outbox", *args, stdout=out, **options)
    return out.getvalue()


def left():
    return set(OutboxEvent.objects.values_list("pk", flat=True))


def test_delivered_rows_past_the_default_limit_are_deleted():
    old, fresh = row(dispatched_days=15), row(dispatched_days=13)
    out = run(apply=True)
    assert left() == {fresh.pk}, old.pk
    assert "done (deleted=1 remaining=0)" in out


def test_without_apply_nothing_is_deleted_and_the_count_is_the_same():
    row(dispatched_days=15)
    row(dispatched_days=30)
    row("order.paid", dispatched_days=20)
    before = left()
    out = run()
    assert left() == before
    assert "'order.paid' rows=1" in out and "'profile.changed' rows=2" in out
    assert "keep=14d" in out
    assert "DRY RUN, nothing deleted; --apply would delete 3 row(s)" in out
    assert "deleted=3 remaining=0" in run(apply=True)
    assert "deleted=0 remaining=0" in run(apply=True)


def test_undelivered_and_parked_rows_are_never_deleted_and_are_counted():
    ancient = timezone.now() - timedelta(days=400)
    waiting, parked = row(), row(parked_at=ancient, attempts=50)
    OutboxEvent.objects.update(created_at=ancient)
    out = run(apply=True)
    assert left() == {waiting.pk, parked.pk}
    assert "undelivered=1 parked=1" in out


def test_a_stream_override_wins_by_longest_prefix(settings):
    settings.STAPEL_COMM = {
        "OUTBOX_RETENTION_STREAMS": {"order.": 30, "order.audit": None, "ping": 0.5},
    }
    kept = {
        row("order.paid", dispatched_days=20).pk,
        row("order.audit.v1", dispatched_days=900).pk,
    }
    row("order.paid", dispatched_days=31)
    row("ping", dispatched_days=1)
    row("other", dispatched_days=15)
    out = run(apply=True)
    assert left() == kept
    assert "kept 'order.audit.v1' rows=1" in out and "keep=for ever" in out


def test_none_keeps_every_stream(settings):
    settings.STAPEL_COMM = {"OUTBOX_RETENTION_DAYS": None}
    old = row(dispatched_days=900)
    assert "deleted=0" in run(apply=True)
    assert left() == {old.pk}


@pytest.mark.parametrize("value", [0, -1, "14", True, float("nan"), 1e9, [14]])
def test_an_unreadable_limit_deletes_nothing(settings, value):
    old = row(dispatched_days=900)
    for comm in (
        {"OUTBOX_RETENTION_DAYS": value},
        {"OUTBOX_RETENTION_STREAMS": {"profile.": value}},
    ):
        settings.STAPEL_COMM = comm
        with pytest.raises(CommandError, match="nothing was deleted"):
            run(apply=True)
    assert left() == {old.pk}


@pytest.mark.parametrize("streams", [{"": 1}, {3: 1}, ["a"], None])
def test_unreadable_streams_are_refused(settings, streams):
    from stapel_core.django.outbox.retention import retention_policy

    settings.STAPEL_COMM = {"OUTBOX_RETENTION_STREAMS": streams}
    with pytest.raises(ImproperlyConfigured):
        retention_policy()


def test_deletes_go_in_batches():
    same_moment = timezone.now() - timedelta(days=20)
    for _ in range(7):
        row(dispatched_at=same_moment)
    with CaptureQueriesContext(connection, ) as queries:
        out = run(apply=True, batch=3)
    deletes = [q for q in queries.captured_queries if q["sql"].startswith("DELETE")]
    assert len(deletes) == 3
    assert "deleted=7 remaining=0" in out


def test_a_run_that_leaves_rows_does_not_say_done(monkeypatch):
    from stapel_core.django.outbox import retention

    row(dispatched_days=20)
    monkeypatch.setattr(retention, "_delete", lambda *a: 0)
    with pytest.raises(CommandError, match="NOT finished, deleted=0 remaining=1"):
        run(apply=True)


def test_rows_that_cannot_be_deleted_end_the_walk():
    """A row the DELETE does not take must not make the sweep loop."""
    for _ in range(3):
        row(dispatched_days=20)
    with connection.cursor() as cursor:
        if connection.vendor == "sqlite":
            cursor.execute(
                "CREATE TRIGGER keep_all BEFORE DELETE ON stapel_outbox_outboxevent "
                "BEGIN SELECT RAISE(IGNORE); END"
            )
        else:
            cursor.execute(
                "CREATE FUNCTION keep_all() RETURNS trigger AS "
                "'BEGIN RETURN NULL; END' LANGUAGE plpgsql"
            )
            cursor.execute(
                "CREATE TRIGGER keep_all BEFORE DELETE ON stapel_outbox_outboxevent "
                "FOR EACH ROW EXECUTE FUNCTION keep_all()"
            )
    with pytest.raises(CommandError, match="remaining=3"):
        run(apply=True, batch=1)


def test_the_beat_entry_applies_retention():
    from stapel_core.django.outbox.beat import (
        SWEEP_BEAT_KEY,
        SWEEP_TASK_NAME,
        get_outbox_beat_schedule,
        sweep_outbox,
    )

    entry = get_outbox_beat_schedule(seconds=60)[SWEEP_BEAT_KEY]
    assert entry == {"task": SWEEP_TASK_NAME, "schedule": 60.0}
    assert sweep_outbox.name == SWEEP_TASK_NAME
    row(dispatched_days=15)
    sweep_outbox()
    assert left() == set()


# -- checks ------------------------------------------------------------------


def ids():
    from stapel_core.django.outbox import checks

    return [
        finding.id
        for check in (
            checks.check_outbox_settings,
            checks.check_sweep_is_scheduled,
            checks.check_outbox_rows,
        )
        for finding in check()
    ]


def test_a_quiet_outbox_reports_nothing():
    row(dispatched_days=15)  # a daily sweep has not come round yet
    row()
    assert ids() == []


def test_rows_past_the_limit_are_reported(settings):
    row(dispatched_days=17)
    assert ids() == ["stapel_outbox.W002"]
    settings.STAPEL_COMM = {"OUTBOX_RETENTION_STREAMS": {"profile.": None}}
    assert ids() == []


def test_a_beat_without_the_sweep_is_reported(settings):
    from stapel_core.django.outbox.beat import SWEEP_TASK_NAME, get_outbox_beat_schedule

    other = {"other": {"task": "x", "schedule": 60.0}}
    settings.CELERY_BEAT_SCHEDULE = other
    assert ids() == ["stapel_outbox.W001"]
    settings.STAPEL_COMM = {"OUTBOX_RETENTION_DAYS": None}
    assert ids() == []
    settings.STAPEL_COMM = {}
    settings.CELERY_BEAT_SCHEDULE = {**other, **get_outbox_beat_schedule()}
    assert ids() == []
    settings.CELERY_BEAT_SCHEDULE = {"mine": {"task": SWEEP_TASK_NAME, "schedule": 5.0}}
    assert ids() == []


@pytest.mark.parametrize("comm", [
    {"OUTBOX_RETENTION_DAYS": 0},
    {"OUTBOX_PARK_AFTER_DAYS": "7"},
    {"OUTBOX_PARK_MIN_ATTEMPTS": None},
    {"OUTBOX_STALLED_MINUTES": -1},
])
def test_a_malformed_setting_is_an_error(settings, comm):
    settings.STAPEL_COMM = comm
    assert "stapel_outbox.E001" in ids()


def test_the_checks_are_registered():
    from django.core.checks import run_checks

    row(dispatched_days=17)
    assert "stapel_outbox.W002" in [f.id for f in run_checks(tags=["stapel_outbox"])]


def test_the_checks_say_nothing_without_the_table(monkeypatch):
    from django.db import OperationalError

    from stapel_core.django.outbox import checks, status

    def no_table(*a, **k):
        raise OperationalError("no such table")

    monkeypatch.setattr(status, "backlog", no_table)
    assert checks.check_outbox_rows() == []
