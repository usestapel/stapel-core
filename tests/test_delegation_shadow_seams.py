"""Where delegated tokens meet shadow users, exp/iat claims and the boot roster.

Delegated tokens (read-only, header-only, admitted only by the DRF class) and
the shadow-user work (exp/iat in validated claims, changed-columns sync,
``keep_both``, reserved ``shadow_<hex>`` names, the refusal memory, the
``stapel_shadow_identity`` boot tag) were built apart. These tests pin what
each does to the other.
"""
import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import jwt as pyjwt
import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

# The test settings do not install the app whose ready() imports these
# checks; import them so the roster sees what a deployment registers.
from stapel_core.django import blacklist_checks as _blacklist_checks  # noqa: F401

URLS = "tests.delegation_urls"
SCOPE = "items.read"
SCOPES = {SCOPE: {"paths": [r"/api/items", r"/api/items/[^/]+"]}}


@pytest.fixture(autouse=True)
def provider():
    from stapel_core.django.jwt.provider import jwt_provider

    jwt_provider.reset()
    yield jwt_provider
    jwt_provider.reset()


@pytest.fixture
def accept(settings):
    settings.STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": SCOPES}
    return settings


def _bearer(tok):
    return {"HTTP_AUTHORIZATION": f"Bearer {tok}"}


def _sign(provider, claims):
    cfg = provider.config
    claims = dict(claims)
    if cfg.issuer:
        claims.setdefault("iss", cfg.issuer)
    if cfg.audience:
        claims.setdefault("aud", cfg.audience)
    return pyjwt.encode(claims, cfg.get_signing_key(), algorithm=cfg.algorithm)


def _claims(user_id, *, username="reader", email="reader@example.com", lifetime=120, **extra):
    now = datetime.now(timezone.utc)
    base = {
        "user_id": str(user_id),
        "email": email,
        "username": username,
        "is_staff": False,
        "is_superuser": False,
        "is_active": True,
        "token_type": "delegated",
        "scope": SCOPE,
        "act": {"sub": "client-1"},
        "sid": "sess-1",
        "jti": f"jti-{uuid.uuid4().hex}",
        "iat": now,
        "exp": now + timedelta(seconds=lifetime),
    }
    base.update(extra)
    return base


def _user_table_writes(captured):
    table = get_user_model()._meta.db_table
    quoted = (f'"{table}"', f"`{table}`", f" {table} ")
    writes = []
    for query in captured.captured_queries:
        sql = query["sql"]
        head = sql.lstrip().upper()
        if head.startswith(("INSERT", "UPDATE", "DELETE")) and any(q in sql for q in quoted):
            writes.append(sql)
    return writes


# ---------------------------------------------------------------------------
# (a) exp/iat on the delegated path
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.urls(URLS)
class TestDelegatedClaimsCarryExpIat:
    def test_validated_delegated_claims_carry_integer_exp_and_iat(self, provider):
        user = get_user_model().objects.create(username="exp-reader", email="e@example.com")
        token = provider.create_delegated_token(
            user, scope=SCOPE, actor="client-1", session_id="sess-1"
        )
        raw = provider.handler.decode_token(token, verify=False)

        claims = provider.validate_delegated_token(token)

        assert claims["exp"] == raw["exp"] and claims["iat"] == raw["iat"]
        assert isinstance(claims["exp"], int) and isinstance(claims["iat"], int)
        assert 0 < claims["exp"] - claims["iat"] <= 300

    def test_minting_from_access_claims_gets_its_own_short_lifetime(self, provider):
        """Validated access claims now carry the ACCESS token's exp/iat; a
        delegated token minted from them must not inherit that expiry."""
        user = get_user_model().objects.create(username="mint-src", email="m@example.com")
        from stapel_core.django.jwt.utils import serialize_user_to_jwt_data

        data = serialize_user_to_jwt_data(user)
        access, _ = provider.create_tokens_from_data(data)
        access_claims = provider.validate_token(access)
        assert "exp" in access_claims and "iat" in access_claims
        source = {k: v for k, v in access_claims.items() if k != "staff_roles"}
        source.update(is_staff=False, is_superuser=False, is_active=True)

        token = provider.create_delegated_token(
            source, scope=SCOPE, actor="client-1", session_id="sess-1", lifetime=60
        )
        payload = provider.validate_delegated_token(token)

        assert payload["exp"] - payload["iat"] == 60
        assert payload["exp"] != access_claims["exp"]

    @pytest.mark.parametrize("lifetime, status", [(300, 200), (301, 401)])
    def test_lifetime_ceiling_with_exp_iat(self, accept, provider, lifetime, status):
        user = get_user_model().objects.create(username="ceiling", email="c@example.com")
        tok = _sign(provider, _claims(user.pk, username="ceiling", email="c@example.com",
                                      lifetime=lifetime))
        assert Client().get("/api/items", **_bearer(tok)).status_code == status


