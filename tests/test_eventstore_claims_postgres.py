"""Write-time de-duplication on real PostgreSQL: races, a killed writer, cost.

- Concurrency: workers on their own connections append the same batch at
  the same moment (in different orders); exactly one copy of every event is
  stored and every index is reported stored by exactly one worker.
- A writer process is SIGKILLed between the claim INSERT and the event
  INSERT: the server rolls the open transaction back, so the re-send is
  stored. Killed after the commit instead, the re-send is a duplicate and
  the event exists once.
- Cost: one claim statement per batch; the wall time of a 20- and a
  500-event batch is printed (``-s``) next to a plain append of the same
  batch.
"""
from __future__ import annotations

import json
import os
import random
import statistics
import subprocess
import sys
import textwrap
import threading
import time
import uuid

import pytest
from django.db import connection, connections

from stapel_core import eventstore
from stapel_core.django.eventstore.models import EventIdClaim, EventRecord
from stapel_core.eventstore import Event

pytestmark = pytest.mark.skipif(
    not os.environ.get("STAPEL_TEST_DATABASE_URL", "").startswith("postgres"),
    reason="needs a real Postgres (concurrent writers and a killed connection)",
)

STREAM = "analytics"


@pytest.fixture(autouse=True)
def sync_buffer(settings):
    settings.STAPEL_EVENTSTORE = {"BUFFER_SYNC": True}


def _batch(ids, source="web"):
    events = [Event(stream=STREAM, payload={"event_id": i, "source": source}) for i in ids]
    return events, [(source, i) for i in ids]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("round_", range(5))
def test_concurrent_identical_batches_store_one_copy(round_):
    ids = [f"r{round_}-{n}" for n in range(50)]
    workers = 6
    start = threading.Barrier(workers)
    results: list[tuple[list[str], list[str]]] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker(seed):
        try:
            order = list(ids)
            random.Random(seed).shuffle(order)  # overlapping keys, any order
            events, keys = _batch(order)
            start.wait(10)
            result = eventstore.append_unique(events, keys)
            with lock:
                results.append((
                    [order[i] for i in result.stored],
                    [order[i] for i in result.duplicates],
                ))
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors, errors
    stored = [i for s, _ in results for i in s]
    assert sorted(stored) == sorted(ids)  # each id stored by exactly one worker
    for s, d in results:
        assert sorted(s + d) == sorted(ids)
    assert EventRecord.objects.filter(stream=STREAM).count() == len(ids)
    assert EventIdClaim.objects.count() == len(ids)


# ── a writer killed between the two steps ────────────────────────────

_WRITER = textwrap.dedent(
    """
    import json, os, signal, sys
    import django
    from django.conf import settings

    db, mode, ids = json.loads(sys.argv[1])
    settings.configure(
        DATABASES={"default": db},
        INSTALLED_APPS=["django.contrib.contenttypes", "django.contrib.auth",
                        "stapel_core.django.eventstore"],
        USE_TZ=True,
        STAPEL_EVENTSTORE={"BUFFER_SYNC": True},
    )
    django.setup()
    from stapel_core import eventstore
    from stapel_core.eventstore import Event

    def die(*_):
        os.kill(os.getpid(), signal.SIGKILL)

    if mode == "between":
        # The claim INSERT has run inside the open transaction; the event
        # INSERT is next. The process dies right here.
        eventstore._flush_batch = die
    events = [Event(stream="analytics", payload={"event_id": i}) for i in ids]
    eventstore.append_unique(events, [("web", i) for i in ids])
    print("committed", flush=True)
    die()  # after the commit, before the sender hears back
    """
)


def _run_writer(mode, ids, cwd):
    db = dict(connection.settings_dict)
    spec = {k: db[k] for k in ("ENGINE", "NAME", "USER", "PASSWORD", "HOST", "PORT")}
    proc = subprocess.run(
        [sys.executable, "-c", _WRITER, json.dumps([spec, mode, ids])],
        capture_output=True, text=True, timeout=60,
        cwd=cwd,  # never the repo root: its django/ package shadows Django
    )
    assert proc.returncode == -9, (proc.returncode, proc.stdout, proc.stderr)
    return proc.stdout


@pytest.mark.django_db(transaction=True)
def test_a_writer_killed_between_claim_and_append_leaves_nothing_behind(tmp_path):
    ids = ["k1", "k2"]
    out = _run_writer("between", ids, tmp_path)
    assert "committed" not in out
    # The server rolled the dead connection's transaction back.
    assert EventIdClaim.objects.count() == 0
    assert EventRecord.objects.count() == 0
    retry = eventstore.append_unique(*_batch(ids))
    assert retry.stored == [0, 1]
    assert EventRecord.objects.filter(stream=STREAM).count() == 2


@pytest.mark.django_db(transaction=True)
def test_a_writer_killed_after_the_commit_makes_the_resend_a_duplicate(tmp_path):
    ids = ["k1", "k2"]
    out = _run_writer("after", ids, tmp_path)
    assert "committed" in out
    retry = eventstore.append_unique(*_batch(ids))
    assert retry.duplicates == [0, 1]
    assert EventRecord.objects.filter(stream=STREAM).count() == 2


# ── cost ─────────────────────────────────────────────────────────────


def _median_ms(fn, rounds):
    samples = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000)
    return statistics.median(samples)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("size", [20, 500])
def test_cost_of_a_batch(size):
    from django.db import transaction

    rounds = 30 if size == 20 else 10

    def fresh():
        return _batch([uuid.uuid4().hex for _ in range(size)])

    def unique_new():
        events, keys = fresh()
        with transaction.atomic():
            eventstore.append_unique(events, keys)

    resent = fresh()
    eventstore.append_unique(*resent)

    def unique_duplicate():
        with transaction.atomic():
            eventstore.append_unique(*resent)

    def plain():
        events, _ = fresh()
        with transaction.atomic():
            eventstore._flush_batch(events)

    def claim_only():
        ids = [uuid.uuid4().hex for _ in range(size)]
        with transaction.atomic():
            eventstore.claim_event_ids(STREAM, "web", ids)

    for fn in (plain, unique_new):  # warm the connection and the plans
        fn()
    report = {
        "plain_insert": _median_ms(plain, rounds),
        "claim_only": _median_ms(claim_only, rounds),
        "append_unique_new": _median_ms(unique_new, rounds),
        "append_unique_all_duplicates": _median_ms(unique_duplicate, rounds),
    }
    print(f"\nCOST batch={size} median ms: " + json.dumps({k: round(v, 2) for k, v in report.items()}))
    assert report["append_unique_new"] > 0
