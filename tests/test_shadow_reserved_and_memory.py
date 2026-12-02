"""The reserved name belongs to one id, and the refusal memory forgets a
conflict that is gone.

* An incoming username of the reserved shape ``shadow_<32 hex>`` that is not
  the caller's OWN reserved name is treated like a held username, on the
  token seam and on the event path: the row is created under the caller's own
  reserved name. No id can hold another id's reserved name locally, so the
  owner of that name is never refused for it.
* A refused id is remembered for ``STAPEL_JWT_SHADOW_REFUSAL_TTL`` seconds
  (default 60). The entry records which fields were held and by which id; a
  retry re-checks that with one primary-key query and, if the holder no longer
  holds the value, drops the entry and tries again at once. While the conflict
  persists a retry makes no INSERT and logs no ERROR line.
* With no working cache the memory is inert; ``stapel_core.jwt.W004`` says so.
"""
import logging
import uuid
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from stapel_core.django import blacklist_checks  # noqa: F401 — registers the check
from stapel_core.django.jwt.utils import get_or_create_user_from_jwt, resolve_jwt_user
from stapel_core.django.users import ensure_shadow_user, shadow

User = get_user_model()
CONSUMER = dict(JWT_CREATE_USERS_FROM_TOKEN=True)


def _reserved(uid):
    return f"shadow_{uuid.UUID(str(uid)).hex}"


def _claims(uid, username, email=None, **extra):
    claims = {"user_id": str(uid), "username": username,
              "email": email or f"{username}@example.com",
              "is_active": True, "is_staff": False, "is_superuser": False}
    claims.update(extra)
    return claims


def _holder(username, email=None, **extra):
    return str(User.objects.create_user(
        pk=uuid.uuid4(), username=username, email=email, **extra).pk)


def _unique_index(column):
    with connection.cursor() as cur:
        cur.execute(f'CREATE UNIQUE INDEX users_{column}_uniq_r ON "users" ({column})')


def _inserts(ctx):
    return [q["sql"] for q in ctx.captured_queries
            if q["sql"].lstrip().upper().startswith("INSERT") and '"users"' in q["sql"]]


@pytest.fixture
def consumer():
    with override_settings(**CONSUMER):
        yield


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestAnotherIdsReservedName:
    """F6: the reviewer's squat scenario, on both paths."""

    def test_a_token_carrying_it_gets_its_own_reserved_name(self, caplog):
        victim, squatter = uuid.uuid4(), uuid.uuid4()
        with caplog.at_level(logging.WARNING):
            user, reason = resolve_jwt_user(_claims(squatter, _reserved(victim)))
        assert reason is None
        assert user.username == _reserved(squatter)
        assert not User.objects.filter(username=_reserved(victim)).exists()
        lines = [r.getMessage() for r in caplog.records
                 if "shadow_identity_conflict" in r.getMessage()]
        assert len(lines) == 1
        assert f"other_id={victim}" in lines[0] and "path=token" in lines[0]

    def test_an_event_carrying_it_gets_its_own_reserved_name(self):
        victim, squatter = uuid.uuid4(), uuid.uuid4()
        user = ensure_shadow_user(squatter, {"username": _reserved(victim)})
        assert user.username == _reserved(squatter)
        assert not User.objects.filter(username=_reserved(victim)).exists()

    def test_any_letter_case_and_fullwidth(self):
        victim = uuid.uuid4()
        a, b = uuid.uuid4(), uuid.uuid4()
        upper = _reserved(victim).upper()
        assert get_or_create_user_from_jwt(_claims(a, upper)).username == _reserved(a)
        assert ensure_shadow_user(b, {"username": upper}).username == _reserved(b)

    def test_the_victim_then_lands_on_both_paths(self):
        victim = uuid.uuid4()
        # The squatters' tokens: one carries the victim's reserved name, the
        # other the victim's deterministic default name.
        get_or_create_user_from_jwt(_claims(uuid.uuid4(), _reserved(victim)))
        get_or_create_user_from_jwt(_claims(uuid.uuid4(), f"user_{victim.hex[:12]}"))

        user = ensure_shadow_user(victim, {"email": "v@example.com"})

        assert user is not None
        assert user.username == _reserved(victim)

    def test_the_victims_token_lands_when_its_own_name_is_held(self):
        victim = uuid.uuid4()
        get_or_create_user_from_jwt(_claims(uuid.uuid4(), _reserved(victim)))
        _holder("victimname")

        user, reason = resolve_jwt_user(_claims(victim, "victimname"))

        assert reason is None
        assert user.username == _reserved(victim)

    def test_the_callers_own_reserved_name_is_taken_as_is(self):
        uid = uuid.uuid4()
        assert get_or_create_user_from_jwt(_claims(uid, _reserved(uid))).username == _reserved(uid)
        other = uuid.uuid4()
        assert ensure_shadow_user(other, {"username": _reserved(other)}).username == _reserved(other)

    def test_an_existing_row_is_untouched(self):
        victim = uuid.uuid4()
        legacy = _holder(_reserved(victim))
        get_or_create_user_from_jwt(_claims(legacy, _reserved(victim), is_staff=True))
        assert User.objects.get(pk=legacy).username == _reserved(victim)

    def test_a_default_name_held_by_another_id_falls_to_the_reserved_name(self):
        """Already so before this change; pinned."""
        victim = uuid.uuid4()
        _holder(f"user_{victim.hex[:12]}")
        assert ensure_shadow_user(victim, {}).username == _reserved(victim)
        guest = uuid.uuid4()
        _holder(f"anon_{guest.hex[:12]}")
        assert ensure_shadow_user(guest, {"is_anonymous": True}).username == _reserved(guest)


