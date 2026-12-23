"""An account that is not active is nobody in a consumer service.

Every scenario runs through a real request: the test client with the session,
authentication and JWT middleware installed, or an ASGI websocket handshake.
The revocation store has its own cache, so it can be flushed or made
unreachable while the Django sessions stay.
"""
import uuid
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, SESSION_KEY, get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import connection, models
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext, isolate_apps

from stapel_core.django.jwt.authentication import blacklist_user
from stapel_core.django.jwt.deactivation import deactivate_user
from stapel_core.django.jwt.provider import jwt_provider
from stapel_core.django.jwt.tombstone import shadow_rekey, tombstone_user

pytestmark = pytest.mark.django_db

LOCMEM = "django.core.cache.backends.locmem.LocMemCache"
JWT_BACKEND = "stapel_core.django.jwt.session.EmailAuthBackend"

CONSUMER = {
    "ROOT_URLCONF": "tests.inactive_identity_urls",
    "JWT_CREATE_USERS_FROM_TOKEN": True,
    "SESSION_ENGINE": "django.contrib.sessions.backends.cache",
    "STAPEL_JWT_REVOCATION_CACHE": "revocation",
    "CACHES": {
        "default": {"BACKEND": LOCMEM, "LOCATION": "inactive-sessions"},
        "revocation": {"BACKEND": LOCMEM, "LOCATION": "inactive-revocation"},
    },
    "AUTHENTICATION_BACKENDS": [
        "django.contrib.auth.backends.ModelBackend", JWT_BACKEND,
        "stapel_core.django.jwt.backends.JWTAuthBackend",
    ],
    "MIDDLEWARE": [
        "django.contrib.sessions.middleware.SessionMiddleware",
        "django.contrib.auth.middleware.AuthenticationMiddleware",
        "stapel_core.django.jwt.middleware.JWTAuthMiddleware",
    ],
}


@pytest.fixture(autouse=True)
def consumer():
    from django.core.cache import caches

    from stapel_core.core.revocation_store import reset_revocation_cache

    with override_settings(**CONSUMER):
        jwt_provider.reset()
        reset_revocation_cache()
        caches["default"].clear()
        caches["revocation"].clear()
        yield
        caches["default"].clear()
        caches["revocation"].clear()
    jwt_provider.reset()
    reset_revocation_cache()


def flush_store():
    from stapel_core.core.revocation_store import revocation_cache

    revocation_cache().clear()


@contextmanager
def store_down():
    down = {"side_effect": RuntimeError("store down")}
    with (
        patch("stapel_core.core.revocation_store.revocation_cache", **down),
        patch("stapel_core.django.jwt.authentication.revocation_cache", **down),
    ):
        yield


@contextmanager
def store(state, uid, publish=deactivate_user):
    """The revocation store holding the fact, without it, or unreachable."""
    if state == "present":
        assert publish(uid)
    if state == "down":
        with store_down():
            yield
    else:
        if state == "flushed":
            publish(uid)
            flush_store()
        yield


every_store = pytest.mark.parametrize("state", ["present", "flushed", "down"])


def person(**extra):
    name = uuid.uuid4().hex[:12]
    return get_user_model().objects.create_user(
        username=f"p{name}", email=f"{name}@example.com", phone="+12025550143", **extra
    )


def claims_of(user, **over):
    data = {
        "user_id": str(user.pk), "email": user.email, "username": user.username,
        "phone": "+12025550143", "is_staff": False, "is_superuser": False,
        "is_active": True, "is_anonymous": False, "auth_type": user.auth_type,
    }
    data.update(over)
    return {k: v for k, v in data.items() if v is not ...}


def access(user, **over):
    return jwt_provider.create_tokens_from_data(claims_of(user, **over))[0]


def refresh(user, **over):
    return jwt_provider.create_tokens_from_data(claims_of(user, **over))[1]


