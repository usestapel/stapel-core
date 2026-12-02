"""Delegated tokens: minted here, refused everywhere but one place.

HTTP-level against ``tests.delegation_urls`` through the real DRF
authentication class and the core exception handler. Each refusal is a
test that goes red when its guard is removed (see the inversion notes in the
change's report).
"""
from datetime import datetime, timedelta, timezone

import jwt as pyjwt
import pytest
from django.contrib.auth import get_user_model
from django.core import checks
from django.test import Client, override_settings

from stapel_core.django.jwt.delegation import (
    Delegation,
    path_allowed,
)
from stapel_core.django.jwt.delegation_checks import (
    E001_NO_RULES,
    E002_BAD_RULE,
    E003_BAD_SHAPE,
    check_delegation_settings,
)

URLS = "tests.delegation_urls"
SCOPE = "items.read"

SCOPES = {
    SCOPE: {"paths": [r"/api/items", r"/api/items/[^/]+", r"^/api/docs/.*$"]},
    "other.read": {"paths": [r"/api/other"]},
}

pytestmark = [pytest.mark.django_db, pytest.mark.urls(URLS)]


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


@pytest.fixture
def user():
    return get_user_model().objects.create(username="reader", email="reader@example.com")


@pytest.fixture
def token(provider, user):
    return provider.create_delegated_token(
        user, scope=SCOPE, actor="client-1", session_id="sess-1"
    )


def _bearer(tok):
    return {"HTTP_AUTHORIZATION": f"Bearer {tok}"}


def _sign(provider, claims):
    """Sign arbitrary claims with the service key (shapes the minter refuses)."""
    cfg = provider.config
    claims = dict(claims)
    if cfg.issuer:
        claims.setdefault("iss", cfg.issuer)
    if cfg.audience:
        claims.setdefault("aud", cfg.audience)
    return pyjwt.encode(claims, cfg.get_signing_key(), algorithm=cfg.algorithm)


def _claims(user, **overrides):
    now = datetime.now(timezone.utc)
    base = {
        "user_id": str(user.pk),
        "email": user.email,
        "username": user.username,
        "is_staff": False,
        "is_superuser": False,
        "is_active": True,
        "token_type": "delegated",
        "scope": SCOPE,
        "act": {"sub": "client-1"},
        "sid": "sess-1",
        "jti": "jti-crafted-1",
        "iat": now,
        "exp": now + timedelta(seconds=120),
    }
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not _DROP}


_DROP = object()


def _key(resp):
    return resp.json().get("localizable_error")


# ---------------------------------------------------------------------------
# Never a session credential
# ---------------------------------------------------------------------------


class TestRefusedByEveryAccessVerifier:
    def test_delegated_refused_by_validate_token(self, provider, token):
        # validate_token -> TokenManager.validate_access_token: type "access" only.
        assert provider.validate_token(token) is None
        assert provider.manager.validate_access_token(token) is None
        assert provider.manager.validate_refresh_token(token) is None
        payload = provider.validate_delegated_token(token)
        assert payload["token_type"] == "delegated"
        assert payload["scope"] == SCOPE
        assert payload["act"] == {"sub": "client-1"}
        assert payload["sid"] == "sess-1"
        assert payload["jti"]

    def test_access_token_refused_by_validate_delegated_token(self, provider, user):
        from stapel_core.django.jwt.utils import serialize_user_to_jwt_data

        access, refresh = provider.create_tokens_from_data(serialize_user_to_jwt_data(user))
        assert provider.validate_delegated_token(access) is None
        assert provider.validate_delegated_token(refresh) is None

    def test_no_refresh_counterpart(self, provider, token):
        assert provider.refresh_access_token(token) is None


