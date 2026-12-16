"""Two writers, stale baselines: the last committer claims what its row holds.

Writer A drops ref X and holds the row lock; writer B reads the stored row
(still [X], A has not committed), adds Y and blocks on A's lock. A commits and
releases X; B overwrites the row with [X, Y] and commits. A diff-only publish
from B (its baseline already had X) would add only Y and leave X held by the
row but claimed by nobody — destroyed after the CDN's TTL. Every save
re-asserts the full set, so B claims X again.
"""
from __future__ import annotations

import os
import threading
import time

import pytest
from django.db import connection, connections, models, transaction

from stapel_core.comm.registry import function_registry
from stapel_core.django.cdn.fields import CdnRefListField

pytestmark = pytest.mark.skipif(
    not os.environ.get("STAPEL_TEST_DATABASE_URL", "").startswith("postgres"),
    reason="needs a real Postgres (two writers racing on one row)",
)

X, Y = "post/" + "1" * 64, "post/" + "2" * 64


class ClaimRaceHolder(models.Model):
    images = CdnRefListField(blank=True)

    class Meta:
        app_label = "users"


class _Cdn:
    def __init__(self):
        self.lock = threading.Lock()
        self.holders: dict[str, set] = {}

    def __call__(self, payload):
        key = f"{payload['service']}/{payload['entity_type']}/{payload['entity_id']}"
        old, new = set(payload.get("old_hashes") or []), set(payload.get("new_hashes") or [])
        with self.lock:
            for r in old - new:
                self.holders.setdefault(r, set()).discard(key)
            for r in new - old:
                self.holders.setdefault(r, set()).add(key)
        return {"added": 0, "removed": 0, "errors": []}


@pytest.fixture
def world(transactional_db, monkeypatch):
    with connection.schema_editor() as editor:
        editor.create_model(ClaimRaceHolder)
    cdn = _Cdn()
    monkeypatch.setitem(function_registry._providers, "cdn.refs_sync", cdn)
    monkeypatch.setitem(function_registry._schemas, "cdn.refs_sync", None)
    yield cdn
    with connection.schema_editor() as editor:
        editor.delete_model(ClaimRaceHolder)


def _lock_waiters() -> int:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE wait_event_type = 'Lock' AND datname = current_database()"
        )
        return cursor.fetchone()[0]


@pytest.mark.django_db(transaction=True)
def test_last_writer_claims_what_its_row_holds(world):
    row = ClaimRaceHolder.objects.create(images=[X])
    key = f"users/claimraceholder/{row.pk}"
    assert world.holders[X] == {key}

    a_saved, a_commit = threading.Event(), threading.Event()
    errors: list[Exception] = []

    def writer_a():
        try:
            with transaction.atomic():
                obj = ClaimRaceHolder.objects.get(pk=row.pk)
                obj.images = []
                obj.save()
                a_saved.set()
                assert a_commit.wait(20)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            connections.close_all()

    def writer_b():
        try:
            with transaction.atomic():
                obj = ClaimRaceHolder.objects.get(pk=row.pk)
                obj.images = [X, Y]
                obj.save()  # baseline read sees [X]; the UPDATE waits for A
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            connections.close_all()

    a = threading.Thread(target=writer_a)
    a.start()
    assert a_saved.wait(20)
    b = threading.Thread(target=writer_b)
    b.start()
    deadline = time.monotonic() + 20
    while _lock_waiters() < 1:
        assert time.monotonic() < deadline, "writer B never blocked on A's row lock"
        time.sleep(0.02)
    a_commit.set()
    a.join(30)
    b.join(30)
    assert not errors, errors

    row.refresh_from_db()
    assert row.images == [X, Y]
    assert world.holders[X] == {key}, "the row holds X and nobody claims it"
    assert world.holders[Y] == {key}
