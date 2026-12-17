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


# ── isolation above READ COMMITTED ───────────────────────────────────


def _lock_waiters() -> int:
    with connections["default"].cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE wait_event_type = 'Lock' AND datname = current_database()"
        )
        return cursor.fetchone()[0]


def _race_under(level, *, caller_atomic, monkeypatch):
    """Writer A claims and holds; writer B blocks on the key; A commits."""
    import psycopg
    from django.db import transaction

    real_flush = eventstore._flush_batch
    a_claimed, a_go = threading.Event(), threading.Event()

    def flush(batch):
        if threading.current_thread().name == "A":
            a_claimed.set()
            assert a_go.wait(20)
        return real_flush(batch)

    monkeypatch.setattr(eventstore, "_flush_batch", flush)
    results: dict = {}

    def writer():
        name = threading.current_thread().name
        try:
            connection.ensure_connection()
            connection.connection.isolation_level = getattr(psycopg.IsolationLevel, level)
            if caller_atomic and name == "B":
                with transaction.atomic():
                    results[name] = eventstore.append_unique(*_batch(["iso"]))
            else:
                results[name] = eventstore.append_unique(*_batch(["iso"]))
        except Exception as exc:  # noqa: BLE001 — the subject of the test
            results[name] = exc
        finally:
            connections.close_all()

    a = threading.Thread(target=writer, name="A")
    a.start()
    assert a_claimed.wait(20)
    b = threading.Thread(target=writer, name="B")
    b.start()
    deadline = time.monotonic() + 20
    while _lock_waiters() < 1:
        assert time.monotonic() < deadline, "B never waited on A's claim"
        time.sleep(0.02)
    a_go.set()
    a.join(30)
    b.join(30)
    return results


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("level", ["REPEATABLE_READ", "SERIALIZABLE"])
def test_owning_the_transaction_a_serialization_failure_is_retried(level, monkeypatch):
    results = _race_under(level, caller_atomic=False, monkeypatch=monkeypatch)
    assert results["A"].stored == [0]
    assert results["B"].duplicates == [0], results["B"]
    assert EventRecord.objects.filter(stream=STREAM).count() == 1


@pytest.mark.django_db(transaction=True)
def test_inside_a_callers_transaction_the_failure_propagates(monkeypatch):
    from django.db import OperationalError

    results = _race_under("REPEATABLE_READ", caller_atomic=True, monkeypatch=monkeypatch)
    assert isinstance(results["B"], OperationalError), results["B"]
    assert EventRecord.objects.filter(stream=STREAM).count() == 1


# ── opposite key orders from two processes ───────────────────────────

_RACER = textwrap.dedent(
    """
    import json, sys, time
    import django
    from django.conf import settings

    db, direction, start_at, unsorted, ids = json.loads(sys.argv[1])
    settings.configure(
        DATABASES={"default": db},
        INSTALLED_APPS=["django.contrib.contenttypes", "django.contrib.auth",
                        "stapel_core.django.eventstore"],
        USE_TZ=True,
        STAPEL_EVENTSTORE={"BUFFER_SYNC": True},
    )
    django.setup()
    from django.db import OperationalError
    from stapel_core import eventstore
    from stapel_core.eventstore import Event, claims

    if unsorted:
        # Inversion: insert in this process's own order, as without the sort.
        claims.sorted = lambda keys: __builtins__.sorted(keys, reverse=direction == "desc")
    order = ids if direction == "asc" else ids[::-1]
    events = [Event(stream="analytics", payload={"event_id": i}) for i in order]
    while time.time() < start_at:
        time.sleep(0.001)
    try:
        result = eventstore.append_unique(events, [("web", i) for i in order])
        print(json.dumps({"stored": len(result.stored)}))
    except OperationalError as exc:
        cause = exc.__cause__
        print(json.dumps({"error": getattr(cause, "sqlstate", None) or str(exc)}))
    """
)


def _race_processes(tmp_path, *, unsorted, n=4000):
    db = dict(connection.settings_dict)
    spec = {k: db[k] for k in ("ENGINE", "NAME", "USER", "PASSWORD", "HOST", "PORT")}
    ids = [f"k{i:05d}" for i in range(n)]
    start_at = time.time() + 1.5
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _RACER,
             json.dumps([spec, direction, start_at, unsorted, ids])],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=tmp_path,
        )
        for direction in ("asc", "desc")
    ]
    outs = []
    for proc in procs:
        out, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err
        outs.append(json.loads(out.strip().splitlines()[-1]))
    return outs


@pytest.mark.django_db(transaction=True)
def test_opposite_orders_from_two_processes_never_deadlock(tmp_path):
    for _ in range(3):
        EventIdClaim.objects.all().delete()
        EventRecord.objects.all().delete()
        outs = _race_processes(tmp_path, unsorted=False)
        assert all("error" not in out for out in outs), outs
        assert sum(out["stored"] for out in outs) == 4000
        assert EventRecord.objects.filter(stream=STREAM).count() == 4000


@pytest.mark.django_db(transaction=True)
def test_inversion_without_the_sort_the_same_race_deadlocks(tmp_path):
    seen = []
    for _ in range(5):
        EventIdClaim.objects.all().delete()
        EventRecord.objects.all().delete()
        outs = _race_processes(tmp_path, unsorted=True)
        seen.extend(out.get("error") for out in outs)
        if "40P01" in seen:
            break
    assert "40P01" in seen, seen  # deadlock_detected