class TestHeaderOnly:
    def test_delegated_in_cookie_401(self, accept, token):
        from stapel_core.django.jwt.utils import jwt_cookie_names

        client = Client()
        client.cookies[jwt_cookie_names()[0]] = token
        resp = client.get("/api/items")
        assert resp.status_code == 401

    def test_delegated_in_refresh_cookie_401(self, accept, token):
        from stapel_core.django.jwt.utils import jwt_cookie_names

        client = Client()
        client.cookies[jwt_cookie_names()[1]] = token
        resp = client.get("/api/items")
        assert resp.status_code == 401

    def test_header_is_admitted(self, accept, token, user):
        resp = Client().get("/api/items", **_bearer(token))
        assert resp.status_code == 200, resp.content
        body = resp.json()
        assert body["user_id"] == str(user.pk)
        assert body["read_only"] is True
        assert body["read_only_http"] is True
        assert body["scopes"] == [SCOPE]
        assert body["actor"] == "client-1"

    def test_first_party_cookie_plus_delegated_header_401(self, accept, token, provider, user):
        """Both credentials: refused outright, neither one is used."""
        from stapel_core.django.jwt.utils import jwt_cookie_names, serialize_user_to_jwt_data

        access, _ = provider.create_tokens_from_data(serialize_user_to_jwt_data(user))
        client = Client()
        client.cookies[jwt_cookie_names()[0]] = access
        assert client.get("/api/items", **_bearer(token)).status_code == 401
        # The cookie alone is a full first-party session (control).
        assert client.get("/api/items").status_code == 200
        assert client.get("/api/items").json()["read_only"] is False

    def test_session_cookie_plus_delegated_header_401(self, accept, token):
        client = Client()
        client.cookies["sessionid"] = "anything"
        assert client.get("/api/items", **_bearer(token)).status_code == 401

    @override_settings(
        SESSION_ENGINE="django.contrib.sessions.backends.cache",
        MIDDLEWARE=[
            "django.contrib.sessions.middleware.SessionMiddleware",
            "django.contrib.auth.middleware.AuthenticationMiddleware",
            "stapel_core.django.jwt.middleware.JWTAuthMiddleware",
            "django.middleware.common.CommonMiddleware",
        ],
    )
    def test_no_session_cookie_set(self, accept, token, provider, user):
        from django.conf import settings

        from stapel_core.django.jwt.utils import jwt_cookie_names, serialize_user_to_jwt_data

        resp = Client().get("/api/items", **_bearer(token))
        assert resp.status_code == 200, resp.content
        assert settings.SESSION_COOKIE_NAME not in resp.cookies
        assert not set(jwt_cookie_names()) & set(resp.cookies)

        # Control: the same stack DOES leave a session behind for an access
        # token, so the assertion above can see a session cookie.
        access, _ = provider.create_tokens_from_data(serialize_user_to_jwt_data(user))
        control = Client().get("/api/items", **_bearer(access))
        assert control.status_code == 200
        assert settings.SESSION_COOKIE_NAME in control.cookies


# ---------------------------------------------------------------------------
# Read-only and scope-limited
# ---------------------------------------------------------------------------


