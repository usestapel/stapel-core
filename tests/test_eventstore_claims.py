"""Write-time de-duplication: ``append_unique`` / ``claim_event_ids``.

Runs on SQLite in the regular job and on PostgreSQL in the ``concurrency``
job (same assertions, the real ``ON CONFLICT`` of each engine). The
two-connection race and the real process kill are PostgreSQL-only and live
in ``test_eventstore_claims_postgres.py``.
"""
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from stapel_core import eventstore
from stapel_core.django.eventstore.models import EventIdClaim, EventRecord
from stapel_core.eventstore import Event, claims

STREAM = "analytics"


@pytest.fixture(autouse=True)
def sync_buffer(settings):
    settings.STAPEL_EVENTSTORE = {"BUFFER_SYNC": True}


def _batch(ids, *, source="web", ts=None, stream=STREAM):
    events = [Event(stream=stream, payload={"event_id": i, "source": source}, ts=ts) for i in ids]
    keys = [(source, i) for i in ids]
    return events, keys


def _stored(stream=STREAM):
    return sorted(
        (r["payload"]["source"], r["payload"]["event_id"])
        for r in EventRecord.objects.filter(stream=stream).values("payload")
    )


@pytest.mark.django_db
def test_the_same_batch_twice_stores_one_copy():
    events, keys = _batch(["a", "b", "c"])
    first = eventstore.append_unique(events, keys)
    second = eventstore.append_unique(events, keys)
    assert first.stored == [0, 1, 2] and first.duplicates == []
    assert second.stored == [] and second.duplicates == [0, 1, 2]
    assert _stored() == [("web", "a"), ("web", "b"), ("web", "c")]


@pytest.mark.django_db
def test_a_mixed_batch_stores_only_the_new_events():
    eventstore.append_unique(*_batch(["a", "b"]))
    result = eventstore.append_unique(*_batch(["a", "x", "b", "y"]))
    assert result.stored == [1, 3]
    assert result.duplicates == [0, 2]
    assert _stored() == [("web", "a"), ("web", "b"), ("web", "x"), ("web", "y")]


@pytest.mark.django_db
def test_the_same_id_from_another_source_is_another_event():
    eventstore.append_unique(*_batch(["a"], source="web"))
    result = eventstore.append_unique(*_batch(["a"], source="ios"))
    assert result.stored == [0]
    assert _stored() == [("ios", "a"), ("web", "a")]


@pytest.mark.django_db
def test_the_same_key_in_another_stream_is_another_event():
    eventstore.append_unique(*_batch(["a"]))
    result = eventstore.append_unique(*_batch(["a"], stream="other"))
    assert result.stored == [0]
    assert _stored("other") == [("web", "a")]


@pytest.mark.django_db
def test_a_key_repeated_inside_one_batch_is_stored_once():
    result = eventstore.append_unique(*_batch(["a", "b", "a", "a"]))
    assert result.stored == [0, 1]
    assert result.duplicates == [2, 3]
    assert _stored() == [("web", "a"), ("web", "b")]


@pytest.mark.django_db
def test_a_resend_with_another_timestamp_is_still_a_duplicate():
    # The partition key of the event table changes between the copies —
    # the reason the guarantee cannot be a unique key on that table.
    now = timezone.now()
    eventstore.append_unique(*_batch(["a"], ts=now - timedelta(days=40)))
    result = eventstore.append_unique(*_batch(["a"], ts=now))
    assert result.duplicates == [0]
    assert EventRecord.objects.filter(stream=STREAM).count() == 1


@pytest.mark.django_db
def test_events_without_a_key_are_stored_as_before():
    events = [Event(stream=STREAM, payload={"n": n}) for n in range(3)]
    first = eventstore.append_unique(events, [None, None, None])
    second = eventstore.append_unique(events, [None, None, None])
    assert first.stored == second.stored == [0, 1, 2]
    assert EventRecord.objects.filter(stream=STREAM).count() == 6
    assert EventIdClaim.objects.count() == 0


@pytest.mark.django_db
def test_keyless_events_keep_the_buffered_path(settings):
    settings.STAPEL_EVENTSTORE = {"BUFFER_SYNC": False, "BUFFER_SIZE": 1000,
                                  "BUFFER_INTERVAL": 3600}
    events = [Event(stream=STREAM, payload={"event_id": "k"}), Event(stream=STREAM, payload={})]
    result = eventstore.append_unique(events, [("web", "k"), None])
    assert result.stored == [0, 1]
    # The keyed event is written through, inside the claim's transaction;
    # the keyless one waits in the buffer like any append.
    assert EventRecord.objects.filter(stream=STREAM).count() == 1
    eventstore.flush()
    assert EventRecord.objects.filter(stream=STREAM).count() == 2


@pytest.mark.django_db
def test_one_key_per_event_is_required():
    events, keys = _batch(["a", "b"])
    with pytest.raises(ValueError):
        eventstore.append_unique(events, keys[:1])


