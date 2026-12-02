"""A token's username, email or phone held by another local id.

The token seam mirrors an account on its first request here. When that
INSERT collides on something other than the primary key, another local row
holds the username (or the email or phone under a host's unique index).
The ``rekey`` behaviour treats that row as "the same person under an old id",
deletes it and re-creates it under the token's id. A username is not an
identity: issuers rename (``anon_`` to ``user_`` on signup) and the consumer
never syncs usernames, so the row it deletes can belong to somebody else,
together with everything that cascades from it.

``STAPEL_JWT_SHADOW_IDENTITY_CONFLICT`` picks the behaviour:

* ``"keep_both"`` (default): nothing is ever deleted or modified. A username
  collision creates the new row under the deterministic fallback
  ``user_<uid hex12>`` / ``anon_<uid hex12>``; anything else is
  ``ShadowUserConflict`` and the request authenticates nobody.
* ``"rekey"``: the legacy delete-and-recreate, kept for a deployment that
  asks for it (see ``tests/test_jwt_shadow_rekey.py``).
"""
import logging
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext

from stapel_core.django.management.commands.rekey_shadow_user import (
    Command as RekeyShadowUser,
)
from stapel_core.django.users import ensure_shadow_user, shadow
from stapel_core.django.jwt.utils import (
    get_or_create_user_from_jwt,
    resolve_jwt_user,
    serialize_user_to_jwt_data,
)

User = get_user_model()


def shadow_identity_conflict_mode():
    from stapel_core.django.jwt.utils import shadow_identity_conflict_mode as mode

    return mode()


CONSUMER = dict(JWT_CREATE_USERS_FROM_TOKEN=True)


def _snapshot(pk):
    row = User.objects.filter(pk=pk).values().get()
    user = User.objects.get(pk=pk)
    row["groups"] = sorted(user.groups.values_list("name", flat=True))
    return row


def _claims(uid, username, email=None, **extra):
    claims = {
        "user_id": str(uid),
        "username": username,
        "email": email or f"{username}@example.com",
        "is_active": True,
        "is_staff": False,
        "is_superuser": False,
    }
    claims.update(extra)
    return claims


def _fallback(uid, prefix="user"):
    return f"{prefix}_{uuid.UUID(str(uid)).hex[:12]}"


def _holder(username="taken", email="holder@example.com", **extra):
    user = User.objects.create_user(
        pk=uuid.uuid4(), username=username, email=email, **extra
    )
    user.groups.add(Group.objects.get_or_create(name="Staff")[0])
    return str(user.pk)


def _writes(ctx, verbs=("INSERT", "UPDATE", "DELETE")):
    return [
        q["sql"] for q in ctx.captured_queries
        if q["sql"].lstrip().upper().startswith(verbs)
    ]


@pytest.fixture
def consumer():
    with override_settings(**CONSUMER):
        yield


@pytest.fixture
def provider():
    from stapel_core.django.jwt.provider import jwt_provider

    jwt_provider.reset()
    yield jwt_provider
    jwt_provider.reset()