class TestMethodAndPath:
    @pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
    def test_unsafe_method_403(self, accept, token, method):
        resp = getattr(Client(), method)("/api/items", **_bearer(token))
        assert resp.status_code == 403
        assert _key(resp) == "error.403.delegation_scope"

    @pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
    def test_unsafe_method_allowed_for_access_token(self, accept, provider, user, method):
        """Control: the 403 above is the delegation's, not the view's."""
        from stapel_core.django.jwt.utils import serialize_user_to_jwt_data

        access, _ = provider.create_tokens_from_data(serialize_user_to_jwt_data(user))
        assert getattr(Client(), method)("/api/items", **_bearer(access)).status_code == 200

    def test_options_403(self, accept, token):
        resp = Client().options("/api/items", **_bearer(token))
        assert resp.status_code == 403
        assert _key(resp) == "error.403.delegation_scope"

    def test_head_allowed(self, accept, token):
        assert Client().head("/api/items", **_bearer(token)).status_code == 200

    def test_path_outside_scope_403(self, accept, token):
        resp = Client().get("/api/secret", **_bearer(token))
        assert resp.status_code == 403
        assert _key(resp) == "error.403.delegation_scope"

    def test_path_of_another_scope_403(self, accept, token):
        assert Client().get("/api/other", **_bearer(token)).status_code == 403

    def test_detail_path_in_scope(self, accept, token):
        assert Client().get("/api/items/abc", **_bearer(token)).status_code == 200

    def test_trailing_slash_variant_403(self, accept, token):
        assert Client().get("/api/items/", **_bearer(token)).status_code == 403

    def test_unanchored_rule_does_not_match_a_longer_path(self, accept, token):
        # Rule r"/api/items/[^/]+" has no anchors; re.search would match.
        assert Client().get("/api/items/abc/more", **_bearer(token)).status_code == 403

    @pytest.mark.parametrize("url", [
        "/api/docs/../secret",
        "/api/docs/%2e%2e/secret",
        "/api/docs/%2E%2E/secret",
        "/api/docs/./x",
        "/api/docs//x",
        "/api/docs/x%2F..%2F..%2Fsecret",
        "/api/docs/a%5C..%5Csecret",
        "/api/docs/a%2525b",
    ])
    def test_non_canonical_path_403(self, accept, token, url):
        # The rule r"^/api/docs/.*$" would match each of these strings.
        assert Client().get(url, **_bearer(token)).status_code == 403

    def test_canonical_docs_path_allowed(self, accept, token):
        assert Client().get("/api/docs/a/b", **_bearer(token)).status_code == 200

    def test_query_string_is_irrelevant(self, accept, token):
        ok = Client().get("/api/items?next=/api/secret&x=..%2F", **_bearer(token))
        assert ok.status_code == 200
        denied = Client().get("/api/secret?path=/api/items", **_bearer(token))
        assert denied.status_code == 403

    def test_enforced_on_the_routed_path_not_script_name(self, accept, token):
        """With SCRIPT_NAME set, the resolver routes on path_info; so do rules."""
        resp = Client().get("/api/items", SCRIPT_NAME="/svc", **_bearer(token))
        assert resp.status_code == 200, resp.content

    def test_scope_with_no_rule_on_this_service_403(self, accept, provider, user):
        tok = provider.create_delegated_token(
            user, scope="unknown.read", actor="client-1", session_id="sess-1"
        )
        assert Client().get("/api/items", **_bearer(tok)).status_code == 403

    def test_multi_scope_token(self, accept, provider, user):
        tok = provider.create_delegated_token(
            user, scope=["other.read", SCOPE], actor="c", session_id="s"
        )
        assert Client().get("/api/other", **_bearer(tok)).status_code == 200
        assert Client().get("/api/items", **_bearer(tok)).status_code == 200
        assert Client().get("/api/secret", **_bearer(tok)).status_code == 403

    def test_path_allowed_unit(self, accept):
        assert path_allowed("/api/items", [SCOPE])
        assert not path_allowed("/api/items/a%2Fb", [SCOPE])
        assert not path_allowed("api/items", [SCOPE])
        assert not path_allowed("/api/items\n", [SCOPE])
        assert not path_allowed("/api/items", ["nope"])


# ---------------------------------------------------------------------------
# The service gate and the token's own validity
# ---------------------------------------------------------------------------


class TestServiceGate:
    def test_service_without_accept_401(self, token):
        resp = Client().get("/api/items", **_bearer(token))
        assert resp.status_code == 401

    def test_accept_must_be_true_not_truthy(self, settings, token):
        settings.STAPEL_DELEGATION = {"ACCEPT": "true", "SCOPES": SCOPES}
        assert Client().get("/api/items", **_bearer(token)).status_code == 401

    def test_unsafe_method_without_accept_is_401(self, token):
        assert Client().post("/api/items", **_bearer(token)).status_code == 401


