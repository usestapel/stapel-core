"""The CI PostgreSQL job runs every PostgreSQL-only test file.

The job runs a fixed list of files. A file whose tests skip without a real
PostgreSQL (the row locks and two-connection races of the shadow-user suites)
and that is missing from that list is green in CI without ever running: the
controls it pins can be deleted and nothing turns red. This test fails when a
file carries the PostgreSQL-only skip reason and is not on the list; the
conftest hook fails such a test when it skips while the job's database URL is
set.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REASON = "needs a real Postgres"


def _job_files():
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    job = text.split("\n  concurrency:\n", 1)
    assert len(job) == 2, "the CI workflow has no 'concurrency' (PostgreSQL) job"
    run = re.findall(r"run: pytest ([^\n]+)", job[1])
    assert run, "the PostgreSQL job runs no pytest command"
    return set(re.findall(r"tests/test_\w+\.py", " ".join(run)))


def _postgres_only_files():
    return {
        f"tests/{path.name}"
        for path in sorted((ROOT / "tests").glob("test_*.py"))
        if REASON in path.read_text() and path.name != Path(__file__).name
    }


def test_every_postgres_only_file_runs_in_the_postgres_job():
    found = _postgres_only_files()
    assert found, f"no test file carries the skip reason {REASON!r}"
    missing = sorted(found - _job_files())
    assert not missing, f"PostgreSQL-only tests not run by the CI PostgreSQL job: {missing}"


def test_the_shadow_suites_run_in_the_postgres_job():
    listed = _job_files()
    for name in (
        "tests/test_shadow_rekey_safety.py",
        "tests/test_shadow_reserved_and_memory.py",
        "tests/test_shadow_sync_update_fields.py",
    ):
        assert name in listed, name
