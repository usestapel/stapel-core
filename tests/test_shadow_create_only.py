"""``ensure_shadow_user`` creates a row or returns one; it never edits or deletes.

An event handler is not the authority for anybody's account. Two ways it used
to act like one, both through the token seam it delegated to:

* **a lost race demoted the winner.** The handler's existence check missed,
  another writer (the account's first authenticated request, carrying
  ``is_staff``) landed the row, and the token seam then SYNCED the event's
  privilege-free payload onto it: staff and superuser flags cleared, email
  overwritten.
* **a uniqueness collision deleted somebody else.** An INSERT that collided
  on username (or email, or phone) looked for "the same person" by that
  value and re-keyed the row it found: delete, then create under the event's
  id. The row it deleted belonged to another account.

The race is forced here without patching the code under test: a database
execute wrapper lands the competing row right after the first read of the
users table, which is the existence check. The concurrent version, two
transactions on two connections, runs against Postgres
(``STAPEL_TEST_DATABASE_URL``) and skips elsewhere.
"""
import ast
import inspect
import logging
import threading
import time
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from stapel_core.django.jwt.utils import ShadowUserConflict
from stapel_core.django.users import ensure_shadow_user, shadow

User = get_user_model()

requires_postgres = pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="needs a real Postgres: set STAPEL_TEST_DATABASE_URL (MODULE.md)",
)


@pytest.fixture
def consumer_mode():
    with override_settings(JWT_CREATE_USERS_FROM_TOKEN=True):
        yield


def _snapshot(uid):
    row = User.objects.filter(pk=uid).values().get()
    row["groups"] = sorted(
        User.objects.get(pk=uid).groups.values_list("name", flat=True)
    )
    row["user_permissions"] = sorted(
        User.objects.get(pk=uid).user_permissions.values_list("codename", flat=True)
    )
    return row


def _create_staff(uid, username="winner", email="winner@example.com"):
    from django.contrib.auth.models import Group

    user = User.objects.create_user(
        pk=uid,
        username=username,
        email=email,
        is_staff=True,
        is_superuser=True,
        staff_roles=["support"],
    )
    user.groups.add(Group.objects.get_or_create(name="Staff")[0])
    return user


