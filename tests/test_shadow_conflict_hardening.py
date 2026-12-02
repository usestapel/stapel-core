"""Identity collisions on the mirrored user row: races, logs, phone, names.

Companion to ``tests/test_shadow_identity_conflict.py`` (the ``keep_both``
contract) and ``tests/test_shadow_rekey_command.py`` (the repair). Each class
here pins one property:

* a token and an event for the SAME id, racing past a held username, both end
  with that id's row; neither refuses an account whose row exists;
* the boot gate sees an unknown mode, and an active ``rekey`` is logged once
  per worker;
* a refusal logs no email, username or phone, and a refused id retrying is
  refused from a short-lived cache: one ERROR line, one INSERT;
* a phone collision on the token seam is a clean refusal that leaves no row
  behind and never poisons the caller's transaction, on create and on sync;
* the collision fallback name is built from the whole id in a namespace
  core's username validator refuses, so it cannot be squatted;
* a username that collides only after NFKC normalisation takes the fallback.
"""
import logging
import threading
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, connections, transaction
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from stapel_core.django import blacklist_checks  # noqa: F401 — registers the check
from stapel_core.django.jwt.utils import (
    ShadowUserConflict,
    get_or_create_user_from_jwt,
    resolve_jwt_user,
)
from stapel_core.django.users import ensure_shadow_user, shadow

User = get_user_model()
CONSUMER = dict(JWT_CREATE_USERS_FROM_TOKEN=True)

requires_postgres = pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="needs a real Postgres: set STAPEL_TEST_DATABASE_URL (MODULE.md)",
)


def _reserved(uid):
    return f"shadow_{uuid.UUID(str(uid)).hex}"


def _claims(uid, username, email=None, **extra):
    claims = {"user_id": str(uid), "username": username,
              "email": email or f"{username}@example.com",
              "is_active": True, "is_staff": False, "is_superuser": False}
    claims.update(extra)
    return claims


def _holder(username="taken", email="holder@example.com", **extra):
    return str(User.objects.create_user(
        pk=uuid.uuid4(), username=username, email=email, **extra).pk)


def _snapshot(pk):
    return User.objects.filter(pk=pk).values().get()


def _unique_index(column):
    with connection.cursor() as cur:
        cur.execute(f'CREATE UNIQUE INDEX users_{column}_uniq_t ON "users" ({column})')


def _inserts(ctx):
    return [q["sql"] for q in ctx.captured_queries
            if q["sql"].lstrip().upper().startswith("INSERT") and '"users"' in q["sql"]]


@pytest.fixture
def consumer():
    with override_settings(**CONSUMER):
        yield


class RecordingMetrics:
    def __init__(self):
        self.counters = []

    def counter(self, name, value=1.0, labels=None, *, description=""):
        self.counters.append((name, dict(labels or {})))

    def gauge(self, *a, **kw):  # pragma: no cover
        pass

    def histogram(self, *a, **kw):  # pragma: no cover
        pass

    def available(self):
        return True

    def conflicts(self):
        return [(labels["mode"], labels["outcome"]) for name, labels in self.counters
                if name.endswith("jwt_shadow_identity_conflict_total")]


@pytest.fixture
def recorded_metrics(monkeypatch):
    from stapel_core.observability import metrics as metrics_module

    backend = RecordingMetrics()
    monkeypatch.setattr(metrics_module, "get_backend", lambda: backend)
    return backend


