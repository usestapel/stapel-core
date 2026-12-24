"""Two retention sweeps at once (cron on two hosts) on a real PostgreSQL."""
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