@pytest.mark.django_db
@pytest.mark.parametrize("bad", ["", None, "x" * 256])
def test_a_key_part_is_never_truncated_or_blank(bad):
    events = [Event(stream=STREAM, payload={})]
    with pytest.raises(ValueError):
        eventstore.append_unique(events, [("web", bad)])
    assert EventRecord.objects.count() == 0


@pytest.mark.django_db
def test_a_key_at_the_column_width_is_accepted():
    long_id = "x" * claims.MAX_KEY_LENGTH
    assert eventstore.append_unique(*_batch([long_id])).stored == [0]
    assert eventstore.append_unique(*_batch([long_id])).duplicates == [0]


# ── one statement per batch ──────────────────────────────────────────


def _claim_inserts(captured):
    table = EventIdClaim._meta.db_table
    return [q for q in captured.captured_queries if q["sql"].startswith("INSERT INTO") and table in q["sql"]]


def _event_inserts(captured):
    table = EventRecord._meta.db_table
    return [q for q in captured.captured_queries if q["sql"].startswith("INSERT INTO") and table in q["sql"]]


@pytest.mark.django_db
@pytest.mark.parametrize("size", [20, 500])
def test_a_batch_costs_one_claim_statement_and_one_insert(size):
    events, keys = _batch([f"id-{n}" for n in range(size)])
    with CaptureQueriesContext(connection) as captured:
        eventstore.append_unique(events, keys)
    assert len(_claim_inserts(captured)) == 1
    # The event rows are one bulk INSERT on PostgreSQL; Django splits it on
    # SQLite when it assumes the old 999-parameter limit (Django < 6).
    inserts = len(_event_inserts(captured))
    assert inserts == 1 if connection.vendor == "postgresql" else inserts >= 1
    with CaptureQueriesContext(connection) as again:
        result = eventstore.append_unique(events, keys)
    assert len(result.duplicates) == size
    assert len(_claim_inserts(again)) == 1
    assert _event_inserts(again) == []


# ── atomicity: claim and append commit together ─────────────────────


class Crash(Exception):
    pass


@pytest.mark.django_db(transaction=True)
def test_a_crash_between_claim_and_append_releases_the_claim(monkeypatch):
    events, keys = _batch(["a", "b"])
    real = eventstore._flush_batch

    def crash(batch):
        # The claim INSERT has run in this transaction; die before the rows.
        assert EventIdClaim.objects.filter(event_id__in=["a", "b"]).count() == 2
        raise Crash()

    monkeypatch.setattr(eventstore, "_flush_batch", crash)
    with pytest.raises(Crash):
        eventstore.append_unique(events, keys)
    assert EventIdClaim.objects.count() == 0
    assert EventRecord.objects.count() == 0

    monkeypatch.setattr(eventstore, "_flush_batch", real)
    retry = eventstore.append_unique(events, keys)
    assert retry.stored == [0, 1]
    assert _stored() == [("web", "a"), ("web", "b")]


@pytest.mark.django_db(transaction=True)
def test_a_rollback_of_the_callers_transaction_releases_the_claim():
    events, keys = _batch(["a"])
    with pytest.raises(Crash):
        with transaction.atomic():
            assert eventstore.append_unique(events, keys).stored == [0]
            raise Crash()  # e.g. the outbox emit after the append failed
    assert EventIdClaim.objects.count() == 0 and EventRecord.objects.count() == 0
    assert eventstore.append_unique(events, keys).stored == [0]


@pytest.mark.django_db(transaction=True)
def test_inversion_a_claim_committed_apart_from_the_append_loses_the_event(settings):
    """The design the atomic path replaces, red: claim in its own
    transaction, append through the buffer, die before the flush. The
    re-send is then a "duplicate" of an event that was never stored."""
    settings.STAPEL_EVENTSTORE = {"BUFFER_SYNC": False, "BUFFER_SIZE": 1000,
                                  "BUFFER_INTERVAL": 3600}
    events, keys = _batch(["a"])
    with transaction.atomic():
        new = eventstore.claim_event_ids(STREAM, "web", ["a"])
    eventstore.append_batch([e for e in events if e.payload["event_id"] in new])
    with eventstore._lock:
        eventstore._buffer = None  # the worker died before its flush
    retry = eventstore.append_unique(events, keys)
    assert retry.duplicates == [0]
    assert EventRecord.objects.count() == 0  # lost for good


# ── the primitive ────────────────────────────────────────────────────


@pytest.mark.django_db
def test_claim_event_ids_returns_only_the_new_ids():
    assert eventstore.claim_event_ids(STREAM, "web", ["a", "b"]) == {"a", "b"}
    assert eventstore.claim_event_ids(STREAM, "web", ["b", "c", "c"]) == {"c"}
    assert eventstore.claim_event_ids(STREAM, "ios", ["a"]) == {"a"}
    assert eventstore.claim_event_ids(STREAM, "web", []) == set()