class _LandAfterTheReRead:
    """Execute wrapper: once an INSERT into ``users`` has failed, land the
    competing row right after the next SELECT on ``users`` returns. That
    SELECT is the primary-key re-read, which has just answered "absent"."""

    def __init__(self, land):
        self._land = land
        self.insert_failed = False
        self.fired = False

    def __call__(self, execute, sql, params, many, context):
        head = sql.lstrip().upper()
        try:
            result = execute(sql, params, many, context)
        except IntegrityError:
            if head.startswith("INSERT") and '"users"' in sql:
                self.insert_failed = True
            raise
        if (self.insert_failed and not self.fired and head.startswith("SELECT")
                and '"users"' in sql):
            self.fired = True
            self._land()
        return result


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestTheSameIdRacingPastAHeldUsername:
    """F2: the row exists by the time the seam decides; it must not refuse."""

    def test_the_token_seam_returns_the_row_the_event_landed(self):
        holder = _holder()
        before = _snapshot(holder)
        uid = str(uuid.uuid4())
        race = _LandAfterTheReRead(
            lambda: ensure_shadow_user(uid, {"username": "taken"}))

        with connection.execute_wrapper(race):
            user, reason = resolve_jwt_user(_claims(uid, "taken"))

        assert race.fired, "the competing row never landed: the test saw nothing"
        assert reason is None
        assert str(user.pk) == uid
        assert User.objects.filter(pk=uid).count() == 1
        assert _snapshot(holder) == before

    def test_the_event_returns_the_row_the_token_landed(self):
        holder = _holder()
        before = _snapshot(holder)
        uid = str(uuid.uuid4())
        landed = {}

        def land():
            landed["row"] = _snapshot(
                get_or_create_user_from_jwt(_claims(uid, "taken", is_staff=True)).pk)

        race = _LandAfterTheReRead(land)
        with connection.execute_wrapper(race):
            user = ensure_shadow_user(uid, {"username": "taken"})

        assert race.fired, "the competing row never landed: the test saw nothing"
        assert user is not None and str(user.pk) == uid
        assert _snapshot(uid) == landed["row"]
        assert landed["row"]["is_staff"] is True
        assert _snapshot(holder) == before