def ask(path, token=None, client=None, bearer=False):
    client = client or Client()
    extra = {}
    if token and bearer:
        extra["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    elif token:
        client.cookies["stapel_jwt"] = token
    return client.get(path, **extra).json()["user"]


def signed_in(user):
    """A browser holding the Django session the JWT middleware established,
    and no token any more."""
    client = Client()
    assert ask("/plain", access(user), client) == str(user.pk)
    del client.cookies["stapel_jwt"]
    assert client.session[SESSION_KEY] == str(user.pk)
    assert client.session[BACKEND_SESSION_KEY] == JWT_BACKEND
    return client


def stored_session(key):
    from django.contrib.sessions.backends.cache import SessionStore

    return dict(SessionStore(key).items())


def handshake(token, refresh_token=None):
    """``scope["user"]`` of a websocket handshake, or the close code."""
    from asgiref.testing import ApplicationCommunicator

    from stapel_core.django.jwt.channels import JWTAuthMiddleware

    seen = {}

    async def consumer(scope, receive, send):
        seen["user"] = str(scope["user"].pk)
        await receive()
        await send({"type": "websocket.accept"})

    headers = [(b"authorization", f"Bearer {token}".encode())]
    if refresh_token:
        cookie = f"stapel_jwt={token}; stapel_refresh_jwt={refresh_token}"
        headers = [(b"cookie", cookie.encode()), (b"origin", b"https://app.example.com")]

    async def run():
        app = JWTAuthMiddleware(consumer, allowed_origins=["https://app.example.com"])
        ws = ApplicationCommunicator(app, {
            "type": "websocket", "path": "/ws/", "query_string": b"",
            "headers": headers, "subprotocols": [],
        })
        await ws.send_input({"type": "websocket.connect"})
        return await ws.receive_output(timeout=10)

    answer = async_to_sync(run)()
    return seen["user"] if answer["type"] == "websocket.accept" else answer["code"]


# ---------------------------------------------------------------------------
# The token's own claim
# ---------------------------------------------------------------------------


@every_store
class TestATokenThatStatesTheAccountIsInactive:
    @pytest.mark.parametrize("path", ["/plain", "/async", "/drf"])
    @pytest.mark.parametrize("bearer", [False, True])
    def test_http(self, state, path, bearer):
        user = person()
        token = access(user, is_active=False)
        with store(state, user.pk):
            assert ask(path, token, bearer=bearer) is None
        user.refresh_from_db()
        assert user.is_active is True, "the claim is not written onto the row"

    def test_websocket(self, state):
        user = person()
        token = access(user, is_active=False)
        with store(state, user.pk):
            assert handshake(token) == 4401

    def test_django_backend(self, state):
        from django.contrib.auth import authenticate

        user = person()
        token = access(user, is_active=False)
        with store(state, user.pk):
            assert authenticate(None, jwt_token=token) is None

    def test_no_copy_is_created(self, state):
        User = get_user_model()
        user = person()
        token = access(user, is_active=False)
        with shadow_rekey(user.pk):
            User.objects.filter(pk=user.pk).delete()
        with store(state, user.pk):
            assert ask("/plain", token) is None
            assert ask("/drf", token) is None
        assert not User.objects.filter(pk=user.pk).exists()

    def test_no_row_is_read(self, state):
        user = person()
        token = access(user, is_active=False)
        with store(state, user.pk), CaptureQueriesContext(connection) as queries:
            assert ask("/drf", token, bearer=True) is None
        assert len(queries) == 0


class TestTheClaimsShape:
    def test_an_absent_claim_is_not_a_statement(self):
        """Older issuers do not send it: the row and the store decide."""
        user = person()
        token = access(user, is_active=...)
        assert ask("/plain", token) == str(user.pk)
        assert handshake(token) == str(user.pk)
        deactivate_user(user.pk)
        assert ask("/plain", token) is None

    @pytest.mark.parametrize("value", [None, 0, "", "false", "no"])
    def test_anything_but_true_is_inactive(self, value):
        user = person()
        assert ask("/plain", access(user, is_active=value)) is None

    def test_authoritative_mode_refuses_it_too(self):
        user = person()
        with override_settings(JWT_CREATE_USERS_FROM_TOKEN=False):
            assert ask("/plain", access(user, is_active=False)) is None
            assert ask("/plain", access(user)) == str(user.pk)


# ---------------------------------------------------------------------------
# The local copy: row before identity
# ---------------------------------------------------------------------------


class TestAnInactiveOrErasedCopyIsNotWritten:
    def _unchanged(self, user, token):
        User = get_user_model()
        before = User.objects.filter(pk=user.pk).values().get()
        assert ask("/plain", token) is None
        assert ask("/drf", token, bearer=True) is None
        assert handshake(token) == 4401
        assert User.objects.filter(pk=user.pk).values().get() == before

    def test_inactive(self):
        user = person()
        token = access(user, email="new@example.com", phone="+12025550199", is_staff=True)
        get_user_model().objects.filter(pk=user.pk).update(is_active=False)
        self._unchanged(user, token)

    @pytest.mark.parametrize("reactivated", [False, True])
    def test_erased(self, reactivated):
        from stapel_core.gdpr.identity import erase_subject

        user = person()
        token = access(user)
        erase_subject("account", str(user.pk))
        if reactivated:
            get_user_model().objects.filter(pk=user.pk).update(is_active=True)
        self._unchanged(user, token)

    def test_erased_and_its_email_filled_in_again(self):
        """The username is the marker: a later e-mail does not remove it."""
        from stapel_core.gdpr.identity import erase_subject

        user = person()
        token = access(user)
        erase_subject("account", str(user.pk))
        get_user_model().objects.filter(pk=user.pk).update(
            email=user.email, is_active=True
        )
        self._unchanged(user, token)

    def test_without_a_username_the_email_is_the_marker(self):
        user = person()
        token = access(user)
        get_user_model().objects.filter(pk=user.pk).update(
            username="", email="deleted-1@deleted.invalid"
        )
        self._unchanged(user, token)

    @isolate_apps("stapel_core.django.users")
    def test_on_a_model_whose_username_is_the_email_the_email_is_the_marker(self):
        from stapel_core.django.jwt.guard import row_refusal
        from stapel_core.gdpr.identity import anonymize_identity

        class ByEmail(AbstractBaseUser):
            email = models.EmailField(unique=True)
            is_active = models.BooleanField(default=True)
            USERNAME_FIELD = "email"
            username = property(lambda self: self.email)

            class Meta:
                app_label = "users"

        row = ByEmail(pk=1, email="a@example.com")
        assert row_refusal(row) is None
        with patch.object(ByEmail, "save"):
            anonymize_identity(row)
        row.is_active = True
        assert row_refusal(row)

    @pytest.mark.parametrize("name", [
        "deleted-scenes-fan", "deleted-" + "a" * 31, "deleted-" + "a" * 33,
        "deleted-" + "g" * 32, "Deleted-" + "a" * 32, "deleted-" + "A" * 32,
    ])
    def test_a_person_whose_name_starts_like_an_erased_one(self, name):
        user = person()
        get_user_model().objects.filter(pk=user.pk).update(username=name)
        user.refresh_from_db()
        assert ask("/plain", access(user)) == str(user.pk)
        assert ask("/drf", access(user), bearer=True) == str(user.pk)

    @pytest.mark.parametrize("path", ["/plain", "/drf"])
    def test_an_email_a_token_wrote_does_not_make_the_copy_an_erased_one(self, path):
        user = person()
        token = access(user, email="x@deleted.invalid")
        assert ask(path, token) == str(user.pk)
        user.refresh_from_db()
        assert user.email == "x@deleted.invalid"
        assert ask(path, access(user, email="right@example.com")) == str(user.pk)
        user.refresh_from_db()
        assert user.email == "right@example.com"

    def test_a_deleted_copy_stays_deleted_while_the_record_is_kept(self):
        """A deleted row leaves only the deletion record (see the CHANGELOG)."""
        User = get_user_model()
        user = person()
        token = access(user)
        User.objects.filter(pk=user.pk).delete()
        tombstone_user(user.pk)
        assert ask("/plain", token) is None
        assert not User.objects.filter(pk=user.pk).exists()


# ---------------------------------------------------------------------------
# The Django session
# ---------------------------------------------------------------------------


FACTS = [deactivate_user, tombstone_user, blacklist_user]


class TestTheSessionEndsWithTheAccount:
    @pytest.mark.parametrize("publish", FACTS)
    @pytest.mark.parametrize("path", ["/plain", "/async", "/docs/plain", "/drf"])
    @pytest.mark.parametrize("with_token", [False, True])
    def test_a_published_fact(self, publish, path, with_token):
        user = person()
        client = signed_in(user)
        key = client.cookies[settings.SESSION_COOKIE_NAME].value
        publish(user.pk)
        assert ask(path, access(user) if with_token else None, client) is None
        if path == "/drf":
            # DRF asks the token, not the session: the session ends when
            # something reads its user.
            assert ask("/plain", None, client) is None
        assert stored_session(key) == {}

        # Flushed, not merely refused: the fact ageing out restores nothing.
        flush_store()
        client = Client()
        client.cookies[settings.SESSION_COOKIE_NAME] = key
        assert ask("/plain", None, client) is None

    @every_store
    def test_a_refused_token_of_the_same_user(self, state):
        user = person()
        client = signed_in(user)
        key = client.cookies[settings.SESSION_COOKIE_NAME].value
        with store(state, user.pk):
            assert ask("/plain", access(user, is_active=False), client) is None
            if state == "down":
                # No token can be read at all, so nothing is known yet.
                assert stored_session(key)[SESSION_KEY] == str(user.pk)
        assert ask("/plain", access(user, is_active=False), client) is None
        assert stored_session(key) == {}

    def test_a_refused_token_of_somebody_else(self):
        user = person()
        client = signed_in(user)
        other = person()
        assert ask("/plain", access(other, is_active=False), client) == str(user.pk)

    @pytest.mark.parametrize("path", ["/plain", "/async", "/async-login-required", "/drf"])
    @pytest.mark.parametrize("publish", FACTS)
    def test_the_next_person_in_the_same_browser(self, publish, path):
        """The ended session is replaced within the request, not on the next
        one. Before Django 6.1 login() leaves the async user cache alone."""
        former, user = person(), person()
        client = signed_in(former)
        publish(former.pk)
        token = access(user)
        assert ask(path, token, client) == str(user.pk)
        assert client.session[SESSION_KEY] == str(user.pk)
        assert ask(path, token, client) == str(user.pk)

    def test_a_middleware_that_read_the_former_person_first(self):
        early = [*CONSUMER["MIDDLEWARE"]]
        early.insert(2, "tests.inactive_identity_urls.early_reader")
        former, user = person(), person()
        client = Client()
        client.force_login(former, backend="django.contrib.auth.backends.ModelBackend")
        deactivate_user(former.pk)
        with override_settings(MIDDLEWARE=early):
            assert ask("/async", access(user), client) == str(user.pk)
        assert client.session[SESSION_KEY] == str(user.pk)

    def test_a_ban_between_two_reads_of_one_request(self):
        user = person()
        assert ask("/banned-meanwhile", None, signed_in(user)) == [str(user.pk), None, None]

    def test_the_users_django_cached_on_the_request_go_too(self):
        user = person()
        client = Client()
        client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        assert ask("/cached", None, client) == [str(user.pk)] * 2
        deactivate_user(user.pk)
        assert ask("/cached", None, client) == [None, None]

    @pytest.mark.parametrize("backend", CONSUMER["AUTHENTICATION_BACKENDS"])
    @pytest.mark.parametrize("path", ["/plain", "/async"])
    def test_a_locally_inactive_user(self, backend, path):
        user = person()
        client = Client()
        client.force_login(user, backend=backend)
        key = client.cookies[settings.SESSION_COOKIE_NAME].value
        assert ask(path, None, client) == str(user.pk)
        get_user_model().objects.filter(pk=user.pk).update(is_active=False)
        assert ask(path, None, client) is None
        assert stored_session(key) == {}

    @pytest.mark.parametrize("backend", CONSUMER["AUTHENTICATION_BACKENDS"])
    @pytest.mark.parametrize("publish", FACTS)
    def test_whatever_backend_established_it(self, backend, publish):
        user = person()
        client = Client()
        client.force_login(user, backend=backend)
        key = client.cookies[settings.SESSION_COOKIE_NAME].value
        publish(user.pk)
        assert ask("/plain", None, client) is None
        assert stored_session(key) == {}

    def test_authoritative_mode_leaves_the_row_to_the_hosts_backend(self):
        allow_all = "django.contrib.auth.backends.AllowAllUsersModelBackend"
        backends = {"AUTHENTICATION_BACKENDS": [allow_all]}
        with override_settings(JWT_CREATE_USERS_FROM_TOKEN=False, **backends):
            user = person()
            client = Client()
            client.force_login(user, backend=allow_all)
            get_user_model().objects.filter(pk=user.pk).update(is_active=False)
            assert ask("/plain", None, client) == str(user.pk)
            blacklist_user(user.pk)
            assert ask("/plain", None, client) is None
        client = Client()
        with override_settings(**backends):
            client.force_login(user, backend=allow_all)
            flush_store()
            assert ask("/plain", None, client) is None, "a consumer's row counts"

    def test_an_unreachable_store_refuses_and_keeps_the_session(self):
        user = person()
        client = signed_in(user)
        with store_down():
            assert ask("/plain", None, client) is None
        assert ask("/plain", None, client) == str(user.pk)

    def test_reactivation_lets_the_person_back_in(self):
        from stapel_core.django.jwt.deactivation import lift_deactivation

        user = person()
        client = signed_in(user)
        deactivate_user(user.pk)
        assert ask("/plain", None, client) is None
        lift_deactivation(user.pk)
        assert ask("/plain", access(user), client) == str(user.pk)


# ---------------------------------------------------------------------------
# Refresh in a consumer
# ---------------------------------------------------------------------------


@pytest.fixture
def refreshing():
    with override_settings(JWT_REFRESH_ALLOWED=True):
        yield


@pytest.mark.usefixtures("refreshing")
class TestRefreshAppliesTheGuard:
    def _refresh_only(self, token):
        client = Client()
        client.cookies["stapel_refresh_jwt"] = token
        response = client.get("/plain")
        minted = response.cookies.get("stapel_jwt")
        return response.json()["user"], bool(minted and minted.value)

    def test_healthy(self):
        user = person()
        assert self._refresh_only(refresh(user)) == (str(user.pk), True)

    @pytest.mark.parametrize("publish", FACTS)
    def test_a_published_fact(self, publish):
        from stapel_core.django.jwt.utils import load_user_by_uid

        user = person()
        token = refresh(user)
        publish(user.pk)
        assert load_user_by_uid(str(user.pk)) is None
        assert jwt_provider.refresh_access_token(token) is None
        assert self._refresh_only(token) == (None, False)

    @every_store
    def test_a_refresh_token_that_states_the_account_is_inactive(self, state):
        user = person()
        token = refresh(user, is_active=False)
        with store(state, user.pk):
            assert jwt_provider.refresh_access_token(token) is None
            assert self._refresh_only(token) == (None, False)

    def test_websocket_does_not_fall_through_to_the_refresh_cookie(self):
        user = person()
        assert handshake("expired", refresh(user)) == str(user.pk)
        assert handshake(access(user, is_active=False), refresh(user)) == 4401

    def test_authoritative_mode_is_decided_by_the_row(self):
        user = person()
        token = refresh(user)
        with override_settings(JWT_CREATE_USERS_FROM_TOKEN=False):
            deactivate_user(user.pk)
            assert jwt_provider.refresh_access_token(token)


# ---------------------------------------------------------------------------
# An active user pays nothing in the database
# ---------------------------------------------------------------------------


class TestAnActiveUserPaysNoQuery:
    """The numbers are those of 0.107.3; the test passes there too."""

    def _count(self, *args, **kwargs):
        with CaptureQueriesContext(connection) as queries:
            answer = ask(*args, **kwargs)
        return answer, len(queries)

    def test_counts(self):
        user = person()
        uid, token = str(user.pk), access(user)
        measured = {}
        client = Client()
        # The middleware resolves the row, then login() stamps last_login.
        answer, measured["token, first request"] = self._count("/plain", token, client)
        assert answer == uid
        answer, measured["token and session"] = self._count("/plain", token, client)
        assert answer == uid
        answer, measured["token and session, async"] = self._count("/async", token, client)
        assert answer == uid
        answer, measured["token, DRF"] = self._count("/drf", token, client)
        assert answer == uid
        client = signed_in(user)
        answer, measured["session"] = self._count("/plain", None, client)
        assert answer == uid
        answer, measured["session, async"] = self._count("/async", None, client)
        assert answer == uid
        _, measured["session, user not read"] = self._count("/untouched", None, client)
        _, measured["nothing"] = self._count("/plain")
        assert measured == EXPECTED_QUERIES

    def test_a_request_that_does_not_read_its_user_does_not_open_the_session(self):
        response = signed_in(person()).get("/untouched")
        assert "Cookie" not in response.headers.get("Vary", "")


EXPECTED_QUERIES = {
    "token, first request": 2,
    "token and session": 2,
    "token and session, async": 3,
    "token, DRF": 3,
    "session": 1,
    "session, async": 1,
    "session, user not read": 0,
    "nothing": 0,
}
