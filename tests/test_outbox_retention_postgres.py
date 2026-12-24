"""Retention sweeps next to each other and next to a replay, on PostgreSQL."""
from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from django.db import connection, connections
from django.utils import timezone

from stapel_core.django.outbox.models import OutboxEvent
from stapel_core.django.outbox.retention import sweep

requires_postgres = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="needs a real Postgres"
)


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_two_sweeps_share_the_work_and_both_finish():
    old = timezone.now() - timedelta(days=20)
    OutboxEvent.objects.bulk_create(
        OutboxEvent(topic=f"t.{i % 7}", event_json="{}", dispatched_at=old)
        for i in range(5000)
    )
    fresh = OutboxEvent.objects.create(
        topic="t.1", event_json="{}", dispatched_at=timezone.now()
    )
    start = threading.Barrier(3)
    results = []

    def run():
        try:
            start.wait(timeout=30)
            results.append(sweep(apply=True, batch=50))
        except Exception as exc:  # noqa: BLE001 - asserted below
            results.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=run) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert len(results) == 3 and not [r for r in results if isinstance(r, Exception)], results
    assert sum(r.deleted for r in results) == 5000
    assert [r.remaining for r in results] == [0, 0, 0]
    assert list(OutboxEvent.objects.all()) == [fresh]


@pytest.fixture
def any_sender_receiver():
    """With one connected, ``queryset.delete()`` reads first, deletes by pk."""
    from django.db.models.signals import post_delete

    def receiver(sender, instance, **kwargs): ...

    post_delete.connect(receiver)
    yield
    post_delete.disconnect(receiver)


@pytest.fixture
def undelivered_deletes(transactional_db):
    """Counts, in the database, every DELETE of a row that waits for delivery."""
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE lost_rows (id bigint)")
        cursor.execute(
            "CREATE FUNCTION note_lost() RETURNS trigger AS $$ BEGIN "
            "IF OLD.dispatched_at IS NULL THEN INSERT INTO lost_rows VALUES (1); END IF; "
            "RETURN OLD; END $$ LANGUAGE plpgsql"
        )
        cursor.execute(
            "CREATE TRIGGER note_lost BEFORE DELETE ON stapel_outbox_outboxevent "
            "FOR EACH ROW EXECUTE FUNCTION note_lost()"
        )

    def count():
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM lost_rows")
            return cursor.fetchone()[0]

    yield count
    with connection.cursor() as cursor:
        cursor.execute("DROP TRIGGER note_lost ON stapel_outbox_outboxevent")
        cursor.execute("DROP FUNCTION note_lost()")
        cursor.execute("DROP TABLE lost_rows")


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_a_replay_committed_while_the_sweep_waits_keeps_its_row(
    any_sender_receiver, undelivered_deletes
):
    """The replay holds the row lock when the sweep reaches the row."""
    import time

    from django.db import transaction

    old = timezone.now() - timedelta(days=20)
    replayed = OutboxEvent.objects.create(topic="t", event_json="{}", dispatched_at=old)
    OutboxEvent.objects.create(topic="t", event_json="{}", dispatched_at=old)
    results = []

    def run():
        try:
            results.append(sweep(apply=True))
        except Exception as exc:  # noqa: BLE001 - asserted below
            results.append(exc)
        finally:
            connections.close_all()

    thread = threading.Thread(target=run)
    with transaction.atomic():
        OutboxEvent.objects.filter(pk=replayed.pk).update(dispatched_at=None)
        thread.start()
        deadline = time.monotonic() + 20
        waiting = False
        while not waiting and time.monotonic() < deadline:
            time.sleep(0.02)
            with connection.cursor() as cursor:
                cursor.execute("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted)")
                waiting = cursor.fetchone()[0]
        assert waiting, "the sweep never met the replayed row"
    thread.join(timeout=30)

    assert [getattr(r, "deleted", r) for r in results] == [1]
    assert undelivered_deletes() == 0
    assert list(OutboxEvent.objects.values_list("pk", flat=True)) == [replayed.pk]


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_replays_racing_sweeps_lose_nothing(any_sender_receiver, undelivered_deletes):
    old = timezone.now() - timedelta(days=20)
    OutboxEvent.objects.bulk_create(
        OutboxEvent(topic=f"t.{i % 3}", event_json="{}", dispatched_at=old)
        for i in range(4000)
    )
    pks = sorted(OutboxEvent.objects.values_list("pk", flat=True))
    replayed, errors = [], []
    start = threading.Barrier(4)

    def guarded(work):
        try:
            start.wait(timeout=30)
            work()
        except Exception as exc:  # noqa: BLE001 - asserted below
            errors.append(exc)
        finally:
            connections.close_all()

    def replay(mine):
        for pk in mine:
            if OutboxEvent.objects.filter(pk=pk).update(dispatched_at=None):
                replayed.append(pk)

    jobs = [lambda: sweep(apply=True, batch=20)] * 2 + [
        lambda: replay(pks[1::2]), lambda: replay(pks[::-2]),
    ]
    threads = [threading.Thread(target=guarded, args=(job,)) for job in jobs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert errors == [] and replayed
    assert undelivered_deletes() == 0
    assert set(OutboxEvent.objects.values_list("pk", flat=True)) == set(replayed)