class TestTokenValidity:
    def test_expired_401(self, accept, provider, user):
        past = datetime.now(timezone.utc) - timedelta(seconds=600)
        tok = _sign(provider, _claims(user, iat=past, exp=past + timedelta(seconds=60)))
        assert Client().get("/api/items", **_bearer(tok)).status_code == 401

    def test_blacklisted_jti_401(self, accept, provider, token):
        assert Client().get("/api/items", **_bearer(token)).status_code == 200
        assert provider.blacklist_token(token) is True
        assert Client().get("/api/items", **_bearer(token)).status_code == 401

    def test_banned_user_401(self, accept, token, user):
        from stapel_core.django.jwt.authentication import blacklist_user

        assert Client().get("/api/items", **_bearer(token)).status_code == 200
        assert blacklist_user(str(user.pk)) is True
        assert Client().get("/api/items", **_bearer(token)).status_code == 401

    def test_bad_signature_401(self, accept, user, provider):
        claims = _claims(user)
        tok = pyjwt.encode(claims, "some-other-key-of-sufficient-length!!", algorithm="HS256")
        assert Client().get("/api/items", **_bearer(tok)).status_code == 401

    def test_crafted_valid_token_is_admitted(self, accept, provider, user):
        """Control for the claim tests below: the crafted baseline passes."""
        tok = _sign(provider, _claims(user))
        assert Client().get("/api/items", **_bearer(tok)).status_code == 200

    @pytest.mark.parametrize("claim", ["scope", "sid", "act", "user_id", "jti", "iat", "exp"])
    def test_missing_claim_401(self, accept, provider, user, claim):
        tok = _sign(provider, _claims(user, **{claim: _DROP}))
        assert Client().get("/api/items", **_bearer(tok)).status_code == 401

    @pytest.mark.parametrize("override", [
        {"scope": ""},
        {"scope": ["items.read"]},
        {"sid": ""},
        {"act": "client-1"},
        {"act": {"sub": ""}},
        {"act": {}},
    ])
    def test_malformed_claim_401(self, accept, provider, user, override):
        tok = _sign(provider, _claims(user, **override))
        assert Client().get("/api/items", **_bearer(tok)).status_code == 401

    def test_lifetime_over_this_service_ceiling_401(self, accept, provider, user):
        now = datetime.now(timezone.utc)
        tok = _sign(provider, _claims(user, iat=now, exp=now + timedelta(seconds=301)))
        assert Client().get("/api/items", **_bearer(tok)).status_code == 401


class TestPrivilegedPrincipal:
    @pytest.mark.parametrize("claim", ["is_staff", "is_superuser", "is_anonymous"])
    def test_privileged_claim_401(self, accept, provider, user, claim):
        tok = _sign(provider, _claims(user, **{claim: True}))
        assert Client().get("/api/items", **_bearer(tok)).status_code == 401

    def test_inactive_claim_401(self, accept, provider, user):
        tok = _sign(provider, _claims(user, is_active=False))
        assert Client().get("/api/items", **_bearer(tok)).status_code == 401

    @pytest.mark.parametrize("mode", ["consumer", "authoritative"])
    @pytest.mark.parametrize("field", ["is_staff", "is_superuser"])
    def test_privileged_local_user_401(self, accept, token, user, field, mode):
        """The STORED row decides, in both modes, and it is never demoted to pass."""
        accept.JWT_CREATE_USERS_FROM_TOKEN = mode == "consumer"
        assert Client().get("/api/items", **_bearer(token)).status_code == 200
        setattr(user, field, True)
        user.save()
        assert Client().get("/api/items", **_bearer(token)).status_code == 401
        user.refresh_from_db()
        assert getattr(user, field) is True, "the delegated path demoted the row"

    @pytest.mark.parametrize("mode", ["consumer", "authoritative"])
    @pytest.mark.parametrize("field,value", [
        ("is_active", False), ("is_anonymous", True),
    ])
    def test_inactive_or_anonymous_local_user_401(self, accept, token, user, field, value, mode):
        accept.JWT_CREATE_USERS_FROM_TOKEN = mode == "consumer"
        setattr(user, field, value)
        user.save()
        assert Client().get("/api/items", **_bearer(token)).status_code == 401

    @pytest.mark.parametrize("field", ["is_staff", "is_superuser"])
    def test_minting_for_privileged_user_refused(self, provider, user, field):
        setattr(user, field, True)
        with pytest.raises(ValueError):
            provider.create_delegated_token(user, scope=SCOPE, actor="c", session_id="s")