# ---------------------------------------------------------------------------
# (b) no local row: 401, nothing created, nothing remembered, nothing synced
# ---------------------------------------------------------------------------


def _forbid(name):
    def boom(*args, **kwargs):
        raise AssertionError(f"{name} reached from the delegated path")
    return boom


@pytest.fixture
def no_write_paths():
    """Every shadow/sync writer fails the test if the delegated path reaches it."""
    targets = [
        "stapel_core.django.jwt.utils.get_or_create_user_from_jwt",
        "stapel_core.django.jwt.utils._get_or_create_user_from_jwt",
        "stapel_core.django.jwt.utils._sync_user_from_jwt",
        "stapel_core.django.jwt.utils._keep_both_on_identity_collision",
        "stapel_core.django.jwt.utils._refuse_unless_present",
        "stapel_core.django.users.shadow.create_shadow_row",
        "stapel_core.django.users.shadow.ensure_shadow_user",
        "stapel_core.django.users.shadow.remember_shadow_refusal",
        "stapel_core.django.users.shadow.shadow_refusal_cached",
    ]
    patches = [patch(t, _forbid(t)) for t in targets]
    for p in patches:
        p.start()
    yield
    for p in patches:
        p.stop()


@pytest.mark.django_db
@pytest.mark.urls(URLS)
class TestNoLocalRow:
    @pytest.mark.parametrize("mode", ["keep_both", "rekey"])
    def test_stranger_401_and_creates_nothing(self, accept, provider, no_write_paths, mode):
        accept.JWT_CREATE_USERS_FROM_TOKEN = True
        accept.STAPEL_JWT_SHADOW_IDENTITY_CONFLICT = mode
        User = get_user_model()
        stranger = uuid.uuid4()
        tok = _sign(provider, _claims(stranger, username="stranger", email="s@example.com"))
        before = User.objects.count()

        with CaptureQueriesContext(connection) as captured:
            for _ in range(2):
                assert Client().get("/api/items", **_bearer(tok)).status_code == 401

        assert User.objects.count() == before
        assert not User.objects.filter(pk=stranger).exists()
        assert _user_table_writes(captured) == []

    @pytest.mark.parametrize("mode", ["keep_both", "rekey"])
    def test_colliding_username_never_reaches_conflict_fallback(
        self, accept, provider, no_write_paths, mode, caplog
    ):
        """A token for a new id whose username another row holds: the
        first-party seam would create ``shadow_<hex>`` (keep_both) or delete
        and re-create the holder (rekey). The delegated path does neither."""
        accept.JWT_CREATE_USERS_FROM_TOKEN = True
        accept.STAPEL_JWT_SHADOW_IDENTITY_CONFLICT = mode
        User = get_user_model()
        holder = User.objects.create(username="taken", email="taken@example.com")
        newcomer = uuid.uuid4()
        tok = _sign(provider, _claims(newcomer, username="taken", email="taken@example.com"))

        with CaptureQueriesContext(connection) as captured:
            assert Client().get("/api/items", **_bearer(tok)).status_code == 401

        assert _user_table_writes(captured) == []
        assert User.objects.filter(pk=holder.pk, username="taken").exists()
        assert not User.objects.filter(pk=newcomer).exists()
        assert not User.objects.filter(username__startswith="shadow_").exists()
        assert "shadow_identity_conflict" not in caplog.text

    def test_refusal_memory_untouched(self, accept, provider):
        from django.core.cache import cache

        from stapel_core.django.users.shadow import _refusal_key

        accept.JWT_CREATE_USERS_FROM_TOKEN = True
        stranger = uuid.uuid4()
        tok = _sign(provider, _claims(stranger, username="ghost", email="g@example.com"))
        assert Client().get("/api/items", **_bearer(tok)).status_code == 401
        assert cache.get(_refusal_key("token", stranger)) is None
        assert cache.get(_refusal_key("token", str(stranger))) is None

    @pytest.mark.parametrize("mode", ["consumer", "authoritative"])
    def test_existing_row_zero_user_writes_when_claims_differ(
        self, accept, provider, no_write_paths, mode
    ):
        accept.JWT_CREATE_USERS_FROM_TOKEN = mode == "consumer"
        user = get_user_model().objects.create(username="stored", email="stored@example.com")
        tok = _sign(provider, _claims(
            user.pk, username="renamed", email="renamed@example.com",
            phone="+14155550100", first_name="Changed",
        ))

        with CaptureQueriesContext(connection) as captured:
            resp = Client().get("/api/items", **_bearer(tok))

        assert resp.status_code == 200, resp.content
        assert resp.json()["user_id"] == str(user.pk)
        assert _user_table_writes(captured) == []
        user.refresh_from_db()
        assert (user.username, user.email) == ("stored", "stored@example.com")

    def test_capture_sees_a_user_write(self):
        """Control: the write detector sees the user table's UPDATE."""
        user = get_user_model().objects.create(username="ctl", email="ctl@example.com")
        with CaptureQueriesContext(connection) as captured:
            get_user_model().objects.filter(pk=user.pk).update(first_name="x")
        assert len(_user_table_writes(captured)) == 1


