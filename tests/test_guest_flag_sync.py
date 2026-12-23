"""Who decides whether a row is a guest, and what a copy says before anybody
told it.

The issuer's row decides at the issuer. In a service that holds copies a token
may report that a guest signed up, and never the reverse: it says what was true
when it was issued. An event is the issuer's statement and is applied as sent.
A copy created without the flag is neither: ``guest_status`` answers ``None``.
"""
import uuid
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.db import connection
from django.db.models.signals import post_save
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils.module_loading import import_string

from stapel_core.django.jwt.utils import (
    get_or_create_user_from_jwt,
    serialize_user_to_jwt_data,
)
from stapel_core.django.users import ensure_shadow_user, guest_status
from tests.test_inactive_identity import CONSUMER, ask, handshake, jwt_provider

User = get_user_model()
pytestmark = pytest.mark.django_db

GUEST = {"is_anonymous": True, "auth_type": "anonymous"}
REGISTERED = {"is_anonymous": False, "auth_type": "phone"}


@pytest.fixture(params=[True, False], ids=["consumer", "issuer"])
def consumer(request):
    with override_settings(JWT_CREATE_USERS_FROM_TOKEN=request.param):
        yield request.param


@pytest.fixture
def copies():
    with override_settings(JWT_CREATE_USERS_FROM_TOKEN=True):
        yield


def row(**fields):
    uid = uuid.uuid4()
    return User.objects.create_user(pk=uid, username=f"n{uid.hex[:12]}", **fields)


def claims(user, **over):
    data = {"user_id": str(user.pk), "username": user.username, "email": user.email,
            "is_active": True, "is_staff": False, "is_superuser": False}
    return {**data, **over}


def stored(user):
    fresh = User.objects.get(pk=user.pk)
    return {"is_anonymous": fresh.is_anonymous, "auth_type": fresh.auth_type}


class saves:
    """The ``post_save`` signals of the user model, which is what announces
    ``user.updated``."""

    def __enter__(self):
        self.seen = []
        post_save.connect(self._note, sender=User, weak=False, dispatch_uid=id(self))
        return self.seen

    def _note(self, **kwargs):
        self.seen.append(kwargs.get("update_fields"))

    def __exit__(self, *exc):
        post_save.disconnect(sender=User, dispatch_uid=id(self))


@contextmanager
def serving(**over):
    """The middleware stack of a service, with its own token configuration."""
    from django.core.cache import caches

    from stapel_core.core.revocation_store import reset_revocation_cache

    with override_settings(**{**CONSUMER, **over}):
        jwt_provider.reset()
        reset_revocation_cache()
        caches["default"].clear()
        caches["revocation"].clear()
        yield
    jwt_provider.reset()
    reset_revocation_cache()


