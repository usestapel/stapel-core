"""mutate_and_emit(using=...) refuses a database the outbox does not live on.

The outbox row, the atomic guard and the after-commit dispatch all run on the
default connection. With ``using="other"`` the mutation committed or rolled
back on its own while the event was written (and dispatched) on default: a
rolled-back business write still announced itself. The alias is refused
before anything is written.

The two-database case runs in a fresh interpreter: the suite's settings have
one database, and Django reads DATABASES once.
"""
from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest

from stapel_core.comm import MultiDatabaseEmitError, mutate_and_emit
from stapel_core.django.outbox.models import OutboxEvent

TWO_DATABASES = textwrap.dedent("""
    from django.conf import settings
    settings.configure(
        SECRET_KEY="test",
        INSTALLED_APPS=["django.contrib.contenttypes", "django.contrib.auth",
                        "stapel_core.django.outbox"],
        DATABASES={a: {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
                   for a in ("default", "other")},
        STAPEL_COMM={"VALIDATE_SCHEMAS": False, "EMIT_OUTSIDE_ATOMIC": "allow"},
    )
    import django
    django.setup()
    from django.db import connections
    from stapel_core.comm import actions
    from stapel_core.django.outbox.models import OutboxEvent

    with connections["default"].schema_editor() as editor:
        editor.create_model(OutboxEvent)
    with connections["other"].cursor() as c:
        c.execute("CREATE TABLE business (id integer)")
    sent = []
    actions._dispatch_row = sent.append
    refused = False
    try:
        with actions.mutate_and_emit(using="other") as emit:
            with connections["other"].cursor() as c:
                c.execute("INSERT INTO business VALUES (1)")
            emit("review.created", {"id": 1})
            raise RuntimeError("roll the business write back")
    except RuntimeError as exc:
        refused = type(exc).__name__ == "MultiDatabaseEmitError"
    except Exception as exc:
        refused = type(exc).__name__ == "MultiDatabaseEmitError"
    with connections["other"].cursor() as c:
        c.execute("SELECT count(*) FROM business")
        business = c.fetchone()[0]
    print(refused, business, OutboxEvent.objects.count(), len(sent))
""")


def test_another_alias_is_refused_before_any_write_on_either_database(tmp_path):
    # cwd outside the repo: its flat django/ package would shadow Django.
    out = subprocess.run(
        [sys.executable, "-c", TWO_DATABASES],
        capture_output=True, text=True, timeout=120, cwd=tmp_path,
    )
    assert out.returncode == 0, out.stderr
    refused, business, outbox_rows, dispatched = out.stdout.split()
    assert refused == "True"
    assert (business, outbox_rows, dispatched) == ("0", "0", "0")


@pytest.mark.django_db
def test_the_refusal_names_the_alias_and_runs_nothing():
    ran = []
    with pytest.raises(MultiDatabaseEmitError, match="'other'"):
        with mutate_and_emit(using="other"):
            ran.append(True)
    assert ran == []
    assert OutboxEvent.objects.count() == 0


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("using", [None, "default"])
def test_the_default_database_still_works(using, settings):
    settings.STAPEL_COMM = {"VALIDATE_SCHEMAS": False, "ACTION_TRANSPORT": "inprocess"}
    with mutate_and_emit(using=using) as emit:
        emit("review.created", {"id": 1})
    assert OutboxEvent.objects.count() == 1