# ---------------------------------------------------------------------------
# (c) a row stored under its own reserved name
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.urls(URLS)
class TestReservedNameRow:
    @pytest.mark.parametrize("consumer", [True, False])
    def test_shadow_named_row_admitted_like_any_other(self, accept, provider, consumer):
        from stapel_core.django.users.shadow import shadow_reserved_username

        accept.JWT_CREATE_USERS_FROM_TOKEN = consumer
        uid = uuid.uuid4()
        name = shadow_reserved_username(uid)
        user = get_user_model().objects.create(pk=uid, username=name, email="r@example.com")
        token = provider.create_delegated_token(
            user, scope=SCOPE, actor="client-1", session_id="sess-1"
        )

        with CaptureQueriesContext(connection) as captured:
            resp = Client().get("/api/items", **_bearer(token))

        assert resp.status_code == 200, resp.content
        assert resp.json()["user_id"] == str(uid)
        assert resp.json()["read_only"] is True
        assert _user_table_writes(captured) == []
        user.refresh_from_db()
        assert user.username == name


# ---------------------------------------------------------------------------
# (d) boot roster
# ---------------------------------------------------------------------------


def _ids(findings):
    return {f.id for f in findings}


DELEGATION_IDS = {"stapel_core.delegation.E001", "stapel_core.delegation.E002",
                  "stapel_core.delegation.E003"}
SHADOW_IDS = {"stapel_core.jwt.E003"}


class TestBootRoster:
    def test_both_tags_on_the_roster(self):
        from stapel_core.django.boot import BOOT_GATE_TAGS

        assert "stapel_delegation" in BOOT_GATE_TAGS
        assert "stapel_shadow_identity" in BOOT_GATE_TAGS

    def test_default_settings_no_new_refusal(self, settings):
        from stapel_core.django.boot import run_boot_gates

        for name in ("STAPEL_DELEGATION", "STAPEL_JWT_SHADOW_IDENTITY_CONFLICT"):
            if hasattr(settings, name):
                delattr(settings, name)
        assert _ids(run_boot_gates()) & (DELEGATION_IDS | SHADOW_IDS) == set()

    def test_default_settings_worker_boots(self, settings):
        from django.core.exceptions import MiddlewareNotUsed

        from stapel_core.django.boot import BootGateMiddleware, run_boot_gates

        for name in ("STAPEL_DELEGATION", "STAPEL_JWT_SHADOW_IDENTITY_CONFLICT"):
            if hasattr(settings, name):
                delattr(settings, name)
        settings.STAPEL_BOOT_GATES = "enforce"
        assert run_boot_gates() == []
        with pytest.raises(MiddlewareNotUsed):
            BootGateMiddleware(lambda r: None)

    def test_delegation_misconfig_refuses_alone(self, settings):
        from django.core.exceptions import ImproperlyConfigured

        from stapel_core.django.boot import BootGateMiddleware, run_boot_gates

        settings.STAPEL_DELEGATION = {"ACCEPT": True}
        settings.STAPEL_BOOT_GATES = "enforce"
        found = _ids(run_boot_gates())
        assert "stapel_core.delegation.E001" in found
        assert found & SHADOW_IDS == set()
        with pytest.raises(ImproperlyConfigured, match="stapel_core.delegation.E001"):
            BootGateMiddleware(lambda r: None)

    def test_shadow_mode_misconfig_refuses_alone(self, settings):
        from django.core.exceptions import ImproperlyConfigured

        from stapel_core.django.boot import BootGateMiddleware, run_boot_gates

        settings.STAPEL_JWT_SHADOW_IDENTITY_CONFLICT = "keepboth"
        settings.STAPEL_BOOT_GATES = "enforce"
        found = _ids(run_boot_gates())
        assert "stapel_core.jwt.E003" in found
        assert found & DELEGATION_IDS == set()
        with pytest.raises(ImproperlyConfigured, match="stapel_core.jwt.E003"):
            BootGateMiddleware(lambda r: None)

    def test_both_misconfigs_refuse_together(self, settings):
        from stapel_core.django.boot import run_boot_gates

        settings.STAPEL_DELEGATION = {"ACCEPT": True}
        settings.STAPEL_JWT_SHADOW_IDENTITY_CONFLICT = "keepboth"
        found = _ids(run_boot_gates())
        assert {"stapel_core.delegation.E001", "stapel_core.jwt.E003"} <= found


