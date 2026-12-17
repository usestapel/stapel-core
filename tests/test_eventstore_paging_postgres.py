"""The cursor condition is an index range on PostgreSQL, not a filter.

``(ts, id) > (c.ts, c.id)`` written as ``ts > c.ts OR (ts = c.ts AND id >
c.id)`` is applied by PostgreSQL as a FILTER over the ``(stream, ts, id)``
index scan: every page re-reads the pages before it. The query carries the
plain bound ``ts >= c.ts`` as well, which the planner turns into an index
condition. Asserted on the plan, both directions.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from stapel_core.django.eventstore.models import EventRecord
from stapel_core.eventstore import Cursor
from stapel_core.eventstore.backends.postgres import PostgresEventStore

pytestmark = pytest.mark.skipif(
    not os.environ.get("STAPEL_TEST_DATABASE_URL", "").startswith("postgres"),
    reason="needs a real Postgres (the planner decides what is an index condition)",
)


@pytest.mark.django_db
@pytest.mark.parametrize("reverse", [False, True])
def test_the_cursor_bound_is_an_index_condition(reverse):
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    EventRecord.objects.bulk_create(
        EventRecord(stream="s", ts=base + timedelta(seconds=n), payload={})
        for n in range(2000)
    )
    with connection.cursor() as cursor:
        cursor.execute(f"ANALYZE {EventRecord._meta.db_table}")
        cursor.execute("SET enable_seqscan = off")
    cursor_at = Cursor(ts=base + timedelta(seconds=1000), id=1)
    store = PostgresEventStore()
    with CaptureQueriesContext(connection) as captured:
        store.query("s", after=cursor_at, limit=10, reverse=reverse)
    sql = captured.captured_queries[-1]["sql"]
    with connection.cursor() as cursor:
        cursor.execute("EXPLAIN " + sql)
        plan = "\n".join(row[0] for row in cursor.fetchall())
    index_conds = [line for line in plan.splitlines() if "Index Cond" in line]
    bound = ">=" if not reverse else "<="
    assert any(f"ts {bound}" in line for line in index_conds), plan