class _LandAfterFirstUsersRead:
    """Execute wrapper: after the first SELECT on ``users`` returns, insert
    the competing row. The read already answered "absent"; every later
    statement sees the row."""

    def __init__(self, land):
        self._land = land
        self.fired = False

    def __call__(self, execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if (
            not self.fired
            and sql.lstrip().upper().startswith("SELECT")
            and '"users"' in sql
        ):
            self.fired = True
            self._land()
        return result


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer_mode")
class TestALostRaceLeavesTheWinnerAlone:
    def test_a_row_landing_after_the_check_is_returned_untouched(self):
        uid = str(uuid.uuid4())
        landed = {}

        def land():
            _create_staff(uid)
            landed["before"] = _snapshot(uid)

        race = _LandAfterFirstUsersRead(land)
        with connection.execute_wrapper(race):
            user = ensure_shadow_user(
                uid, {"email": "event@example.com", "username": "from_event"}
            )

        assert race.fired, "the competing row never landed: the test saw nothing"
        assert user is not None
        assert str(user.pk) == uid
        assert User.objects.count() == 1
        after = _snapshot(uid)
        assert after == landed["before"]
        assert after["is_staff"] is True
        assert after["is_superuser"] is True
        assert after["email"] == "winner@example.com"
        assert after["staff_roles"] == ["support"]
        assert after["groups"] == ["Staff"]


@pytest.fixture
def rekey_mode():
    """The event path refuses a username collision in "rekey" mode; in the
    default "keep_both" it uses the fallback name
    (tests/test_shadow_identity_conflict.py). It never deletes in either."""
    with override_settings(STAPEL_JWT_SHADOW_IDENTITY_CONFLICT="rekey"):
        yield


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer_mode", "rekey_mode")
class TestACollisionDeletesNobody:
    def _other(self):
        other = User.objects.create_user(
            pk=uuid.uuid4(),
            username="taken",
            email="taken@example.com",
            phone="+14155550100",
        )
        return str(other.pk), _snapshot(other.pk)

    def _assert_untouched(self, other_pk, before, count):
        assert User.objects.count() == count
        assert User.objects.filter(pk=other_pk).exists()
        assert _snapshot(other_pk) == before

    def test_a_username_that_belongs_to_another_account(self, caplog):
        other_pk, before = self._other()
        uid = str(uuid.uuid4())

        with caplog.at_level(logging.ERROR, logger="stapel_core.django.users.shadow"):
            result = ensure_shadow_user(uid, {"username": "taken"})

        self._assert_untouched(other_pk, before, 1)
        assert not User.objects.filter(pk=uid).exists()
        assert result is None
        assert any("ShadowUserConflict" in r.getMessage() for r in caplog.records)

    def test_an_email_under_a_unique_email_constraint(self):
        """Core's model leaves email non-unique; host models often do not.
        The index is created inside the test transaction."""
        other_pk, before = self._other()
        with connection.cursor() as cur:
            cur.execute('CREATE UNIQUE INDEX users_email_uniq_t ON "users" (email)')
        uid = str(uuid.uuid4())

        result = ensure_shadow_user(uid, {"email": "taken@example.com"})

        self._assert_untouched(other_pk, before, 1)
        assert result is None

    def test_email_of_one_account_and_username_of_another(self):
        """The username collides with B; the lookup found A by email and
        deleted A — an account the collision was not even about."""
        a = User.objects.create_user(
            pk=uuid.uuid4(), username="alice", email="shared@example.com"
        )
        a_before = _snapshot(a.pk)
        b_pk, b_before = self._other()

        assert ensure_shadow_user(
            str(uuid.uuid4()), {"username": "taken", "email": "shared@example.com"}
        ) is None

        self._assert_untouched(b_pk, b_before, 2)
        assert _snapshot(a.pk) == a_before

    def test_the_primitive_raises_the_conflict_type(self):
        self._other()
        with pytest.raises(ShadowUserConflict) as info:
            shadow.create_shadow_row(
                str(uuid.uuid4()), {"username": "taken"}
            )
        assert "username" in str(info.value)


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer_mode")
class TestACreatedRowCarriesNoPrivilege:
    def test_every_privilege_flag_is_false_whatever_the_payload_says(self):
        uid = str(uuid.uuid4())
        user = ensure_shadow_user(uid, {
            "is_staff": True, "is_superuser": True, "staff_roles": ["root"],
            "groups": ["Staff"], "user_permissions": ["users.delete_user"],
        })
        row = _snapshot(uid)
        assert user is not None
        assert row["is_staff"] is False
        assert row["is_superuser"] is False
        assert row["staff_roles"] == []
        assert row["groups"] == []
        assert row["user_permissions"] == []
        assert row["is_active"] is True
        assert not User.objects.get(pk=uid).has_usable_password()

    def test_the_primitive_ignores_privileges_too(self):
        uid = str(uuid.uuid4())
        shadow.create_shadow_row(uid, {"is_staff": True, "is_superuser": True})
        row = _snapshot(uid)
        assert (row["is_staff"], row["is_superuser"]) == (False, False)


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer_mode")
def test_a_second_call_writes_nothing():
    uid = str(uuid.uuid4())
    ensure_shadow_user(uid, {"email": "once@example.com", "username": "once"})

    with CaptureQueriesContext(connection) as ctx:
        again = ensure_shadow_user(uid, {"email": "twice@example.com"})

    writes = [
        q["sql"] for q in ctx.captured_queries
        if not q["sql"].lstrip().upper().startswith("SELECT")
    ]
    assert again is not None
    assert writes == []
    assert ctx.captured_queries, "no query captured: the gate saw nothing"
    assert User.objects.get(pk=uid).email == "once@example.com"


def test_shadow_never_calls_the_token_seam():
    """The token seam SYNCS and RE-KEYS; neither is an event's business."""
    tree = ast.parse(inspect.getsource(shadow))
    names = {
        node.id if isinstance(node, ast.Name) else node.attr
        for node in ast.walk(tree)
        if isinstance(node, (ast.Name, ast.Attribute))
    }
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    banned = {"get_or_create_user_from_jwt", "_get_or_create_user_from_jwt",
              "resolve_jwt_user", "_sync_user_from_jwt"}
    assert not (names | imported) & banned


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_two_transactions_the_event_loses_and_leaves_the_winner_alone():
    """Real interleaving: the winner's INSERT is open and uncommitted while the
    event checks (absent) and INSERTs (blocks on the key); the winner commits;
    the event's INSERT fails on the pk, and it must return the row as is."""
    uid = str(uuid.uuid4())
    winner_inserted = threading.Event()
    event_done = threading.Event()
    state: dict = {}
    errors: list = []

    def winner():
        try:
            with transaction.atomic():
                _create_staff(uid)
                winner_inserted.set()
                deadline = time.monotonic() + 10
                with connection.cursor() as cur:
                    while time.monotonic() < deadline:
                        # pg_stat_activity is snapshotted once per transaction.
                        cur.execute("SELECT pg_stat_clear_snapshot()")
                        cur.execute(
                            "SELECT count(*) FROM pg_stat_activity "
                            "WHERE wait_event_type = 'Lock' AND datname = current_database()"
                        )
                        if cur.fetchone()[0]:
                            state["event_blocked"] = True
                            break
                        time.sleep(0.02)
                state["commit_at"] = time.monotonic()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            connections.close_all()

    def event():
        try:
            winner_inserted.wait(timeout=10)
            state["event_start"] = time.monotonic()
            state["result"] = ensure_shadow_user(
                uid, {"email": "event@example.com", "username": "from_event"}
            )
            state["event_end"] = time.monotonic()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            event_done.set()
            connections.close_all()

    with override_settings(JWT_CREATE_USERS_FROM_TOKEN=True):
        threads = [threading.Thread(target=winner), threading.Thread(target=event)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

    assert not errors, errors
    assert state.get("event_blocked"), "the event never waited on the winner's key"
    assert state["event_start"] < state["commit_at"] < state["event_end"]
    assert state["result"] is not None
    row = User.objects.get(pk=uid)
    assert User.objects.count() == 1
    assert (row.is_staff, row.is_superuser) == (True, True)
    assert row.email == "winner@example.com"
    assert list(row.staff_roles) == ["support"]
    assert row.username == "winner"