# ---------------------------------------------------------------------------
# (e) the looked-up row must be the token's id, spelled the same
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.urls(URLS)
class TestLookupIdentity:
    @pytest.mark.parametrize("spelling", [
        lambda u: u.hex,                 # 32 hex, no dashes
        lambda u: str(u).upper(),        # upper-case canonical
        lambda u: "{" + str(u) + "}",    # braced
        lambda u: f"urn:uuid:{u}",       # URN
    ])
    def test_other_spelling_of_the_id_401(self, accept, provider, spelling):
        user = get_user_model().objects.create(username="spelled", email="sp@example.com")
        tok = _sign(provider, _claims(spelling(user.pk), username="spelled",
                                      email="sp@example.com"))
        assert Client().get("/api/items", **_bearer(tok)).status_code == 401

    def test_canonical_spelling_200(self, accept, provider):
        user = get_user_model().objects.create(username="canon", email="ca@example.com")
        tok = _sign(provider, _claims(user.pk, username="canon", email="ca@example.com"))
        resp = Client().get("/api/items", **_bearer(tok))
        assert resp.status_code == 200
        assert resp.json()["user_id"] == str(user.pk)


# ---------------------------------------------------------------------------
# (f) websocket handshake
# ---------------------------------------------------------------------------


class _Sender:
    def __init__(self):
        self.sent = []

    async def __call__(self, message):
        self.sent.append(message)


async def _connect():
    return {"type": "websocket.connect"}


def _handshake(headers=(), query=b"", subprotocols=()):
    from stapel_core.django.jwt import channels as ch

    seen = {}

    async def inner(scope, receive, send):
        seen.update(scope)

    send = _Sender()
    scope = {"type": "websocket", "query_string": query, "headers": list(headers),
             "subprotocols": list(subprotocols)}
    admit_anyone = lambda claims, *a, **k: SimpleNamespace(  # noqa: E731
        pk=claims["user_id"], is_authenticated=True)
    with patch("stapel_core.django.jwt.utils.get_or_create_user_from_jwt", admit_anyone):
        asyncio.run(ch.JWTAuthMiddleware(inner, allowed_origins=["https://app.example"])(
            scope, _connect, send))
    return seen, send.sent


@pytest.mark.usefixtures("accept")
class TestWebsocketHandshake:
    def _delegated(self, provider):
        return _sign(provider, _claims(uuid.uuid4()))

    def test_access_token_scope_carries_exp_iat(self, provider):
        access, _ = provider.create_tokens_from_data({
            "user_id": str(uuid.uuid4()), "email": "w@example.com",
            "username": "w", "is_staff": False,
        })
        raw = provider.handler.decode_token(access, verify=False)
        seen, _ = _handshake(headers=[(b"authorization", f"Bearer {access}".encode())])
        assert seen["stapel_claims"]["exp"] == raw["exp"]
        assert seen["stapel_claims"]["iat"] == raw["iat"]

    def test_delegated_in_authorization_header_refused(self, provider):
        tok = self._delegated(provider)
        seen, sent = _handshake(headers=[(b"authorization", f"Bearer {tok}".encode())])
        assert seen == {}
        assert sent == [{"type": "websocket.close", "code": 4401}]

    def test_delegated_in_query_refused(self, provider, settings):
        settings.STAPEL_WS_QUERY_TOKEN = True
        tok = self._delegated(provider)
        seen, sent = _handshake(query=f"token={tok}".encode())
        assert seen == {}
        assert sent and sent[-1]["type"] == "websocket.close"

    def test_delegated_in_cookie_refused(self, provider):
        from stapel_core.django.jwt.utils import jwt_cookie_names

        tok = self._delegated(provider)
        access_name, _ = jwt_cookie_names()
        seen, sent = _handshake(headers=[
            (b"cookie", f"{access_name}={tok}".encode()),
            (b"origin", b"https://app.example"),
        ])
        assert seen == {}
        assert sent and sent[-1]["type"] == "websocket.close"
