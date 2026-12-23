"""The first-sight INSERT of a shadow row never fails on the server.

Two writers that see the same new account at once (two consumers of the same
registration event, two requests carrying its first token, or one of each)
both find no row and both insert it. The loser used to send its INSERT
anyway, catch the ``IntegrityError`` and return the winner's row: correct for
the caller, but every loss was a statement the database executed and
rejected, logged by PostgreSQL at ERROR level (``duplicate key value violates
unique constraint "users_pkey"``). A routine race filled the server log with
errors and hid real ones.

The observer here is a ``connection.execute_wrapper`` on every connection
taking part: it records each statement and each one that raised. A statement
the server refuses raises in the driver, so "no statement raised" means the
server reported no error to these connections. What it cannot see: statements
sent around Django's cursor (none on these paths) and the server's log file
itself.

The save semantics callers rely on are pinned too. The row is still written
by ``Model.save()``, so the model's ``save()`` normalisation and the
``pre_save``/``post_save`` receivers keep running; a bulk INSERT would skip
all three.
"""
import threading
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.db.models.signals import post_save, pre_save
from django.test import override_settings

from stapel_core.django.jwt import utils as jwt_utils
from stapel_core.django.jwt.utils import get_or_create_user_from_jwt
from stapel_core.django.users import ensure_shadow_user
from stapel_core.django.users.shadow import create_shadow_row

CONSUMER = dict(JWT_CREATE_USERS_FROM_TOKEN=True)

requires_postgres = pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="needs a real Postgres: set STAPEL_TEST_DATABASE_URL (MODULE.md)",
)


@pytest.fixture(params=["keep_both", "rekey"])
def identity_conflict_mode(request):
    with override_settings(STAPEL_JWT_SHADOW_IDENTITY_CONFLICT=request.param):
        yield request.param


class Statements:
    """``execute_wrapper`` that records statements and failures.

    With *barrier*, the first SELECT on the user table (the "is the row
    there?" check of both seams) waits for the other writer, so both have
    seen no row before either inserts.
    """

    def __init__(self, barrier=None):
        self.table = get_user_model()._meta.db_table
        self.barrier = barrier
        self.sent: list[str] = []
        self.failed: list[tuple[str, str]] = []
        self._waited = False

    def __call__(self, execute, sql, params, many, context):
        self.sent.append(sql)
        try:
            result = execute(sql, params, many, context)
        except Exception as exc:
            self.failed.append((sql, f"{type(exc).__name__}: {exc}"))
            raise
        if (
            self.barrier is not None
            and not self._waited
            and sql.lstrip().upper().startswith("SELECT")
            and f'FROM "{self.table}"' in sql
        ):
            self._waited = True
            self.barrier.wait(timeout=10)
        return result

    def _starting(self, verb):
        prefix = f'{verb} "{self.table}"'
        return [s for s in self.sent if s.lstrip().upper().startswith(prefix.upper())]

    @property
    def inserts(self):
        return self._starting("INSERT INTO")

    @property
    def updates(self):
        return self._starting("UPDATE")


def _claim(uid, username, **extra):
    claim = {
        "user_id": str(uid),
        "username": username,
        "email": f"{username}@example.com",
        "is_active": True,
        "is_staff": False,
        "is_superuser": False,
    }
    claim.update(extra)
    return claim


class _LoserManager:
    """The manager as the loser of the race sees it: ``get`` misses while
    the table already holds the winner's row. Everything else is real."""

    def __init__(self, real, does_not_exist):
        self._real = real
        self._exc = does_not_exist

    def get(self, *_args, **_kwargs):
        raise self._exc

    def __getattr__(self, name):
        return getattr(self._real, name)


def _losing_user_model():
    User = get_user_model()

    class Losing:
        DoesNotExist = User.DoesNotExist
        objects = _LoserManager(User.objects, User.DoesNotExist("raced"))

    return Losing


