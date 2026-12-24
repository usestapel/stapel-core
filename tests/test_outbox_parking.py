"""A delivery that keeps failing: what is written down, when it stops, and how
it is sent again; and rows nobody tries to deliver."""
from __future__ import annotations

import json
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.db import transaction
from django.utils import timezone

from stapel_core.bus.event import Event
from stapel_core.comm import emit
from stapel_core.comm.registry import action_registry
from stapel_core.django.outbox import relay
from stapel_core.django.outbox.errors import MAX_MESSAGE, describe_failure
from stapel_core.django.outbox.models import OutboxEvent

pytestmark = pytest.mark.django_db(transaction=True)

EMAIL = "Jane.Doe@example.org"
PAYLOAD = {
    "user_id": "7d0c9c1e-51a8-4a41-9a0c-0a5c0f3b8a11",
    "email": EMAIL,
    "name": "Жанна",
    "phone": 79990001122,
    "nested": {"notes": ["first line\nsecond line"]},
}


@pytest.fixture
def registry():
    subscribers = {k: list(v) for k, v in action_registry._subscribers.items()}
    yield
    action_registry._subscribers.clear()
    action_registry._subscribers.update(subscribers)


def fail_with(make_error, topic="probe.failing"):
    def handler(event):
        raise make_error(event)

    action_registry.subscribe(topic, handler)
    with transaction.atomic():
        emit(topic, PAYLOAD)
    return OutboxEvent.objects.get(topic=topic)


def attempt(row):
    """One due attempt by the relay."""
    OutboxEvent.objects.filter(pk=row.pk).update(next_attempt_at=timezone.now())
    result = relay.dispatch_pending()
    row.refresh_from_db()
    return result


def failing_since(row, *, days, attempts):
    OutboxEvent.objects.filter(pk=row.pk).update(
        first_failed_at=timezone.now() - timedelta(days=days), attempts=attempts,
    )


# -- last_error --------------------------------------------------------------


@pytest.mark.parametrize("make_error", [
    lambda e: RuntimeError(f"cannot handle {e.payload}"),
    lambda e: RuntimeError(f"cannot handle {json.dumps(e.payload)}"),
    lambda e: ValueError(f"no account for {e.payload['email'].lower()}"),
    lambda e: ValueError(f"bad phone {e.payload['phone']}, name {e.payload['name']}"),
    lambda e: LookupError(f"duplicate key\nDETAIL: Key (email)=({e.payload['email']})"),
])
def test_last_error_does_not_hold_the_event(registry, make_error, caplog):
    row = fail_with(make_error)
    assert row.attempts == 1
    stored = row.last_error.lower()
    for value in (EMAIL, PAYLOAD["user_id"], "Жанна", "79990001122", "second line"):
        assert value.lower() not in stored
    assert "\\u0416" not in row.last_error
    assert type(make_error(Event("t", "s", PAYLOAD))).__name__ in row.last_error
    relay_lines = [r.getMessage() for r in caplog.records if r.name == relay.__name__]
    assert relay_lines and not any(EMAIL.lower() in m.lower() for m in relay_lines)


def test_the_useful_part_of_the_message_stays():
    event = Event("t", "s", {"name": "ann", "code": "x"}).to_json()
    text = describe_failure(RuntimeError("cannot reach host for ann (x)"), event)
    assert text == "RuntimeError: cannot reach host for <payload> (x)"


def test_long_unreadable_and_empty_messages():
    event = Event("t", "s", {}).to_json()
    assert len(describe_failure(ValueError("e" * 5000), event)) < MAX_MESSAGE + 30
    assert "left out" in describe_failure(ValueError("e" * 50_000), event)
    assert describe_failure(ValueError(), event) == "ValueError"
    assert describe_failure(ValueError("secret"), "not json") == "ValueError"
    assert describe_failure(ValueError("secret"), "[1]") == "ValueError"


# -- parking -----------------------------------------------------------------


@pytest.fixture
def failing(registry):
    row = fail_with(lambda e: RuntimeError("down"))
    assert row.first_failed_at and row.parked_at is None and row.next_attempt_at
    return row


def test_a_row_failing_for_the_whole_period_is_parked(failing, monkeypatch):
    parked = []
    monkeypatch.setattr(
        "stapel_core.bus.dlq.record_parked",
        lambda topic, event=None, *, reason: parked.append((topic, event.payload, reason)),
    )
    failing_since(failing, days=8, attempts=30)
    assert attempt(failing) == (0, 1)
    assert failing.parked_at and failing.next_attempt_at is None
    assert failing.dispatched_at is None
    assert parked == [("probe.failing", PAYLOAD, "outbox")]
    # No more attempts, by either path.
    assert relay.dispatch_pending() == (0, 0)
    relay.dispatch_one(failing.pk)
    failing.refresh_from_db()
    assert failing.attempts == 31