# ---------------------------------------------------------------------------
# Minting
# ---------------------------------------------------------------------------


class TestMint:
    def _lifetime(self, provider, tok):
        payload = provider.handler.decode_token(tok)
        return payload["exp"] - payload["iat"]

    def test_default_lifetime_is_the_ceiling(self, provider, token):
        assert self._lifetime(provider, token) == 300

    def test_lifetime_clamped_to_max(self, provider, user):
        tok = provider.create_delegated_token(
            user, scope=SCOPE, actor="c", session_id="s", lifetime=3600
        )
        assert self._lifetime(provider, tok) == 300

    def test_lifetime_clamped_to_configured_max(self, settings, provider, user):
        settings.STAPEL_DELEGATION = {"MAX_LIFETIME_SECONDS": 120}
        tok = provider.create_delegated_token(
            user, scope=SCOPE, actor="c", session_id="s", lifetime=3600
        )
        assert self._lifetime(provider, tok) == 120

    def test_shorter_lifetime_kept(self, provider, user):
        tok = provider.create_delegated_token(
            user, scope=SCOPE, actor="c", session_id="s", lifetime=60
        )
        assert self._lifetime(provider, tok) == 60

    def test_claims(self, provider, token, user):
        payload = provider.handler.decode_token(token)
        assert payload["token_type"] == "delegated"
        assert payload["scope"] == SCOPE
        assert payload["act"] == {"sub": "client-1"}
        assert payload["sid"] == "sess-1"
        assert payload["user_id"] == str(user.pk)
        assert payload["jti"]

    @pytest.mark.parametrize("kwargs", [
        {"scope": "", "actor": "c", "session_id": "s"},
        {"scope": SCOPE, "actor": "", "session_id": "s"},
        {"scope": SCOPE, "actor": "c", "session_id": ""},
    ])
    def test_empty_claims_refused(self, provider, user, kwargs):
        with pytest.raises(ValueError):
            provider.create_delegated_token(user, **kwargs)

    @pytest.mark.parametrize("claim,value", [
        ("token_type", "access"), ("exp", 1), ("iat", 1), ("jti", "j"), ("iss", "x"),
        ("aud", "x"), ("scope", "x"), ("act", {"sub": "x"}), ("sid", "x"),
        ("nbf", 1), ("user_id", "someone-else"), ("is_staff", True),
        ("is_superuser", True), ("is_active", False), ("is_anonymous", True),
        ("staff_roles", ["admin"]),
    ])
    def test_extra_cannot_override_reserved_claims(self, provider, user, claim, value):
        with pytest.raises(ValueError):
            provider.create_delegated_token(
                user, scope=SCOPE, actor="c", session_id="s",
                extra={claim: value},
            )

    def test_extra_may_carry_other_claims(self, provider, user):
        tok = provider.create_delegated_token(
            user, scope=SCOPE, actor="c", session_id="s", extra={"connection": "c-1"}
        )
        assert provider.handler.decode_token(tok)["connection"] == "c-1"

    @pytest.mark.parametrize("missing", ["is_staff", "is_superuser", "is_active"])
    def test_dict_user_data_must_state_privilege_flags(self, provider, user, missing):
        data = {"user_id": str(user.pk), "is_staff": False, "is_superuser": False, "is_active": True}
        data.pop(missing)
        with pytest.raises(ValueError):
            provider.create_delegated_token(data, scope=SCOPE, actor="c", session_id="s")

    @pytest.mark.parametrize("override", [
        {"staff_roles": []}, {"is_staff": 0}, {"is_active": 1}, {"is_anonymous": "no"},
    ])
    def test_dict_user_data_refuses_roles_and_non_bool_flags(self, provider, user, override):
        data = {"user_id": str(user.pk), "is_staff": False, "is_superuser": False, "is_active": True}
        data.update(override)
        with pytest.raises(ValueError):
            provider.create_delegated_token(data, scope=SCOPE, actor="c", session_id="s")