def test_the_default_mode_is_keep_both():
    assert shadow_identity_conflict_mode() == "keep_both"


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestUsernameHeldByAnotherAccount:
    def test_both_rows_live_and_the_token_is_its_own_account(self):
        other = _holder(is_staff=True)
        before = _snapshot(other)
        uid = uuid.uuid4()

        with CaptureQueriesContext(connection) as ctx:
            user = get_or_create_user_from_jwt(_claims(uid, "taken"))

        assert not _writes(ctx, ("DELETE",))
        assert _snapshot(other) == before
        assert user is not None
        assert str(user.pk) == str(uid)
        stored = User.objects.get(pk=uid)
        assert stored.username == _fallback(uid)
        assert stored.email == "taken@example.com"
        assert User.objects.count() == 2

    def test_the_drf_class_authenticates_the_tokens_own_id(self, provider):
        from stapel_core.django.jwt.authentication import JWTCookieAuthentication

        other = _holder()
        before = _snapshot(other)
        uid = uuid.uuid4()
        access, _ = provider.create_tokens_from_data(_claims(uid, "taken"))
        request = RequestFactory().get(
            "/api/thing/", HTTP_AUTHORIZATION=f"Bearer {access}"
        )

        user, _ = JWTCookieAuthentication().authenticate(request)

        assert str(user.pk) == str(uid)
        assert str(user.pk) != other
        assert _snapshot(other) == before

    def test_a_projection_payload_through_the_token_seam(self):
        """``user.created`` handlers apply the issuer's serialised claims with
        the same function; the issuer's username collides here too."""
        other = _holder()
        before = _snapshot(other)
        issuer_side = User(pk=uuid.uuid4(), username="taken",
                           email="projected@example.com")
        payload = serialize_user_to_jwt_data(issuer_side)

        user = get_or_create_user_from_jwt(payload)

        assert _snapshot(other) == before
        assert str(user.pk) == payload["user_id"]
        assert user.username == _fallback(payload["user_id"])

    def test_a_guest_falls_back_to_the_anon_name(self):
        _holder(username="anon_shared")
        uid = uuid.uuid4()
        user = get_or_create_user_from_jwt(
            _claims(uid, "anon_shared", email="", is_anonymous=True)
        )
        assert user.username == _fallback(uid, "anon")

    def test_a_taken_fallback_is_a_conflict_and_deletes_nothing(self):
        uid = uuid.uuid4()
        first = _holder()
        second = _holder(username=_fallback(uid), email="second@example.com")
        snapshots = {pk: _snapshot(pk) for pk in (first, second)}

        user, reason = resolve_jwt_user(_claims(uid, "taken"))

        assert user is None
        assert "ShadowUserConflict" in reason
        assert {pk: _snapshot(pk) for pk in (first, second)} == snapshots
        assert not User.objects.filter(pk=uid).exists()

    def test_the_second_request_is_a_plain_hit(self, caplog):
        _holder()
        uid = uuid.uuid4()
        claims = _claims(uid, "taken")
        assert get_or_create_user_from_jwt(dict(claims)) is not None

        with caplog.at_level(logging.WARNING), \
                CaptureQueriesContext(connection) as ctx:
            again = get_or_create_user_from_jwt(dict(claims))

        assert str(again.pk) == str(uid)
        assert _writes(ctx) == []
        assert ctx.captured_queries, "no query captured: the gate saw nothing"
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]

    def test_ping_pong_deletes_nobody(self):
        """A was renamed at the issuer and B took the name; A still holds a
        token minted before the rename. Both keep presenting tokens."""
        a = _holder(username="pp", email="a@example.com")
        b = uuid.uuid4()
        claims_a = _claims(a, "pp", email="a@example.com")
        claims_b = _claims(b, "pp", email="b@example.com")

        with CaptureQueriesContext(connection) as ctx:
            for _ in range(3):
                assert str(get_or_create_user_from_jwt(dict(claims_b)).pk) == str(b)
                assert str(get_or_create_user_from_jwt(dict(claims_a)).pk) == a

        assert not _writes(ctx, ("DELETE",))
        assert User.objects.count() == 2
        assert User.objects.get(pk=a).username == "pp"
        assert User.objects.get(pk=b).username == _fallback(b)


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestEmailHeldByAnotherAccount:
    """Core's model leaves email non-unique; a host model may not. The index
    is created inside the test transaction."""

    @pytest.fixture(autouse=True)
    def unique_email(self):
        with connection.cursor() as cur:
            cur.execute('CREATE UNIQUE INDEX users_email_uniq_t ON "users" (email)')

    def test_refused_and_nothing_deleted(self):
        other = _holder(email="shared@example.com")
        before = _snapshot(other)
        uid = uuid.uuid4()

        user, reason = resolve_jwt_user(_claims(uid, "fresh", email="shared@example.com"))

        assert _snapshot(other) == before
        assert user is None
        assert "ShadowUserConflict" in reason
        assert not User.objects.filter(pk=uid).exists()

    def test_the_drf_class_authenticates_nobody(self, provider):
        from stapel_core.django.jwt.authentication import JWTCookieAuthentication

        other = _holder(email="shared@example.com")
        before = _snapshot(other)
        access, _ = provider.create_tokens_from_data(
            _claims(uuid.uuid4(), "fresh", email="shared@example.com")
        )
        request = RequestFactory().get(
            "/api/thing/", HTTP_AUTHORIZATION=f"Bearer {access}"
        )

        assert JWTCookieAuthentication().authenticate(request) is None
        assert _snapshot(other) == before

    @override_settings(SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies")
    def test_the_middleware_authenticates_nobody(self, provider):
        from stapel_core.django.jwt.middleware import JWTAuthMiddleware

        other = _holder(email="shared@example.com")
        before = _snapshot(other)
        access, _ = provider.create_tokens_from_data(
            _claims(uuid.uuid4(), "fresh", email="shared@example.com")
        )
        request = RequestFactory().get(
            "/api/thing/", HTTP_AUTHORIZATION=f"Bearer {access}"
        )
        SessionMiddleware(lambda r: None).process_request(request)
        request.user = AnonymousUser()

        assert JWTAuthMiddleware(lambda r: None).process_request(request) is None
        assert not request.user.is_authenticated
        assert _snapshot(other) == before


@pytest.mark.django_db
class TestAnUnknownModeIsTheSafeOne:
    def test_runtime_falls_back_to_keep_both(self):
        with override_settings(STAPEL_JWT_SHADOW_IDENTITY_CONFLICT="delete_them"):
            assert shadow_identity_conflict_mode() == "keep_both"

    def test_the_boot_check_names_it(self):
        from stapel_core.django.blacklist_checks import check_shadow_identity_conflict

        with override_settings(STAPEL_JWT_SHADOW_IDENTITY_CONFLICT="delete_them"):
            errors = check_shadow_identity_conflict()
        assert [e.id for e in errors] == ["stapel_core.jwt.E003"]

    def test_rekey_mode_is_announced(self):
        from stapel_core.django.blacklist_checks import check_shadow_identity_conflict

        with override_settings(STAPEL_JWT_SHADOW_IDENTITY_CONFLICT="rekey"):
            found = check_shadow_identity_conflict()
        assert [e.id for e in found] == ["stapel_core.jwt.W003"]
        assert check_shadow_identity_conflict() == []


@pytest.mark.django_db
class TestRekeyShadowUserCommand:
    def _old(self):
        old = User.objects.create_user(
            pk=uuid.uuid4(), username="restored", email="restored@example.com",
            is_staff=True, staff_roles=["support"],
        )
        old.groups.add(Group.objects.get_or_create(name="Staff")[0])
        return str(old.pk)

    def test_dry_run_is_the_default_and_writes_nothing(self, capsys):
        old, new = self._old(), str(uuid.uuid4())
        before = _snapshot(old)
        with override_settings(**CONSUMER), \
                CaptureQueriesContext(connection) as ctx:
            call_command(RekeyShadowUser(), old, new)
        out = capsys.readouterr().out
        assert "DRY RUN" in out
        assert "users.User: 1" in out
        assert "User_groups: 1" in out
        assert _writes(ctx) == []
        assert _snapshot(old) == before
        assert not User.objects.filter(pk=new).exists()

    def test_apply_moves_the_row_and_tombstones_nobody(self):
        from stapel_core.django.jwt.tombstone import (
            connect_deletion_tombstone,
            is_user_tombstoned,
        )

        connect_deletion_tombstone()
        old, new = self._old(), str(uuid.uuid4())
        with override_settings(**CONSUMER):
            call_command(RekeyShadowUser(), old, new, "--apply")
            assert is_user_tombstoned(old) is False
            assert is_user_tombstoned(new) is False

        assert not User.objects.filter(pk=old).exists()
        moved = User.objects.get(pk=new)
        assert (moved.username, moved.email, moved.is_staff) == (
            "restored", "restored@example.com", True)
        assert list(moved.staff_roles) == ["support"]
        assert sorted(moved.groups.values_list("name", flat=True)) == ["Staff"]

    def test_refuses_an_existing_target(self):
        old = self._old()
        other = _holder()
        with override_settings(**CONSUMER), pytest.raises(CommandError, match="exists"):
            call_command(RekeyShadowUser(), old, other, "--apply")
        assert User.objects.filter(pk=old).exists()

    def test_refuses_at_the_issuer(self):
        old = self._old()
        with override_settings(JWT_CREATE_USERS_FROM_TOKEN=False), \
                pytest.raises(CommandError, match="consumer"):
            call_command(RekeyShadowUser(), old, str(uuid.uuid4()), "--apply")
        assert User.objects.filter(pk=old).exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestTheEventPathKeepsBoth:
    """``ensure_shadow_user`` with a ``user.registered``-style payload."""

    def _payload(self, uid, username="taken", email="new@example.com"):
        return {"user_id": str(uid), "username": username, "email": email,
                "auth_type": "email", "is_anonymous": False}

    def test_a_held_username_falls_back_and_the_other_row_is_untouched(self, caplog):
        other = _holder(is_staff=True)
        before = _snapshot(other)
        uid = uuid.uuid4()

        with caplog.at_level(logging.WARNING), \
                CaptureQueriesContext(connection) as ctx:
            user = ensure_shadow_user(uid, self._payload(uid))

        assert not _writes(ctx, ("DELETE", "UPDATE"))
        assert _snapshot(other) == before
        assert user is not None and str(user.pk) == str(uid)
        stored = User.objects.get(pk=uid)
        assert stored.username == _fallback(uid)
        assert (stored.is_staff, stored.is_superuser) == (False, False)
        assert any(
            "shadow_identity_conflict" in r.getMessage()
            and "outcome=fallback_username" in r.getMessage()
            for r in caplog.records
        )

    def test_the_second_call_writes_nothing(self):
        _holder()
        uid = uuid.uuid4()
        assert ensure_shadow_user(uid, self._payload(uid)) is not None

        with CaptureQueriesContext(connection) as ctx:
            again = ensure_shadow_user(uid, self._payload(uid))

        assert str(again.pk) == str(uid)
        assert _writes(ctx) == []
        assert ctx.captured_queries

    def test_a_taken_fallback_is_a_conflict(self):
        uid = uuid.uuid4()
        first = _holder()
        second = _holder(username=_fallback(uid), email="second@example.com")
        snapshots = {pk: _snapshot(pk) for pk in (first, second)}

        assert ensure_shadow_user(uid, self._payload(uid)) is None
        assert {pk: _snapshot(pk) for pk in (first, second)} == snapshots
        assert not User.objects.filter(pk=uid).exists()

    def test_an_email_collision_is_a_conflict(self):
        with connection.cursor() as cur:
            cur.execute('CREATE UNIQUE INDEX users_email_uniq_t ON "users" (email)')
        other = _holder(username="someone", email="shared@example.com")
        before = _snapshot(other)
        uid = uuid.uuid4()

        assert ensure_shadow_user(
            uid, self._payload(uid, username="fresh", email="shared@example.com")
        ) is None
        assert _snapshot(other) == before
        with pytest.raises(Exception) as info:
            shadow.create_shadow_row(
                str(uid), {"username": "fresh", "email": "shared@example.com"}
            )
        assert type(info.value).__name__ == "ShadowUserConflict"

    def test_rekey_mode_refuses_and_still_deletes_nothing(self):
        other = _holder()
        before = _snapshot(other)
        uid = uuid.uuid4()
        with override_settings(STAPEL_JWT_SHADOW_IDENTITY_CONFLICT="rekey"):
            assert ensure_shadow_user(uid, self._payload(uid)) is None
        assert _snapshot(other) == before
        assert not User.objects.filter(pk=uid).exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestTheOtherAuthenticationPathsUnderAConflict:
    @pytest.fixture(autouse=True)
    def unique_email(self):
        with connection.cursor() as cur:
            cur.execute('CREATE UNIQUE INDEX users_email_uniq_t ON "users" (email)')

    def test_the_auth_backend_authenticates_nobody(self, provider):
        from stapel_core.django.jwt.backends import JWTAuthBackend

        other = _holder(email="shared@example.com")
        before = _snapshot(other)
        access, _ = provider.create_tokens_from_data(
            _claims(uuid.uuid4(), "fresh", email="shared@example.com")
        )

        assert JWTAuthBackend().authenticate(None, jwt_token=access) is None
        assert _snapshot(other) == before

    def test_the_socket_handshake_is_denied_4401(self, provider):
        """The real ASGI middleware; the resolver runs in this thread so the
        test transaction (and its unique index) is the one it sees."""
        import asyncio
        from unittest.mock import patch

        from stapel_core.django.jwt import channels as ch

        other = _holder(email="shared@example.com")
        before = _snapshot(other)
        access, _ = provider.create_tokens_from_data(
            _claims(uuid.uuid4(), "fresh", email="shared@example.com")
        )
        sent, inner_called = [], []

        async def inner(scope, receive, send):
            inner_called.append(scope)

        async def receive():
            return {"type": "websocket.connect"}

        async def send(message):
            sent.append(message)

        def in_thread(fn):
            async def run(*args):
                return fn(*args)
            return run

        scope = {"type": "websocket", "query_string": b"",
                 "headers": [(b"authorization", f"Bearer {access}".encode())]}
        with patch.object(ch, "database_sync_to_async", in_thread):
            asyncio.run(ch.JWTAuthMiddleware(inner)(scope, receive, send))

        assert inner_called == []
        assert any(m.get("code") == 4401 for m in sent), sent
        assert _snapshot(other) == before