@pytest.mark.django_db
class TestTheLoserSendsNothingTheServerRefuses:
    @override_settings(**CONSUMER)
    def test_event_loser_returns_the_row_untouched_without_a_failing_insert(self):
        User = get_user_model()
        uid = str(uuid.uuid4())
        winner = User.objects.create_user(
            pk=uid, username="winner", email="winner@example.com", is_staff=True
        )

        statements = Statements()
        with connection.execute_wrapper(statements):
            user = create_shadow_row(uid, {"username": "loser", "email": "loser@example.com"})

        assert statements.failed == []
        assert statements.inserts == []
        assert statements.updates == []
        assert str(user.pk) == str(winner.pk) == uid
        assert user.username == "winner"
        stored = User.objects.get(pk=uid)
        assert (stored.username, stored.email, stored.is_staff) == (
            "winner", "winner@example.com", True,
        )
        assert User.objects.count() == 1

    @override_settings(**CONSUMER)
    def test_token_loser_applies_its_claims_without_a_failing_insert(
        self, monkeypatch, identity_conflict_mode
    ):
        User = get_user_model()
        uid = uuid.uuid4()
        User.objects.create_user(pk=uid, username="racer", email="stale@example.com")
        monkeypatch.setattr(jwt_utils, "_get_user_model", _losing_user_model)
        claim = _claim(uid, "racer", email="fresh@example.com", is_staff=True)
        claim["staff_roles"] = ["support"]

        statements = Statements()
        with connection.execute_wrapper(statements):
            user = get_or_create_user_from_jwt(claim)

        assert statements.failed == []
        assert statements.inserts == []
        assert user is not None and str(user.pk) == str(uid)
        stored = User.objects.get(pk=uid)
        assert stored.email == "fresh@example.com"
        assert stored.is_staff is True
        assert list(stored.staff_roles) == ["support"]
        assert User.objects.count() == 1


@pytest.mark.django_db
class TestTheRowIsStillWrittenBySave:
    """What a bulk INSERT would drop. Each assertion names one of them."""

    @override_settings(**CONSUMER)
    def test_save_signals_fire_once_for_the_created_row(self):
        User = get_user_model()
        uid = str(uuid.uuid4())
        seen = []

        def before(sender, instance, **kwargs):
            seen.append(("pre_save", str(instance.pk)))

        def after(sender, instance, created, **kwargs):
            seen.append(("post_save", str(instance.pk), created))

        pre_save.connect(before, sender=User, dispatch_uid="shadow-insert-pre")
        post_save.connect(after, sender=User, dispatch_uid="shadow-insert-post")
        try:
            user = ensure_shadow_user(uid, {"username": "signalled"})
        finally:
            pre_save.disconnect(sender=User, dispatch_uid="shadow-insert-pre")
            post_save.disconnect(sender=User, dispatch_uid="shadow-insert-post")

        assert user is not None
        assert seen == [("pre_save", uid), ("post_save", uid, True)]

    @override_settings(**CONSUMER)
    def test_the_models_save_normalisation_runs(self):
        user = ensure_shadow_user(str(uuid.uuid4()), {"phone": "+1 650-253-0000"})

        assert user is not None
        stored = get_user_model().objects.get(pk=user.pk)
        assert stored.phone == "+16502530000"
        assert stored.has_usable_password() is False

    @override_settings(**CONSUMER)
    def test_the_returned_instance_is_saved_not_adding(self):
        user = ensure_shadow_user(str(uuid.uuid4()), {"username": "state"})

        assert user._state.adding is False
        assert user._state.db == "default"


@pytest.mark.django_db
class TestInsideTheCallersTransaction:
    @override_settings(**CONSUMER)
    def test_event_loser_inside_an_outer_atomic_leaves_it_usable(self):
        from django.db import transaction

        User = get_user_model()
        uid = str(uuid.uuid4())
        User.objects.create_user(pk=uid, username="winner")

        statements = Statements()
        with connection.execute_wrapper(statements), transaction.atomic():
            user = create_shadow_row(uid, {"username": "loser"})
            assert User.objects.filter(pk=uid).count() == 1

        assert statements.failed == []
        assert statements.inserts == []
        assert user.username == "winner"


class ReadsFromReplica:
    """Reads of the user table go to a replica that never caught up."""

    def db_for_read(self, model, **hints):
        return "replica" if model._meta.db_table == "users" else None

    def db_for_write(self, model, **hints):
        return "default"

    def allow_relation(self, *args, **kwargs):
        return True

    def allow_migrate(self, db, app_label, **hints):
        return None