@pytest.mark.django_db
def test_inversion_without_the_claim_both_copies_are_stored(monkeypatch):
    """The same-batch-twice assertion sees the subject: with a claim that
    admits everything, the second copy lands."""
    monkeypatch.setattr(claims, "claim", lambda keys, now=None: set(keys))
    events, keys = _batch(["a"])
    eventstore.append_unique(events, keys)
    eventstore.append_unique(events, keys)
    assert EventRecord.objects.filter(stream=STREAM).count() == 2


# ── retention ────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_after_the_retention_window_the_same_id_is_accepted_again():
    now = timezone.now()
    events, keys = _batch(["a"])
    eventstore.append_unique(events, keys, now=now - timedelta(days=8))
    assert eventstore.append_unique(events, keys).duplicates == [0]
    assert eventstore.prune_claims() == 1  # default window: 7 days
    assert eventstore.append_unique(events, keys).stored == [0]
    assert EventRecord.objects.filter(stream=STREAM).count() == 2


@pytest.mark.django_db
def test_prune_keeps_claims_inside_the_window(settings):
    now = timezone.now()
    eventstore.claim_event_ids(STREAM, "web", ["old"], now=now - timedelta(days=3))
    eventstore.claim_event_ids(STREAM, "web", ["new"], now=now)
    settings.STAPEL_EVENTSTORE = {"BUFFER_SYNC": True, "CLAIM_RETENTION_DAYS": 7}
    assert eventstore.prune_claims() == 0
    settings.STAPEL_EVENTSTORE = {"BUFFER_SYNC": True, "CLAIM_RETENTION_DAYS": 2}
    assert eventstore.prune_claims() == 1
    assert list(EventIdClaim.objects.values_list("event_id", flat=True)) == ["new"]


@pytest.mark.django_db
def test_sweep_eventstore_prunes_claims():
    eventstore.claim_event_ids(STREAM, "web", ["a"], now=timezone.now() - timedelta(days=30))
    eventstore.claim_event_ids(STREAM, "web", ["b"])
    call_command("sweep_eventstore")
    assert list(EventIdClaim.objects.values_list("event_id", flat=True)) == ["b"]


# ── system checks ────────────────────────────────────────────────────


def _ids(messages):
    return [m.id for m in messages]


@pytest.mark.skipif(connection.vendor != "sqlite", reason="the SQLite version rule")
def test_w001_an_old_sqlite_cannot_run_claims(monkeypatch):
    import sqlite3

    from stapel_core.django.eventstore import checks

    assert checks.check_claims_engine(None) == []
    assert eventstore.claims_supported() is True
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 31, 1))
    monkeypatch.setattr(sqlite3, "sqlite_version", "3.31.1")
    assert _ids(checks.check_claims_engine(None)) == ["stapel_eventstore.W001"]
    assert eventstore.claims_supported() is False


def test_w001_an_unsupported_engine(monkeypatch):
    from stapel_core.django.eventstore import checks

    monkeypatch.setattr(connection, "vendor", "mysql")
    (message,) = checks.check_claims_engine(None)
    assert message.id == "stapel_eventstore.W001" and "mysql" in message.msg


@pytest.mark.django_db
def test_an_unsupported_engine_refuses_before_any_sql(monkeypatch):
    monkeypatch.setattr(connection, "vendor", "mysql")
    with pytest.raises(NotImplementedError, match="mysql"):
        eventstore.append_unique(*_batch(["a"]))
    monkeypatch.undo()
    assert EventIdClaim.objects.count() == 0 and EventRecord.objects.count() == 0


class _SplitRouter:
    def db_for_write(self, model, **hints):
        return "replica" if model is EventIdClaim else None


def test_w002_claims_and_events_on_different_databases(settings):
    from stapel_core.django.eventstore import checks

    assert checks.check_claims_colocated(None) == []
    settings.DATABASE_ROUTERS = [f"{__name__}._SplitRouter"]
    assert _ids(checks.check_claims_colocated(None)) == ["stapel_eventstore.W002"]


@pytest.mark.django_db
def test_w003_claims_nobody_prunes():
    from stapel_core.django.eventstore import checks

    eventstore.claim_event_ids(STREAM, "web", ["fresh"])
    eventstore.claim_event_ids(STREAM, "web", ["week"], now=timezone.now() - timedelta(days=8))
    assert checks.check_claims_pruned(None) == []  # inside 2 x 7 days
    eventstore.claim_event_ids(STREAM, "web", ["old"], now=timezone.now() - timedelta(days=15))
    assert _ids(checks.check_claims_pruned(None)) == ["stapel_eventstore.W003"]
    call_command("sweep_eventstore")
    assert checks.check_claims_pruned(None) == []


def test_w003_is_silent_without_a_database():
    from stapel_core.django.eventstore import checks

    assert checks.check_claims_pruned(None) == []
