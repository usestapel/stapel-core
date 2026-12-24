"""Raw events kept for ever, or past their limit, are said out loud."""
from datetime import timedelta
from io import StringIO

import pytest
from django.core.checks import INFO, run_checks
from django.core.management import call_command
from django.utils import timezone

from stapel_core.django.eventstore.models import EventRecord
from stapel_core.eventstore.base import EventStore

pytestmark = pytest.mark.django_db


def record(stream, days):
    return EventRecord.objects.create(
        stream=stream, ts=timezone.now() - timedelta(days=days), payload={"ip": "x"}
    )


def found():
    return {
        f.id: f.msg for f in run_checks(tags=["stapel_eventstore"])
        if f.id in ("stapel_eventstore.I004", "stapel_eventstore.I005")
    }


def test_a_stream_without_a_decision_is_named(settings):
    record("delivery", 1)
    record("audit", 900)
    settings.STAPEL_EVENTSTORE = {"RETENTION": {"audit": None}}
    messages = found()
    assert list(messages) == ["stapel_eventstore.I004"]
    assert [f.level for f in run_checks(tags=["stapel_eventstore"])
            if f.id == "stapel_eventstore.I004"] == [INFO]
    assert messages["stapel_eventstore.I004"].endswith("for ever: delivery.")


def test_events_past_the_limit_are_reported_until_the_sweep_runs(settings):
    settings.STAPEL_EVENTSTORE = {"RETENTION": {"delivery": 30, "audit": None}}
    record("audit", 900)
    kept = record("delivery", 31)  # inside the grace of a daily sweep
    assert found() == {}
    record("delivery", 33)
    assert "delivery" in found()["stapel_eventstore.I005"]
    # An upgrade alone must not fail ``check --fail-level WARNING``.
    assert [f.level for f in run_checks(tags=["stapel_eventstore"])
            if f.id == "stapel_eventstore.I005"] == [INFO]
    kept.delete()
    call_command("sweep_eventstore", stdout=StringIO())
    assert found() == {}
    assert [r.stream for r in EventRecord.objects.all()] == ["audit"]


def test_none_keeps_rollups_too(settings):
    settings.STAPEL_EVENTSTORE = {"RETENTION_ROLLUP": {"audit": None}}
    call_command("sweep_eventstore", stdout=StringIO())


class ElsewhereStore(EventStore):
    def append_batch(self, events): ...
    def query(self, stream, **kwargs): ...
    def rollup(self, stream, **kwargs): ...
    def purge(self, stream, **kwargs): ...


def test_a_stream_stored_elsewhere_is_not_judged(settings):
    """Rows left behind by a stream that moved to another engine."""
    record("analytics", 900)
    record("delivery", 1)
    settings.STAPEL_EVENTSTORE = {"ROUTES": {"analytics": ElsewhereStore}}
    assert found()["stapel_eventstore.I004"].endswith("for ever: delivery.")


def test_nothing_stored_nothing_said():
    assert found() == {}


def test_the_beat_entry(settings):
    from stapel_core.django.eventstore.beat import (
        SWEEP_BEAT_KEY,
        SWEEP_TASK_NAME,
        get_eventstore_beat_schedule,
        sweep_eventstore,
    )

    assert get_eventstore_beat_schedule(seconds=5)[SWEEP_BEAT_KEY] == {
        "task": SWEEP_TASK_NAME, "schedule": 5.0,
    }
    settings.STAPEL_EVENTSTORE = {"RETENTION": {"delivery": 30}}
    record("delivery", 31)
    sweep_eventstore()
    assert not EventRecord.objects.exists()