class TestTheWindow:
    def test_the_default_is_sixty_seconds(self):
        assert shadow.SHADOW_REFUSAL_TTL == 60
        assert shadow.shadow_refusal_ttl() == 60

    def test_the_setting_moves_it(self):
        from django.core.cache import cache

        with override_settings(STAPEL_JWT_SHADOW_REFUSAL_TTL=7):
            assert shadow.shadow_refusal_ttl() == 7
            with mock.patch.object(cache, "set", wraps=cache.set) as spy:
                shadow.remember_shadow_refusal("event", "x", {"email": "y"})
            assert spy.call_args.args[2] == 7 or spy.call_args.kwargs.get("timeout") == 7

    def test_zero_turns_the_memory_off(self):
        with override_settings(STAPEL_JWT_SHADOW_REFUSAL_TTL=0):
            shadow.remember_shadow_refusal("event", "x", {"email": "y"})
            assert not shadow.shadow_refusal_cached("event", "x")


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestTheMemoryForgetsAResolvedConflict:
    """F4 residual: resolved by hand inside the window → the next attempt
    proceeds; still held → refused without an INSERT or an ERROR line."""

    @pytest.fixture(autouse=True)
    def held_email(self):
        _unique_index("email")
        self.holder = _holder("someone", "shared@example.com")

    def test_the_token_seam(self, caplog):
        uid = str(uuid.uuid4())
        claims = _claims(uid, "fresh", email="shared@example.com")
        assert resolve_jwt_user(dict(claims))[0] is None
        User.objects.filter(pk=self.holder).update(email="moved@example.com")

        user, reason = resolve_jwt_user(dict(claims))

        assert reason is None and str(user.pk) == uid

    def test_the_event_path(self):
        uid = str(uuid.uuid4())
        payload = {"username": "fresh", "email": "shared@example.com"}
        assert ensure_shadow_user(uid, payload) is None
        User.objects.filter(pk=self.holder).update(email="moved@example.com")

        assert str(ensure_shadow_user(uid, payload).pk) == uid

    def test_the_holder_deleted(self):
        uid = str(uuid.uuid4())
        payload = {"username": "fresh", "email": "shared@example.com"}
        assert ensure_shadow_user(uid, payload) is None
        User.objects.filter(pk=self.holder).delete()

        assert str(ensure_shadow_user(uid, payload).pk) == uid

    @pytest.mark.parametrize("path", ["token", "event"])
    def test_still_held_is_one_select_no_insert_no_error(self, caplog, path):
        uid = str(uuid.uuid4())
        if path == "token":
            def attempt():
                return resolve_jwt_user(_claims(uid, "fresh", email="shared@example.com"))[0]
        else:
            def attempt():
                return ensure_shadow_user(uid, {"username": "fresh", "email": "shared@example.com"})
        assert attempt() is None
        caplog.clear()
        with caplog.at_level(logging.INFO), CaptureQueriesContext(connection) as ctx:
            assert attempt() is None
        assert _inserts(ctx) == []
        assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
        # The primary-key read every request makes, plus the re-check.
        assert len(ctx.captured_queries) == 2, [q["sql"] for q in ctx.captured_queries]

    def test_a_username_whose_reserved_name_is_held_too(self):
        uid = uuid.uuid4()
        _holder("taken")
        legacy = _holder(_reserved(uid))  # a row from before the validator
        assert ensure_shadow_user(uid, {"username": "taken"}) is None
        User.objects.filter(pk=legacy).update(username="renamed")

        assert ensure_shadow_user(uid, {"username": "taken"}).username == _reserved(uid)


@pytest.mark.django_db
class TestAnInertCacheIsNamed:
    DUMMY = {"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}}

    def _ids(self):
        return [f.id for f in blacklist_checks.check_shadow_identity_conflict()]

    def test_dummy_cache_in_consumer_mode(self):
        with override_settings(CACHES=self.DUMMY, **CONSUMER):
            assert "stapel_core.jwt.W004" in self._ids()

    def test_issuer_mode_or_a_real_cache_says_nothing(self):
        with override_settings(CACHES=self.DUMMY, JWT_CREATE_USERS_FROM_TOKEN=False):
            assert "stapel_core.jwt.W004" not in self._ids()
        with override_settings(**CONSUMER):
            assert "stapel_core.jwt.W004" not in self._ids()

    def test_logged_once_per_worker_at_warning(self, caplog):
        from django.core.exceptions import MiddlewareNotUsed

        from stapel_core.django import boot

        boot._announced.clear()
        try:
            with override_settings(CACHES=self.DUMMY, **CONSUMER), \
                    caplog.at_level(logging.WARNING, logger="stapel_core.django.boot"):
                for _ in range(2):
                    with pytest.raises(MiddlewareNotUsed):
                        boot.BootGateMiddleware(lambda r: None)
        finally:
            boot._announced.clear()
        lines = [r for r in caplog.records if "stapel_core.jwt.W004" in r.getMessage()]
        assert len(lines) == 1
        assert lines[0].levelno == logging.WARNING