@pytest.mark.parametrize("days, attempts", [(6, 5000), (400, 3)])
def test_one_limit_alone_does_not_park(failing, days, attempts):
    failing_since(failing, days=days, attempts=attempts)
    attempt(failing)
    assert failing.parked_at is None and failing.next_attempt_at


def test_a_row_failing_since_before_the_upgrade_gets_the_whole_period(failing):
    OutboxEvent.objects.update(first_failed_at=None, attempts=9000)
    attempt(failing)
    assert failing.parked_at is None and failing.first_failed_at


@pytest.mark.parametrize("comm", [
    {"OUTBOX_PARK_AFTER_DAYS": None}, {"OUTBOX_PARK_AFTER_DAYS": "soon"},
])
def test_retry_for_ever_and_an_unreadable_limit_never_park(failing, settings, comm):
    settings.STAPEL_COMM = comm
    failing_since(failing, days=900, attempts=9000)
    attempt(failing)
    assert failing.parked_at is None


# -- the command -------------------------------------------------------------


def redrive(*args, **options):
    out, err = StringIO(), StringIO()
    call_command("redrive_outbox", *args, stdout=out, stderr=err, **options)
    return out.getvalue() + err.getvalue()


def park(row):
    failing_since(row, days=8, attempts=30)
    attempt(row)
    assert row.parked_at


def test_a_parked_row_is_listed_and_sent_again_by_id(failing):
    park(failing)
    listed = redrive()
    assert f"{failing.pk} probe.failing" in listed and "RuntimeError: down" in listed
    assert "parked=1" in listed
    failing.refresh_from_db()
    assert failing.parked_at, "listing changes nothing"

    action_registry._subscribers["probe.failing"].clear()
    assert "requeued=1" in redrive(failing.pk)
    assert "requeued=0" in redrive(failing.pk)
    assert relay.dispatch_pending() == (1, 0)
    failing.refresh_from_db()
    assert failing.dispatched_at and failing.parked_at is None


def test_redrive_by_topic_and_all_and_discard(failing):
    park(failing)
    waiting = OutboxEvent.objects.create(topic="probe.failing", event_json="{}")
    assert "requeued=0" in redrive(topic="other")
    assert "requeued=1" in redrive(topic="probe.failing")
    park(failing)
    assert "requeued=1" in redrive(all=True)
    park(failing)
    out = redrive(failing.pk, waiting.pk, discard=True)
    assert "discarded=1" in out and f"left alone: {waiting.pk}" in out
    assert list(OutboxEvent.objects.all()) == [waiting]


def test_redrive_refuses_an_ambiguous_choice():
    for args, options in (((), {"discard": True}), ((1,), {"all": True}),
                          ((), {"all": True, "discard": True})):
        with pytest.raises(CommandError):
            redrive(*args, **options)


# -- checks and health -------------------------------------------------------


def findings():
    from stapel_core.django.outbox.checks import check_outbox_rows

    return {f.id: f.msg for f in check_outbox_rows()}


def health():
    from stapel_core.django.monitoring.health import _run_dependency_checks

    states, critical = _run_dependency_checks()
    return states["outbox"], critical


def test_parked_rows_are_reported(failing):
    park(failing)
    found = findings()
    assert list(found) == ["stapel_outbox.W003"]
    assert "1 row(s)" in found["stapel_outbox.W003"]
    assert "probe.failing" in found["stapel_outbox.W003"]


def test_rows_no_relay_picks_up_are_reported(settings):
    row = OutboxEvent.objects.create(topic="user.deleted", event_json="{}")
    assert findings() == {} and health() == ({"state": "ok", "critical": False}, False)
    OutboxEvent.objects.filter(pk=row.pk).update(
        next_attempt_at=timezone.now() - timedelta(minutes=16)
    )
    found = findings()
    assert list(found) == ["stapel_outbox.W004"]
    assert "1 row(s)" in found["stapel_outbox.W004"]
    assert "user.deleted" in found["stapel_outbox.W004"]
    assert health() == ({"state": "error", "critical": False}, False)
    settings.STAPEL_COMM = {"OUTBOX_STALLED_MINUTES": 60}
    assert findings() == {} and health()[0]["state"] == "ok"


def test_a_failing_row_under_a_running_relay_is_not_a_stalled_relay(failing):
    OutboxEvent.objects.update(created_at=timezone.now() - timedelta(days=3))
    failing_since(failing, days=3, attempts=500)
    attempt(failing)
    assert findings() == {}


def test_health_says_unknown_when_the_outbox_cannot_be_read(settings):
    settings.STAPEL_COMM = {"OUTBOX_STALLED_MINUTES": "x"}
    assert health()[0]["state"] == "unknown"