class TestWhoDecides:
    """Stored value × stated value × token or event × copy or original."""

    @pytest.mark.parametrize("was", [GUEST, REGISTERED], ids=["guest", "registered"])
    @pytest.mark.parametrize("says", [GUEST, REGISTERED], ids=["says-guest", "says-registered"])
    @pytest.mark.parametrize("source", ["token", "event"])
    def test_combinations(self, consumer, was, says, source):
        user = row(**was)
        with saves() as seen:
            got = get_or_create_user_from_jwt(claims(user, **says), source=source)
        if source == "event":
            expected = says
        elif consumer and was is GUEST:
            expected = says
        else:
            expected = was
        assert stored(user) == expected
        assert {k: getattr(got, k) for k in expected} == expected, "the request sees the row"
        assert len(seen) == (0 if expected == was else 1)

    def test_the_default_source_is_the_token(self, copies):
        user = row(**REGISTERED)
        get_or_create_user_from_jwt(claims(user, **GUEST))
        assert stored(user) == REGISTERED

    def test_an_unknown_source_is_an_error(self, copies):
        with pytest.raises(ValueError):
            get_or_create_user_from_jwt(claims(row()), source="evnt")

    @pytest.mark.parametrize("over", [
        {"auth_type": "anonymous"},
        {"is_anonymous": True},
        {"is_anonymous": False, "auth_type": "anonymous"},
        {"is_anonymous": None, "auth_type": None},
        {},
    ])
    def test_a_partial_token_does_not_make_a_guest(self, copies, over):
        user = row(**REGISTERED)
        with saves() as seen:
            get_or_create_user_from_jwt(claims(user, **over))
        assert stored(user) == REGISTERED
        assert seen == []

    def test_the_other_claims_of_such_a_token_still_apply(self, copies):
        user = row(is_staff=True, **REGISTERED)
        got = get_or_create_user_from_jwt(claims(user, is_staff=False, **GUEST))
        assert got.is_staff is False
        assert User.objects.get(pk=user.pk).is_staff is False
        assert stored(user) == REGISTERED

    @pytest.mark.parametrize("source", ["token", "event"])
    def test_an_inactive_row_is_not_written(self, consumer, source):
        user = row(is_active=False, **GUEST)
        with saves() as seen:
            assert get_or_create_user_from_jwt(
                claims(user, **REGISTERED), source=source) is None
        assert stored(user) == GUEST
        assert seen == []

    @pytest.mark.parametrize("source,expected", [("token", REGISTERED), ("event", GUEST)])
    def test_the_loser_of_a_first_contact_race_keeps_its_source(self, copies, source, expected):
        winner = row(**REGISTERED)
        real, calls = User.objects.get, []

        def missing_once(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise User.DoesNotExist
            return real(*args, **kwargs)

        with patch.object(type(User.objects), "get", side_effect=missing_once):
            got = get_or_create_user_from_jwt(claims(winner, **GUEST), source=source)
        assert got.pk == winner.pk
        assert stored(winner) == expected


class TestATokenIssuedBeforeTheSignUp:
    """A guest signs up; the access token issued before that is still valid."""

    @pytest.fixture(autouse=True)
    def service(self, consumer):
        with serving(JWT_CREATE_USERS_FROM_TOKEN=consumer):
            yield

    @pytest.fixture(params=["/plain", "/async", "/drf", "ws"])
    def present(self, request):
        if request.param == "ws":
            return handshake
        return lambda token: ask(request.param, token)

    def test_the_account_stays_registered(self, consumer, present):
        user = row(**GUEST)
        old = jwt_provider.create_tokens_from_data(serialize_user_to_jwt_data(user))[0]
        assert present(old) == str(user.pk)

        user.refresh_from_db()
        user.is_anonymous, user.auth_type, user.email = False, "email", "me@example.com"
        user.save()
        new = jwt_provider.create_tokens_from_data(serialize_user_to_jwt_data(user))[0]

        with saves() as seen:
            for token in (old, new, old):
                assert present(token) == str(user.pk)
        fresh = User.objects.get(pk=user.pk)
        assert (fresh.is_anonymous, fresh.auth_type, fresh.email) == (
            False, "email", "me@example.com")
        assert [s for s in seen if s and "is_anonymous" in s] == []
        assert guest_status(fresh) is False


GATE = "tests.guest_gate_urls.gate_middleware"
JWT_MIDDLEWARE = "stapel_core.django.jwt.middleware.JWTAuthMiddleware"


class TestAGateRunsAfterTheTokenIsApplied:
    """The first request of a registered person whose copy was created without
    the flag: no gate of that request sees "unknown"."""

    @pytest.mark.parametrize("path,jwt_middleware,gates", [
        ("/plain", True, ["middleware", "view"]),
        ("/drf", True, ["middleware", "permission", "throttle", "view"]),
        ("/drf", False, ["permission", "throttle", "view"]),
    ])
    @pytest.mark.parametrize("bearer", [False, True])
    def test_http(self, path, jwt_middleware, gates, bearer):
        from tests.guest_gate_urls import SEEN

        stack = [m for m in CONSUMER["MIDDLEWARE"] if m != JWT_MIDDLEWARE]
        if jwt_middleware:
            stack += [JWT_MIDDLEWARE, GATE]
        with serving(ROOT_URLCONF="tests.guest_gate_urls", MIDDLEWARE=stack):
            user = ensure_shadow_user(uuid.uuid4(), {})
            assert guest_status(user) is None
            SEEN.clear()
            token = jwt_provider.create_tokens_from_data(claims(user, **REGISTERED))[0]
            if path == "/drf" and not jwt_middleware:
                from tests import guest_gate_urls

                auth = "stapel_core.django.jwt.authentication.JWTCookieAuthentication"
                with patch.object(guest_gate_urls.Drf, "authentication_classes",
                                  [import_string(auth)]):
                    ask(path, token, bearer=bearer)
            else:
                ask(path, token, bearer=bearer)
        assert SEEN == [(gate, False) for gate in gates]

    def test_websocket(self):
        with serving():
            user = ensure_shadow_user(uuid.uuid4(), {})
            token = jwt_provider.create_tokens_from_data(claims(user, **REGISTERED))[0]
            # The handshake resolves the user before the consumer runs.
            assert handshake(token) == str(user.pk)
            assert guest_status(User.objects.get(pk=user.pk)) is False


class TestQueries:
    @pytest.mark.parametrize("was,says", [
        (REGISTERED, REGISTERED), (GUEST, GUEST), (REGISTERED, GUEST),
    ])
    def test_one_read_and_no_write(self, consumer, was, says):
        user = row(**was)
        with CaptureQueriesContext(connection) as ctx:
            get_or_create_user_from_jwt(claims(user, **says))
        assert len(ctx) == 1, [q["sql"] for q in ctx]


CREATE = {
    "token": lambda uid, data: get_or_create_user_from_jwt({"user_id": uid, "username": f"n{uid[:8]}", **data}),
    "event": lambda uid, data: get_or_create_user_from_jwt(
        {"user_id": uid, "username": f"n{uid[:8]}", **data}, source="event"),
    "ensure_shadow_user": lambda uid, data: ensure_shadow_user(uid, data),
}


@pytest.mark.parametrize("path", sorted(CREATE))
class TestEveryPathThatCreatesACopy:
    @pytest.mark.parametrize("data,status", [
        (GUEST, True),
        ({"is_anonymous": True}, True),
        ({"auth_type": "anonymous"}, True),
        (REGISTERED, False),
        ({"is_anonymous": False}, False),
        ({"is_anonymous": False, "auth_type": "email"}, False),
        ({"auth_type": "login"}, False),
        ({}, None),
        ({"is_anonymous": None}, None),
        ({"email": "a@example.com"}, None),
        # The columns of an unknown copy, read raw and passed on.
        ({"is_anonymous": False, "auth_type": ""}, None),
    ], ids=str)
    def test_the_flag_is_stored_or_its_absence_is(self, copies, path, data, status):
        uid = str(uuid.uuid4())
        assert guest_status(CREATE[path](uid, data)) is status
        fresh = User.objects.get(pk=uid)
        assert guest_status(fresh) is status
        assert fresh.is_anonymous is bool(status)

    @pytest.mark.parametrize("source", ["token", "event"])
    @pytest.mark.parametrize("says,status", [(GUEST, True), (REGISTERED, False),
                                             ({"is_anonymous": True}, True),
                                             ({"is_anonymous": False}, False)], ids=str)
    def test_the_first_statement_settles_an_unknown_copy(self, copies, path, source, says, status):
        uid = str(uuid.uuid4())
        user = CREATE[path](uid, {})
        with saves() as seen:
            for _ in range(2):
                got = get_or_create_user_from_jwt(claims(user, **says), source=source)
        assert guest_status(got) is status
        assert guest_status(User.objects.get(pk=uid)) is status
        assert len(seen) == 1

    def test_a_token_without_the_flag_leaves_it_unknown(self, copies, path):
        uid = str(uuid.uuid4())
        user = CREATE[path](uid, {})
        with saves() as seen:
            get_or_create_user_from_jwt(claims(user))
        assert guest_status(User.objects.get(pk=uid)) is None
        assert seen == []


def test_a_token_minted_from_an_unknown_copy_says_nothing_about_it(copies):
    user = ensure_shadow_user(uuid.uuid4(), {})
    assert not {"is_anonymous", "auth_type"} & set(serialize_user_to_jwt_data(user))
    get_or_create_user_from_jwt(claims(user, **REGISTERED))
    fresh = serialize_user_to_jwt_data(User.objects.get(pk=user.pk))
    assert {k: fresh[k] for k in REGISTERED} == REGISTERED


class TestCopiesCreatedByAnOlderVersion:
    """Before 0.107.5 ``ensure_shadow_user`` left the model defaults on a copy
    created without the flag."""

    @pytest.fixture
    def old_copy(self, copies):
        uid = uuid.uuid4()
        return User.objects.create_user(pk=uid, username=f"user_{uid.hex[:12]}")

    def test_it_reads_as_unknown(self, old_copy):
        assert (old_copy.is_anonymous, old_copy.auth_type) == (False, "email")
        assert guest_status(old_copy) is None

    def test_a_guest_token_corrects_it(self, old_copy):
        get_or_create_user_from_jwt(claims(old_copy, **GUEST))
        assert stored(old_copy) == GUEST

    def test_a_registered_token_settles_it(self, old_copy):
        get_or_create_user_from_jwt(
            claims(old_copy, email="b@example.com", is_anonymous=False, auth_type="email"))
        old_copy.refresh_from_db()
        assert guest_status(old_copy) is False
        get_or_create_user_from_jwt(claims(old_copy, **GUEST))
        assert guest_status(User.objects.get(pk=old_copy.pk)) is False

    @pytest.mark.parametrize("change", [
        {"email": "c@example.com"}, {"phone": "+12025550143"},
        {"auth_type": "login"}, {"username": "ada"},
    ], ids=str)
    def test_any_trace_of_an_identity_is_an_answer(self, old_copy, change):
        User.objects.filter(pk=old_copy.pk).update(**change)
        assert guest_status(User.objects.get(pk=old_copy.pk)) is False


class TestGuestStatus:
    def test_people_without_a_row(self):
        assert guest_status(None) is True
        assert guest_status(AnonymousUser()) is True

    def test_a_user_model_without_auth_type_answers_with_the_flag(self):
        class Plain:
            pk = 1
            is_anonymous = False

        assert guest_status(Plain()) is False

    def test_it_reads_nothing(self, django_assert_num_queries):
        user = row(**REGISTERED)
        with django_assert_num_queries(0):
            guest_status(user)