# ---------------------------------------------------------------------------
# Readers
# ---------------------------------------------------------------------------


class TestReaders:
    def test_first_party_request_is_not_read_only(self, accept, provider, user):
        from stapel_core.django.jwt.utils import serialize_user_to_jwt_data

        access, _ = provider.create_tokens_from_data(serialize_user_to_jwt_data(user))
        body = Client().get("/api/items", **_bearer(access)).json()
        assert body["read_only"] is False
        assert body["read_only_http"] is False
        assert body["scopes"] is None

    def test_none_request(self):
        from stapel_core.django.jwt.delegation import is_read_only, request_delegation

        assert request_delegation(None) is None
        assert is_read_only(None) is False

    def test_delegation_is_frozen(self):
        d = Delegation("u", ("s",), "a", "sid", "j", 1)
        with pytest.raises(Exception):
            d.user_id = "x"  # type: ignore[misc]
        assert d.read_only is True


# ---------------------------------------------------------------------------
# Boot checks
# ---------------------------------------------------------------------------


def _ids(findings):
    return [f.id for f in findings]


class TestBootChecks:
    def test_clean(self, accept):
        # Only the access-record advisory: ACCEPT without ACCESS_TOPIC.
        assert _ids(check_delegation_settings()) == ["stapel_core.delegation.W003"]

    def test_default_is_clean(self):
        assert check_delegation_settings() == []

    def test_e001_accept_without_rules(self, settings):
        settings.STAPEL_DELEGATION = {"ACCEPT": True}
        assert E001_NO_RULES in _ids(check_delegation_settings())

    def test_e001_accept_with_empty_rules(self, settings):
        settings.STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": {"x": {"paths": []}}}
        assert E001_NO_RULES in _ids(check_delegation_settings())

    def test_e002_rule_does_not_compile(self, settings):
        settings.STAPEL_DELEGATION = {
            "ACCEPT": True,
            "SCOPES": {"x": {"paths": [r"/api/items", r"/api/([unclosed"]}},
        }
        ids = _ids(check_delegation_settings())
        assert E002_BAD_RULE in ids
        assert E001_NO_RULES not in ids

    def test_e002_non_string_rule(self, settings):
        settings.STAPEL_DELEGATION = {"SCOPES": {"x": {"paths": [42]}}}
        assert E002_BAD_RULE in _ids(check_delegation_settings())

    def test_e003_bad_shape(self, settings):
        settings.STAPEL_DELEGATION = {"SCOPES": {"x": ["/api/items"]}}
        assert E003_BAD_SHAPE in _ids(check_delegation_settings())
        settings.STAPEL_DELEGATION = {"MAX_LIFETIME_SECONDS": 0}
        assert E003_BAD_SHAPE in _ids(check_delegation_settings())

    def test_registered_with_django(self, settings):
        """The checks run under `manage.py check`, not only when called."""
        settings.STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": {"x": {"paths": ["(["]}}}
        found = _ids(checks.run_checks(tags=["stapel_delegation"]))
        assert E001_NO_RULES in found
        assert E002_BAD_RULE in found

    def test_not_silenceable(self, settings):
        settings.STAPEL_DELEGATION = {"ACCEPT": True}
        settings.SILENCED_SYSTEM_CHECKS = [E001_NO_RULES]
        found = [f for f in checks.run_checks(tags=["stapel_delegation"]) if not f.is_silenced()]
        assert E001_NO_RULES in _ids(found)


# ---------------------------------------------------------------------------
# Review findings: the delegated path never writes a user row (F1)
# ---------------------------------------------------------------------------


def _snapshot(user):
    """Every concrete column of the stored row."""
    fresh = type(user).objects.get(pk=user.pk)
    return {f.attname: getattr(fresh, f.attname) for f in fresh._meta.concrete_fields}


class TestNoUserWrites:
    @pytest.mark.parametrize("mode", ["consumer", "authoritative"])
    def test_delegated_get_does_not_write_user_row(self, accept, provider, user, mode):
        accept.JWT_CREATE_USERS_FROM_TOKEN = mode == "consumer"
        user.staff_roles = []
        user.auth_type = "email"
        user.save()
        before = _snapshot(user)
        # Claims that the first-party sync writer would replay onto the row.
        tok = _sign(provider, _claims(
            user, email="changed@example.com", auth_type="phone", phone="+14155550100",
        ))
        resp = Client().get("/api/items", **_bearer(tok))
        assert resp.status_code == 200, resp.content
        assert _snapshot(user) == before

    @pytest.mark.parametrize("roles", [[], ["support"]])
    def test_staff_roles_claim_401(self, accept, provider, user, roles):
        tok = _sign(provider, _claims(user, staff_roles=roles))
        assert Client().get("/api/items", **_bearer(tok)).status_code == 401

    @pytest.mark.parametrize("override", [
        {"is_staff": 0}, {"is_superuser": "false"}, {"is_anonymous": 1},
        {"is_anonymous": 0}, {"is_active": 0}, {"is_active": "yes"}, {"is_staff": None},
    ])
    def test_non_bool_flag_claim_401(self, accept, provider, user, override):
        tok = _sign(provider, _claims(user, **override))
        assert Client().get("/api/items", **_bearer(tok)).status_code == 401

    @pytest.mark.parametrize("mode", ["consumer", "authoritative"])
    def test_first_contact_creates_nothing(self, accept, provider, mode):
        """No local row: 401 in both modes, and no row appears (see the report
        for why first-contact creation is not done on this path)."""
        import uuid

        accept.JWT_CREATE_USERS_FROM_TOKEN = mode == "consumer"
        User = get_user_model()
        stranger = type("U", (), {"pk": uuid.uuid4(), "email": "new@example.com", "username": "new"})
        tok = _sign(provider, _claims(stranger))
        before = User.objects.count()
        for _ in range(2):
            assert Client().get("/api/items", **_bearer(tok)).status_code == 401
        assert User.objects.count() == before
        assert not User.objects.filter(pk=stranger.pk).exists()

    def test_never_rekeys_an_existing_row(self, accept, provider, user):
        """Consumer mode, a token for a new id whose username/email collide
        with an existing row: the first-party path would delete and re-create
        that row. The delegated path refuses and leaves it alone."""
        import uuid

        accept.JWT_CREATE_USERS_FROM_TOKEN = True
        before = _snapshot(user)
        twin = type("U", (), {"pk": uuid.uuid4(), "email": user.email, "username": user.username})
        tok = _sign(provider, _claims(twin))
        assert Client().get("/api/items", **_bearer(tok)).status_code == 401
        assert _snapshot(user) == before
        assert not get_user_model().objects.filter(pk=twin.pk).exists()

    def test_request_user_carries_no_claim_roles(self, accept, token):
        from stapel_core.access.sources import CLAIM_ATTR

        resp = Client().get("/api/items/claimattr", **_bearer(token))
        assert resp.status_code == 200
        assert resp.json()["claim_attr"] is None, CLAIM_ATTR


# ---------------------------------------------------------------------------
# F3: the checks run at worker boot
# ---------------------------------------------------------------------------


class TestBootGate:
    def test_delegation_is_on_the_boot_gate_roster(self):
        from stapel_core.django.boot import BOOT_GATE_TAGS

        assert "stapel_delegation" in BOOT_GATE_TAGS

    def test_run_boot_gates_refuses_accept_without_rules(self, settings):
        from stapel_core.django.boot import run_boot_gates

        settings.STAPEL_DELEGATION = {"ACCEPT": True}
        assert E001_NO_RULES in _ids(run_boot_gates())


# ---------------------------------------------------------------------------
# F4: path length cap and rule-quality warnings
# ---------------------------------------------------------------------------


class TestRuleQuality:
    def test_overlong_path_403(self, accept, token):
        url = "/api/docs/" + "a" * 2048
        assert Client().get(url, **_bearer(token)).status_code == 403

    def test_path_at_the_cap_allowed(self, accept, token):
        url = "/api/docs/" + "a" * (2048 - len("/api/docs/"))
        assert len(url) == 2048
        assert Client().get(url, **_bearer(token)).status_code == 200

    @pytest.mark.parametrize("rule", [r".*", r"/.*", r"", r"/x|.*", r"/", r"/[^?]*"])
    def test_w001_rule_matches_anything(self, settings, rule):
        from stapel_core.django.jwt.delegation_checks import W001_RULE_TOO_BROAD

        settings.STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": {"x": {"paths": [r"/api/items", rule]}}}
        findings = check_delegation_settings()
        assert W001_RULE_TOO_BROAD in _ids(findings)
        assert all(f.level < checks.ERROR for f in findings if f.id == W001_RULE_TOO_BROAD)

    def test_w001_silent_on_narrow_rules(self, accept):
        from stapel_core.django.jwt.delegation_checks import W001_RULE_TOO_BROAD

        assert W001_RULE_TOO_BROAD not in _ids(check_delegation_settings())

    def test_w002_scope_name_with_whitespace(self, settings):
        from stapel_core.django.jwt.delegation_checks import W002_SCOPE_NAME

        settings.STAPEL_DELEGATION = {"SCOPES": {"items read": {"paths": [r"/api/items"]}}}
        assert W002_SCOPE_NAME in _ids(check_delegation_settings())


# ---------------------------------------------------------------------------
# F5: scheme spelling cannot route a delegated token around the door
# ---------------------------------------------------------------------------

SESSION_STACK = dict(
    SESSION_ENGINE="django.contrib.sessions.backends.cache",
    MIDDLEWARE=[
        "django.contrib.sessions.middleware.SessionMiddleware",
        "django.contrib.auth.middleware.AuthenticationMiddleware",
        "django.middleware.common.CommonMiddleware",
    ],
)


class TestSchemeSpelling:
    @pytest.mark.parametrize("prefix", ["bearer ", "Bearer  ", "BEARER ", "Bearer\t", " Bearer "])
    def test_spelling_alone_is_admitted_as_delegated(self, accept, token, prefix):
        resp = Client().get("/api/items", HTTP_AUTHORIZATION=prefix + token)
        assert resp.status_code == 200, resp.content
        assert resp.json()["read_only"] is True

    @pytest.mark.parametrize("prefix", ["bearer ", "Bearer  "])
    def test_spelling_with_session_cookie_401(self, accept, token, user, prefix):
        with override_settings(**SESSION_STACK):
            client = Client()
            client.force_login(user)
            # Control: the session alone is a full first-party login there.
            control = client.get("/api/items/session")
            assert control.status_code == 200, control.content
            assert control.json()["read_only"] is False
            resp = client.get("/api/items/session", HTTP_AUTHORIZATION=prefix + token)
            assert resp.status_code == 401, resp.content