def _race(fns):
    """Run *fns* in threads released together; ``(results, errors)``."""
    out, errors = [None] * len(fns), []
    barrier = threading.Barrier(len(fns))

    def call(i, fn):
        try:
            connection.ensure_connection()
            barrier.wait(timeout=10)
            out[i] = fn()
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))
        finally:
            connections.close_all()

    threads = [threading.Thread(target=call, args=(i, f)) for i, f in enumerate(fns)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return out, errors


RACE_ROUNDS = 60
RACE_SHAPES = ("tok+tok", "tok+evt", "evt+evt", "tok+evt-no-username", "tok+tok+evt+evt")


@requires_postgres
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("outer_atomic", [False, True], ids=["autocommit", "atomic"])
def test_token_and_event_on_one_id_with_a_held_username_postgres(outer_atomic):
    """Tokens and events for ONE id race past a username another id holds
    (a staff account). Every caller gets that id's row, the row is created
    under the reserved name (or the default one for a username-less event),
    it is staff only if a token said so, never superuser from an event, and
    the holder is untouched. Two ids racing for one free name both land."""

    def in_atomic(fn):
        if not outer_atomic:
            return fn

        def inner():
            with transaction.atomic():
                got = fn()
                User.objects.count()  # the caller's transaction is still usable
                return got
        return inner

    stats = {}
    with override_settings(**CONSUMER):
        for i in range(RACE_ROUNDS):
            held = f"held_{i}"
            holder = _holder(username=held, email=f"h{i}@example.com", is_staff=True)
            for shape in RACE_SHAPES:
                uid = uuid.uuid4()

                def tok(uid=uid):
                    return get_or_create_user_from_jwt(_claims(uid, held, is_staff=True))

                def evt(uid=uid):
                    return ensure_shadow_user(
                        uid, {"username": held, "is_staff": True, "is_superuser": True})

                def bare(uid=uid):
                    return ensure_shadow_user(uid, {})

                fns = {"tok+tok": [tok, tok], "tok+evt": [tok, evt], "evt+evt": [evt, evt],
                       "tok+evt-no-username": [tok, bare],
                       "tok+tok+evt+evt": [tok, tok, evt, evt]}[shape]
                out, errors = _race([in_atomic(f) for f in fns])
                row = User.objects.filter(pk=uid).first()
                kept = User.objects.get(pk=holder)
                clean = (
                    not errors
                    and all(o is not None and str(o.pk) == str(uid) for o in out)
                    and row is not None
                    and row.username in (_reserved(uid), f"user_{uid.hex[:12]}")
                    and kept.username == held and kept.is_staff
                    and row.is_superuser is False
                    and row.is_staff is shape.startswith("tok")
                )
                stats.setdefault(shape, []).append(
                    None if clean else (errors[:1], row and (row.username, row.is_staff)))
            a, b = uuid.uuid4(), uuid.uuid4()
            name = f"same_{i}"
            out, errors = _race([
                in_atomic(lambda: get_or_create_user_from_jwt(_claims(a, name))),
                in_atomic(lambda: ensure_shadow_user(b, {"username": name})),
            ])
            names = set(User.objects.filter(pk__in=[a, b]).values_list("username", flat=True))
            stats.setdefault("two ids, one free name", []).append(
                None if (not errors and all(o is not None for o in out) and len(names) == 2)
                else errors[:1])
    report = {shape: sum(r is not None for r in rounds) for shape, rounds in stats.items()}
    failed = {shape: [r for r in rounds if r is not None][:2]
              for shape, rounds in stats.items() if report[shape]}
    assert not failed, f"unclean rounds per shape (of {RACE_ROUNDS}): {report}; {failed}"


@pytest.mark.django_db
class TestTheModeCheckAtWorkerBoot:
    """F3: the boot roster sees the mode check."""

    @pytest.fixture(autouse=True)
    def fresh_announcement(self):
        from stapel_core.django import boot

        announced = getattr(boot, "_announced", set())
        announced.clear()
        yield
        announced.clear()

    def test_a_typo_refuses_the_worker(self):
        from stapel_core.django.boot import run_boot_gates

        with override_settings(STAPEL_JWT_SHADOW_IDENTITY_CONFLICT="keepboth"):
            ids = [f.id for f in run_boot_gates()]
        assert "stapel_core.jwt.E003" in ids

    def test_e003_cannot_be_silenced(self):
        from django.core import checks

        from stapel_core.django.boot import BOOT_GATE_TAGS
        from stapel_core.django.check_guard import SecurityCriticalError

        with override_settings(STAPEL_JWT_SHADOW_IDENTITY_CONFLICT="keepboth",
                               SILENCED_SYSTEM_CHECKS=["stapel_core.jwt.E003"]):
            found = [f for f in checks.run_checks(tags=list(BOOT_GATE_TAGS))
                     if f.id == "stapel_core.jwt.E003"]
        assert found and isinstance(found[0], SecurityCriticalError)
        assert not found[0].is_silenced()

    def test_rekey_is_logged_once_per_worker(self, caplog):
        from django.core.exceptions import MiddlewareNotUsed

        from stapel_core.django.boot import BootGateMiddleware

        with override_settings(STAPEL_JWT_SHADOW_IDENTITY_CONFLICT="rekey"), \
                caplog.at_level(logging.ERROR, logger="stapel_core.django.boot"):
            for _ in range(2):
                with pytest.raises(MiddlewareNotUsed):
                    BootGateMiddleware(lambda r: None)

        lines = [r for r in caplog.records
                 if "shadow_identity_rekey_active" in r.getMessage()]
        assert len(lines) == 1
        assert lines[0].levelno == logging.ERROR
        assert "stapel_core.jwt.W003" in lines[0].getMessage()

    def test_keep_both_logs_nothing(self, caplog):
        from django.core.exceptions import MiddlewareNotUsed

        from stapel_core.django.boot import BootGateMiddleware

        with caplog.at_level(logging.ERROR, logger="stapel_core.django.boot"), \
                pytest.raises(MiddlewareNotUsed):
            BootGateMiddleware(lambda r: None)
        assert not [r for r in caplog.records
                    if "shadow_identity_rekey_active" in r.getMessage()]


PII = ("pii.person@example.com", "pii_name", "+79991234567")


def _pii_in(records):
    leaks = []
    for record in records:
        texts = [record.getMessage(), repr(record.args), record.exc_text or ""]
        if record.exc_info:
            texts.append(logging.Formatter().formatException(record.exc_info))
        for value in PII:
            if any(value in t for t in texts):
                leaks.append((value, record.getMessage()[:120]))
    return leaks


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestARefusalLogsNoPersonalData:
    """F4: keys, ids and field names only; never the values."""

    @pytest.fixture(autouse=True)
    def held_email(self):
        _unique_index("email")
        _holder(username="someone", email=PII[0])

    def test_the_event_path(self, caplog):
        uid = str(uuid.uuid4())
        with caplog.at_level(logging.DEBUG):
            result = ensure_shadow_user(
                uid, {"username": PII[1], "email": PII[0], "phone": PII[2]})
        assert result is None
        assert caplog.records, "nothing was logged: the gate saw nothing"
        assert _pii_in(caplog.records) == []
        assert any("shadow_identity_conflict" in r.getMessage()
                   and r.levelno == logging.ERROR for r in caplog.records)
        assert any("payload_keys=" in r.getMessage() for r in caplog.records)

    def test_the_token_seam(self, caplog):
        uid = str(uuid.uuid4())
        with caplog.at_level(logging.DEBUG):
            user, reason = resolve_jwt_user(
                _claims(uid, PII[1], email=PII[0], phone=PII[2]))
        assert user is None and "ShadowUserConflict" in reason
        assert caplog.records
        assert _pii_in(caplog.records) == []

    def test_the_conflict_carries_no_database_text(self):
        with pytest.raises(ShadowUserConflict) as info:
            shadow.create_shadow_row(str(uuid.uuid4()), {"email": PII[0]})
        assert info.value.__cause__ is None
        assert info.value.__suppress_context__ is True
        assert PII[0] not in str(info.value)


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestARefusedIdRetrying:
    """F4: one ERROR line and one INSERT per window, however often it retries."""

    @pytest.fixture(autouse=True)
    def held_email(self):
        _unique_index("email")
        self.holder = _holder(username="someone", email="shared@example.com")

    def _retry(self, attempt, n=5):
        with CaptureQueriesContext(connection) as ctx:
            results = [attempt() for _ in range(n)]
        return results, ctx

    def _errors(self, caplog):
        return [r for r in caplog.records if r.levelno >= logging.ERROR
                and "shadow_identity_conflict" in r.getMessage()]

    def test_the_token_seam(self, caplog, recorded_metrics):
        uid = str(uuid.uuid4())
        claims = _claims(uid, "fresh", email="shared@example.com")
        with caplog.at_level(logging.INFO):
            results, ctx = self._retry(lambda: resolve_jwt_user(dict(claims)))
        assert [r[0] for r in results] == [None] * 5
        assert len(self._errors(caplog)) == 1
        assert len(_inserts(ctx)) == 1
        assert recorded_metrics.conflicts() == (
            [("keep_both", "refused")] + [("keep_both", "refused_cached")] * 4)

    def test_the_event_path(self, caplog, recorded_metrics):
        uid = str(uuid.uuid4())
        payload = {"username": "fresh", "email": "shared@example.com"}
        with caplog.at_level(logging.INFO):
            results, ctx = self._retry(lambda: ensure_shadow_user(uid, payload))
        assert results == [None] * 5
        assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1
        assert len(_inserts(ctx)) == 1
        assert recorded_metrics.conflicts() == (
            [("keep_both", "refused")] + [("keep_both", "refused_cached")] * 4)

    def test_a_row_that_appears_is_not_blocked(self):
        uid = str(uuid.uuid4())
        claims = _claims(uid, "fresh", email="shared@example.com")
        assert resolve_jwt_user(dict(claims))[0] is None
        User.objects.create_user(pk=uid, username="fresh", email="own@example.com")

        assert str(resolve_jwt_user(dict(claims))[0].pk) == uid
        assert str(ensure_shadow_user(uid, {"username": "fresh"}).pk) == uid

    def test_forgetting_the_refusal_lets_the_next_attempt_insert(self):
        uid = str(uuid.uuid4())
        payload = {"username": "fresh", "email": "shared@example.com"}
        assert ensure_shadow_user(uid, payload) is None
        assert shadow.shadow_refusal_cached("event", uid)

        shadow.forget_shadow_refusals(uid)

        assert not shadow.shadow_refusal_cached("event", uid)
        with CaptureQueriesContext(connection) as ctx:
            assert ensure_shadow_user(uid, payload) is None
        assert len(_inserts(ctx)) == 1

    def test_the_fallback_outcome_is_counted(self, recorded_metrics):
        _holder(username="taken", email="other@example.com")
        get_or_create_user_from_jwt(_claims(uuid.uuid4(), "taken", email="a@example.com"))
        ensure_shadow_user(str(uuid.uuid4()), {"username": "taken"})
        assert recorded_metrics.conflicts() == [
            ("keep_both", "fallback_username"), ("keep_both", "fallback_username")]


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestAPhoneHeldByAnotherAccountOnTheTokenSeam:
    """F5: a host unique index on phone."""

    PHONE = "+14155550100"

    @pytest.fixture(autouse=True)
    def held_phone(self):
        _unique_index("phone")
        self.holder = _holder(username="phoneowner", email="p@example.com",
                              phone=self.PHONE)
        self.before = _snapshot(self.holder)

    def test_create_is_refused_and_leaves_no_row(self):
        uid = str(uuid.uuid4())
        user, reason = resolve_jwt_user(
            _claims(uid, "ph_fresh", phone=self.PHONE, is_staff=True))
        assert user is None and "ShadowUserConflict" in reason
        assert not User.objects.filter(pk=uid).exists()
        assert _snapshot(self.holder) == self.before

    def test_create_inside_the_callers_transaction(self):
        uid = str(uuid.uuid4())
        with transaction.atomic():
            user = get_or_create_user_from_jwt(
                _claims(uid, "ph_fresh", phone=self.PHONE))
            assert user is None
            assert User.objects.filter(pk=self.holder).exists()
        assert not User.objects.filter(pk=uid).exists()

    def test_sync_keeps_the_rows_phone_and_still_applies_the_flags(self, caplog):
        uid = str(uuid.uuid4())
        User.objects.create_user(pk=uid, username="own", email="own@example.com",
                                 phone="+14155550199", is_staff=True)
        with caplog.at_level(logging.WARNING), transaction.atomic():
            user = get_or_create_user_from_jwt(
                _claims(uid, "own", email="own2@example.com", phone=self.PHONE))
            assert user is not None and str(user.pk) == uid
            assert User.objects.filter(pk=self.holder).exists()
        row = User.objects.get(pk=uid)
        assert row.phone == "+14155550199"
        assert row.is_staff is False
        assert row.email == "own2@example.com"
        assert _snapshot(self.holder) == self.before
        assert any("shadow_identity_conflict" in r.getMessage()
                   and "path=sync" in r.getMessage() for r in caplog.records)
        assert self.PHONE not in " ".join(r.getMessage() for r in caplog.records)


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestTheFallbackNameCannotBeSquatted:
    """F6: ``user_<hex12>`` passes the username validator; the collision
    fallback is ``shadow_<full hex>``, which does not."""

    def _squat(self, uid):
        return _holder(username=f"user_{uuid.UUID(uid).hex[:12]}",
                       email="squatter@example.com")

    def test_the_event_path_without_a_username(self):
        uid = str(uuid.uuid4())
        self._squat(uid)
        user = ensure_shadow_user(uid, {"email": "victim@example.com"})
        assert user is not None
        assert User.objects.get(pk=uid).username == _reserved(uid)

    def test_the_token_seam(self):
        uid = str(uuid.uuid4())
        _holder()
        self._squat(uid)
        user, reason = resolve_jwt_user(_claims(uid, "taken"))
        assert reason is None
        assert user.username == _reserved(uid)

    def test_the_event_path_guest_takes_the_same_reserved_name(self):
        _holder(username="anon_shared")
        uid = str(uuid.uuid4())
        user = ensure_shadow_user(uid, {"username": "anon_shared", "is_anonymous": True})
        assert user.username == _reserved(uid)
        assert user.is_anonymous is True

    def test_the_token_seam_guest_takes_the_same_reserved_name(self):
        _holder(username="anon_shared")
        uid = str(uuid.uuid4())
        user = get_or_create_user_from_jwt(
            _claims(uid, "anon_shared", email="", is_anonymous=True))
        assert user.username == _reserved(uid)

    def test_a_default_name_without_a_collision_is_unchanged(self):
        uid = str(uuid.uuid4())
        user = ensure_shadow_user(uid, {})
        assert user.username == f"user_{uuid.UUID(uid).hex[:12]}"


class TestTheValidatorReservesTheNamespace:
    def test_a_reserved_name_is_refused(self):
        from stapel_core.django.users.validators import StapelUsernameValidator

        validate = StapelUsernameValidator()
        for name in (_reserved(uuid.uuid4()), _reserved(uuid.uuid4()).upper()):
            with pytest.raises(ValidationError):
                validate(name)
        for name in ("shadow_hunter", "shadow_" + "a" * 31, "user_0123456789ab",
                     "org/shadow_x", "alice"):
            validate(name)

    @pytest.mark.django_db
    def test_an_existing_row_is_unaffected(self):
        name = _reserved(uuid.uuid4())
        user = User.objects.create_user(pk=uuid.uuid4(), username=name)
        user.first_name = "Kept"
        user.save()
        assert User.objects.get(pk=user.pk).username == name


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestAUsernameEqualAfterNormalisation:
    """F8: ``ｔａｋｅｎ`` (fullwidth) is ``taken`` after NFKC, which is what the
    INSERT stores and collides on."""

    FULLWIDTH = "ｔａｋｅｎ"

    def test_the_token_seam_takes_the_fallback(self):
        holder = _holder()
        uid = str(uuid.uuid4())
        user, reason = resolve_jwt_user(_claims(uid, self.FULLWIDTH, email="fw@example.com"))
        assert reason is None
        assert user.username == _reserved(uid)
        assert User.objects.get(pk=holder).username == "taken"

    def test_the_event_path_takes_the_fallback(self):
        _holder()
        uid = str(uuid.uuid4())
        user = ensure_shadow_user(uid, {"username": self.FULLWIDTH})
        assert user.username == _reserved(uid)


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestTheConflictLineNamesTheHolderAndTheRepair:
    """F1(d): ``other_id=<holder pk>`` and the command, on both paths."""

    def _line(self, caplog, outcome):
        lines = [r.getMessage() for r in caplog.records
                 if "shadow_identity_conflict" in r.getMessage()
                 and f"outcome={outcome}" in r.getMessage()]
        assert len(lines) == 1, lines
        return lines[0]

    @pytest.mark.parametrize("path", ["token", "event"])
    def test_the_fallback_line(self, caplog, path):
        holder = _holder()
        uid = str(uuid.uuid4())
        with caplog.at_level(logging.WARNING):
            if path == "token":
                get_or_create_user_from_jwt(_claims(uid, "taken", email="x@example.com"))
            else:
                ensure_shadow_user(uid, {"username": "taken"})
        line = self._line(caplog, "fallback_username")
        assert f"other_id={holder}" in line
        assert f"rekey_shadow_user {holder} {uid} --merge-into-existing" in line

    @pytest.mark.parametrize("path", ["token", "event"])
    def test_the_refusal_line(self, caplog, path):
        _unique_index("email")
        holder = _holder(username="someone", email="shared@example.com")
        uid = str(uuid.uuid4())
        with caplog.at_level(logging.WARNING):
            if path == "token":
                resolve_jwt_user(_claims(uid, "fresh", email="shared@example.com"))
            else:
                ensure_shadow_user(uid, {"username": "fresh", "email": "shared@example.com"})
        line = self._line(caplog, "refused")
        assert f"other_id={holder}" in line
        assert "manage.py rekey_shadow_user" in line