@pytest.mark.django_db(databases=["default", "replica"])
class TestALaggingReadReplica:
    def test_token_loser_checks_the_write_alias_and_applies_its_claims(
        self, identity_conflict_mode
    ):
        User = get_user_model()
        uid = uuid.uuid4()
        User.objects.db_manager("default").create_user(
            pk=uid, username="racer", email="stale@example.com"
        )
        assert not User.objects.using("replica").filter(pk=uid).exists()

        primary, replica = Statements(), Statements()
        with override_settings(DATABASE_ROUTERS=[ReadsFromReplica()], **CONSUMER):
            with connections["default"].execute_wrapper(primary), \
                    connections["replica"].execute_wrapper(replica):
                user = get_or_create_user_from_jwt(
                    _claim(uid, "racer", email="fresh@example.com")
                )

        assert primary.failed == [] and replica.failed == []
        assert primary.inserts == []
        assert user is not None and str(user.pk) == str(uid)
        stored = User.objects.using("default").get(pk=uid)
        assert stored.email == "fresh@example.com"
        assert User.objects.using("default").count() == 1


@pytest.mark.django_db
class TestTheRekeyRecreate:
    @override_settings(STAPEL_JWT_SHADOW_IDENTITY_CONFLICT="rekey", **CONSUMER)
    def test_a_row_landing_before_the_recreate_stops_it_before_the_delete(self):
        """``rekey`` deletes the row holding the token's email and creates
        the row under the token's id. When that id's row lands in between,
        nothing is deleted and no INSERT is sent on the id."""
        User = get_user_model()
        uid, old_pk = uuid.uuid4(), uuid.uuid4()
        User.objects.create_user(pk=old_pk, username="holder", email="holder@example.com")
        table = User._meta.db_table
        landed = {}

        class LandOnEmailLookup(Statements):
            def __call__(self, execute, sql, params, many, context):
                result = super().__call__(execute, sql, params, many, context)
                if (not landed and sql.lstrip().upper().startswith("SELECT")
                        and f'"{table}"."email" =' in sql):
                    landed["row"] = User.objects.create_user(pk=uid, username="landed")
                return result

        statements = LandOnEmailLookup()
        with connection.execute_wrapper(statements):
            user = get_or_create_user_from_jwt(
                _claim(uid, "holder", email="holder@example.com")
            )

        assert landed, "the competing row never landed: the test saw nothing"
        on_the_id = [f for f in statements.failed
                     if "users.id" in f[1] or "users_pkey" in f[1]]
        assert on_the_id == []
        assert user is None
        assert User.objects.filter(pk=old_pk, username="holder").exists()
        assert User.objects.filter(pk=uid, username="landed").exists()


class TestTheLockKey:
    """The event path gets the id as text, the token path as a claim; both
    must take the same lock or a race between them is not serialised."""

    def test_every_spelling_of_one_id_takes_one_key(self):
        from stapel_core.django.users.shadow import _insert_lock_key

        uid = uuid.uuid4()
        keys = {
            _insert_lock_key(uid),
            _insert_lock_key(str(uid)),
            _insert_lock_key(str(uid).upper()),
            _insert_lock_key(f" {uid.hex} "),
        }
        assert len(keys) == 1
        assert -(2**31) <= keys.pop() < 2**31
        assert _insert_lock_key(uid) != _insert_lock_key(uuid.uuid4())
        assert _insert_lock_key("42") == _insert_lock_key(42)

    @pytest.mark.django_db
    def test_postgresql_takes_the_advisory_lock_before_the_re_read(self, monkeypatch):
        from stapel_core.django.users import shadow

        sent = []

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql, params):
                sent.append((sql, list(params)))

        class Postgres:
            vendor = "postgresql"

            def cursor(self):
                return Cursor()

        monkeypatch.setattr("django.db.connections", {"default": Postgres()})
        uid = str(uuid.uuid4())

        absent = shadow._shadow_row_absent_locked(
            get_user_model().objects, uid, "default"
        )

        assert absent is True
        assert sent == [(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            [shadow._INSERT_LOCK_CLASS, shadow._insert_lock_key(uid)],
        )]


def _race(targets):
    """Run *targets* on their own threads and connections, each behind the
    shared barrier. Returns ``(results, errors, statements)`` in order."""
    barrier = threading.Barrier(len(targets))
    results = [None] * len(targets)
    errors: list = []
    recorders = [Statements(barrier) for _ in targets]

    def run(index, target):
        try:
            with connection.execute_wrapper(recorders[index]):
                results[index] = target()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=run, args=(i, t)) for i, t in enumerate(targets)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return results, errors, recorders


@requires_postgres
@pytest.mark.django_db(transaction=True)
class TestConcurrentFirstSight:
    def _assert_one_clean_row(self, uid, results, errors, recorders):
        User = get_user_model()
        assert not errors, errors
        assert [f for r in recorders for f in r.failed] == []
        assert sum(len(r.inserts) for r in recorders) == 1
        assert User.objects.filter(pk=uid).count() == 1
        assert all(r is not None and str(r.pk) == str(uid) for r in results)

    def test_two_event_consumers(self):
        uid = str(uuid.uuid4())
        payload = {"username": "eventual", "email": "eventual@example.com"}

        with override_settings(**CONSUMER):
            results, errors, recorders = _race(
                [lambda: ensure_shadow_user(uid, dict(payload))] * 2
            )

        self._assert_one_clean_row(uid, results, errors, recorders)
        assert {r.username for r in results} == {"eventual"}
        assert [r.updates for r in recorders] == [[], []]

    def test_two_first_tokens(self, monkeypatch, identity_conflict_mode):
        uid = uuid.uuid4()
        claim = _claim(uid, "tokened", staff_roles=["support"])
        synced = []
        real_sync = jwt_utils._sync_user_from_jwt

        def spy(user, *args, **kwargs):
            synced.append(str(user.pk))
            return real_sync(user, *args, **kwargs)

        monkeypatch.setattr(jwt_utils, "_sync_user_from_jwt", spy)
        with override_settings(**CONSUMER):
            results, errors, recorders = _race(
                [lambda: get_or_create_user_from_jwt(dict(claim))] * 2
            )

        self._assert_one_clean_row(uid, results, errors, recorders)
        assert synced == [str(uid)]
        stored = get_user_model().objects.get(pk=uid)
        assert list(stored.staff_roles) == ["support"]

    def test_an_event_consumer_and_a_first_token(self, identity_conflict_mode):
        uid = uuid.uuid4()

        with override_settings(**CONSUMER):
            results, errors, recorders = _race([
                lambda: ensure_shadow_user(str(uid), {"username": "mixed"}),
                lambda: get_or_create_user_from_jwt(_claim(uid, "mixed")),
            ])

        self._assert_one_clean_row(uid, results, errors, recorders)

    def test_two_event_consumers_inside_outer_transactions(self):
        """The lock lives until the caller's transaction ends: the loser waits
        for the winner's COMMIT, then finds the row."""
        import time

        from django.db import transaction

        uid = str(uuid.uuid4())

        def consume():
            with transaction.atomic():
                user = ensure_shadow_user(uid, {"username": "outer"})
                time.sleep(0.2)
                assert get_user_model().objects.filter(pk=uid).count() == 1
            return user

        with override_settings(**CONSUMER):
            results, errors, recorders = _race([consume, consume])

        self._assert_one_clean_row(uid, results, errors, recorders)


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_repeatable_read_loser_still_sends_the_refused_insert():
    """Known limitation, pinned: under REPEATABLE READ the loser's snapshot
    is taken before it waits, so after the lock it still sees no row, sends
    its INSERT and loses on the primary key, as before the lock existed. The
    caller's transaction stays usable; the event is refused (``None``)."""
    from django.db import transaction

    uid = str(uuid.uuid4())
    snapshot_taken, winner_done = threading.Event(), threading.Event()
    state: dict = {}
    errors: list = []
    loser_statements = Statements()

    def loser():
        try:
            with connection.execute_wrapper(loser_statements), transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                state["before"] = get_user_model().objects.filter(pk=uid).exists()
                snapshot_taken.set()
                winner_done.wait(timeout=10)
                state["result"] = ensure_shadow_user(uid, {"username": "late"})
                state["usable"] = get_user_model().objects.count() >= 0
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            connections.close_all()

    def winner():
        try:
            snapshot_taken.wait(timeout=10)
            state["winner"] = ensure_shadow_user(uid, {"username": "early"})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            winner_done.set()
            connections.close_all()

    with override_settings(**CONSUMER):
        threads = [threading.Thread(target=loser), threading.Thread(target=winner)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

    assert not errors, errors
    assert state["before"] is False
    assert state["winner"] is not None
    assert state["result"] is None
    assert state["usable"] is True
    assert [f[1].split("\n")[0] for f in loser_statements.failed] == [
        'IntegrityError: duplicate key value violates unique constraint "users_pkey"'
    ]
    assert get_user_model().objects.get(pk=uid).username == "early"
