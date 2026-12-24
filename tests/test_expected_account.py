"""A request made for one account is not served as another.

``X-Stapel-Expected-Account`` names the account. Every scenario is a real
request through the middleware stack (or an ASGI handshake); the views record
that they ran and write a row, so "refused" means neither happened.
"""
import uuid
from datetime import timedelta
from unittest.mock import patch

import jwt as pyjwt
import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from stapel_core.django.api.errors import (
    ERR_400_EXPECTED_ACCOUNT_INVALID,
    ERR_409_ACCOUNT_MISMATCH,
)
from stapel_core.django.jwt import expected_account as rule
from stapel_core.django.jwt.authentication import blacklist_user
from stapel_core.django.jwt.deactivation import deactivate_user
from stapel_core.django.jwt.provider import jwt_provider
from stapel_core.django.jwt.utils import serialize_user_to_jwt_data
from tests.expected_account_urls import RAN
from tests.test_guest_flag_sync import serving

User = get_user_model()
pytestmark = pytest.mark.django_db

JWT_MIDDLEWARE = "stapel_core.django.jwt.middleware.JWTAuthMiddleware"
STACK = [
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "stapel_core.django.jwt.middleware.CsrfExemptAPIMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    JWT_MIDDLEWARE,
    "stapel_core.django.jwt.middleware.ServiceAPIKeyMiddleware",
]
WITHOUT_JWT_MIDDLEWARE = [m for m in STACK if m != JWT_MIDDLEWARE]
METHODS = ["get", "post", "put", "patch", "delete"]
TOKEN_VIEWS = ["/api/write", "/api/open", "/api/with-session", "/docs/write", "/docs/open"]
#: Views that never ask DRF who the user is.
OUTSIDE_DRF = ["/api/no-authentication", "/api/plain", "/docs/plain"]


@pytest.fixture(autouse=True)
def service():
    RAN.clear()
    with serving(
        ROOT_URLCONF="tests.expected_account_urls",
        MIDDLEWARE=STACK,
        SERVICE_API_KEY="service-key",
        CORS_ALLOWED_ORIGINS=["https://app.example.com"],
    ):
        yield


def account(**fields):
    uid = uuid.uuid4()
    return User.objects.create_user(
        pk=uid, username=f"n{uid.hex[:12]}", email=f"{uid.hex[:8]}@example.com", **fields)


def guest():
    return account(is_anonymous=True, auth_type="anonymous")


def stranger():
    """An account this service has no copy of."""
    user = account()
    data = serialize_user_to_jwt_data(user)
    user.delete()
    from stapel_core.core.revocation_store import revocation_cache

    revocation_cache().clear()
    return data


def tokens(user):
    data = user if isinstance(user, dict) else serialize_user_to_jwt_data(user)
    return jwt_provider.create_tokens_from_data(data)


def expired(user):
    config = jwt_provider.config
    claims = pyjwt.decode(tokens(user)[0], options={"verify_signature": False})
    claims["exp"] = timezone.now() - timedelta(minutes=5)
    return pyjwt.encode(claims, config.get_signing_key(), algorithm=config.algorithm)


def carrying(how, user):
    """``(client, request extras)`` of a caller signed in as *user*."""
    client = Client()
    if user is None:
        return client, {}
    if how == "bearer":
        return client, {"HTTP_AUTHORIZATION": f"Bearer {tokens(user)[0]}"}
    if how == "session":
        client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        return client, {}
    client.cookies["stapel_jwt"] = tokens(user)[0]
    return client, {}


def send(client, path, expected=None, method="post", **extra):
    if expected is not None:
        extra["HTTP_X_STAPEL_EXPECTED_ACCOUNT"] = str(expected)
    return getattr(client, method)(path, **extra)


def rows():
    return {
        "groups": Group.objects.count(),
        "users": list(User.objects.order_by("pk").values()),
    }


def assert_refused(response, before, status=409, key=ERR_409_ACCOUNT_MISMATCH):
    assert (response.status_code, RAN) == (status, [])
    body = response.json()
    assert set(body) == {"localizable_error", "error", "params", "error_language"}
    assert (body["localizable_error"], body["params"]) == (key, {})
    assert rows() == before


class TestWithoutTheHeader:
    @pytest.mark.parametrize("how", ["cookie", "bearer"])
    @pytest.mark.parametrize("path", TOKEN_VIEWS)
    def test_a_signed_in_request_is_served(self, how, path):
        user = account()
        client, extra = carrying(how, user)
        assert send(client, path, **extra).json() == {"user": str(user.pk)}

    def test_nobody_is_unauthorized_or_anonymous_as_before(self):
        assert send(Client(), "/api/write").status_code == 401
        assert send(Client(), "/api/open").json() == {"user": None}


class TestTheSameAccount:
    @pytest.mark.parametrize("how", ["cookie", "bearer"])
    @pytest.mark.parametrize("path", TOKEN_VIEWS + OUTSIDE_DRF)
    def test_is_served(self, how, path):
        user = account()
        client, extra = carrying(how, user)
        response = send(client, path, user.pk, **extra)
        assert (response.status_code, RAN) == (200, ["view"])

    @pytest.mark.parametrize("method", METHODS)
    def test_with_any_method(self, method):
        user = account()
        client, _ = carrying("cookie", user)
        assert send(client, "/api/write", user.pk, method).status_code == 200

    @pytest.mark.parametrize("path", ["/api/with-session", "/api/plain", "/docs/plain"])
    def test_a_django_session(self, path):
        user = account()
        client, _ = carrying("session", user)
        assert send(client, path, user.pk, HTTP_X_CSRFTOKEN="x").status_code == 200

    def test_a_guest_is_an_account(self):
        user = guest()
        client, _ = carrying("cookie", user)
        assert send(client, "/api/write", user.pk).status_code == 200

    def test_first_contact_creates_the_copy(self):
        data = stranger()
        client, _ = carrying("cookie", data)
        assert send(client, "/api/write", data["user_id"]).status_code == 200
        assert User.objects.filter(pk=data["user_id"]).exists()


class TestAnotherAccount:
    @pytest.mark.parametrize("how", ["cookie", "bearer", "session"])
    @pytest.mark.parametrize("path", TOKEN_VIEWS + OUTSIDE_DRF)
    def test_is_refused(self, how, path):
        mine, other = account(), account()
        client, extra = carrying(how, other)
        before = rows()
        assert_refused(send(client, path, mine.pk, **extra), before)

    @pytest.mark.parametrize("method", METHODS)
    def test_with_any_method(self, method):
        mine, other = account(), account()
        client, _ = carrying("cookie", other)
        before = rows()
        assert_refused(send(client, "/api/write", mine.pk, method), before)

    @pytest.mark.parametrize("made, named", [(guest, account), (account, guest), (guest, guest)])
    def test_guest_and_account(self, made, named):
        client, _ = carrying("cookie", made())
        named = named()
        before = rows()
        assert_refused(send(client, "/api/open", named.pk), before)

    def test_neither_permission_nor_throttle_runs(self):
        mine, other = account(), account()
        client, _ = carrying("cookie", other)
        before = rows()
        assert_refused(send(client, "/api/spied", mine.pk), before)
        assert send(client, "/api/spied", other.pk).status_code == 200
        assert RAN == ["permission", "throttle", "view"]

    def test_a_token_cookie_beside_a_bearer_wins_as_before(self):
        mine, other = account(), account()
        client, _ = carrying("cookie", other)
        before = rows()
        bearer = {"HTTP_AUTHORIZATION": f"Bearer {tokens(mine)[0]}"}
        assert_refused(send(client, "/api/write", mine.pk, **bearer), before)

    def test_the_refresh_token_of_another_account(self):
        """The access token would be exchanged from it."""
        mine, other = account(), account()
        client = Client()
        client.cookies["stapel_jwt"] = tokens(mine)[0]
        client.cookies["stapel_refresh_jwt"] = tokens(other)[1]
        before = rows()
        with override_settings(JWT_REFRESH_ALLOWED=True), patch.object(
            type(jwt_provider), "refresh_access_token"
        ) as exchange:
            assert_refused(send(client, "/api/write", mine.pk), before)
        exchange.assert_not_called()


class TestTheCopyIsNotWritten:
    @pytest.mark.parametrize("middleware", [STACK, WITHOUT_JWT_MIDDLEWARE])
    @pytest.mark.parametrize("how", ["cookie", "bearer"])
    def test_first_contact(self, middleware, how):
        mine, data = account(), stranger()
        client, extra = carrying(how, data)
        before = rows()
        with override_settings(MIDDLEWARE=middleware):
            assert_refused(send(client, "/api/open", mine.pk, **extra), before)
            assert send(client, "/api/open", **extra).status_code == 200
        assert User.objects.filter(pk=data["user_id"]).exists()

    @pytest.mark.parametrize("middleware", [STACK, WITHOUT_JWT_MIDDLEWARE])
    def test_changed_claims(self, middleware):
        mine, other = account(), account()
        data = {**serialize_user_to_jwt_data(other), "email": "new@example.com"}
        client, _ = carrying("cookie", data)
        before = rows()
        with override_settings(MIDDLEWARE=middleware):
            assert_refused(send(client, "/api/open", mine.pk), before)
            assert send(client, "/api/open").status_code == 200
        other.refresh_from_db()
        assert other.email == "new@example.com"

    @pytest.mark.parametrize("path", ["/api/open", "/api/plain"])
    def test_no_query_no_session_no_store(self, path):
        mine, other = account(), account()
        client, _ = carrying("cookie", other)
        with CaptureQueriesContext(connection, ) as queries, patch.object(
            type(jwt_provider), "validate_token"
        ) as validate:
            response = send(client, path, mine.pk)
        assert (response.status_code, len(queries)) == (409, 0)
        validate.assert_not_called()
        assert "sessionid" not in response.cookies


class TestNobody:
    @pytest.mark.parametrize("path", TOKEN_VIEWS + OUTSIDE_DRF)
    def test_no_credential(self, path):
        user = account()
        before = rows()
        assert_refused(send(Client(), path, user.pk), before)

    @pytest.mark.parametrize("path", TOKEN_VIEWS + OUTSIDE_DRF)
    def test_an_expired_token(self, path):
        user = account()
        client = Client()
        client.cookies["stapel_jwt"] = expired(user)
        before = rows()
        assert_refused(send(client, path, user.pk), before)

    @pytest.mark.parametrize("value", ["garbage", "a.b.c"])
    def test_an_unreadable_token(self, value):
        user = account()
        client = Client()
        client.cookies["stapel_jwt"] = value
        before = rows()
        assert_refused(send(client, "/api/open", user.pk), before)

    def test_an_unsigned_token(self):
        user = account()
        client = Client()
        client.cookies["stapel_jwt"] = pyjwt.encode(
            {**serialize_user_to_jwt_data(user), "token_type": "access"},
            "another-key-of-thirty-two-bytes-or-more", algorithm="HS256")
        before = rows()
        assert_refused(send(client, "/api/open", user.pk), before)

    @pytest.mark.parametrize("path", ["/api/open", "/api/plain", "/docs/plain"])
    @pytest.mark.parametrize("end", [
        lambda user, token: blacklist_user(str(user.pk)),
        lambda user, token: deactivate_user(str(user.pk)),
        lambda user, token: jwt_provider.blacklist_token(token),
    ], ids=["banned", "deactivated", "revoked"])
    def test_a_refused_token(self, path, end):
        user = account()
        client = Client()
        token = client.cookies["stapel_jwt"] = tokens(user)[0]
        end(user, token)
        before = rows()
        with override_settings(JWT_REFRESH_ALLOWED=True):  # may manage cookies
            response = send(client, path, user.pk)
        assert_refused(response, before)
        assert not response.cookies

    @pytest.mark.parametrize("path", ["/api/write", "/api/open"])
    def test_a_session_the_view_does_not_read(self, path):
        """The access cookie is gone, the Django session is not: the view
        would see nobody."""
        user = account()
        client, _ = carrying("session", user)
        before = rows()
        assert_refused(send(client, path, user.pk), before)

    @pytest.mark.parametrize("key", ["service-key", "wrong"])
    @pytest.mark.parametrize("path", ["/api/open", "/api/plain"])
    def test_a_service_key_names_no_account(self, path, key):
        user = account()
        before = rows()
        assert_refused(send(Client(), path, user.pk, HTTP_X_API_KEY=key), before)

    def test_a_service_key_beside_a_token(self):
        user = account()
        client, _ = carrying("cookie", user)
        assert send(client, "/api/open", user.pk, HTTP_X_API_KEY="service-key").status_code == 200


class TestOneAnswer:
    def answers(self, path):
        mine, other = account(), account()
        dead = Client()
        dead.cookies["stapel_jwt"] = expired(mine)
        clients = [
            Client(), carrying("cookie", other)[0], carrying("cookie", guest())[0],
            carrying("session", other)[0], carrying("session", mine)[0], dead,
        ]
        return [send(client, path, mine.pk) for client in clients]

    def test_the_same_bytes_and_type(self):
        answers = self.answers("/api/open")
        assert {r.status_code for r in answers} == {409}
        assert len({(r.content, r["Content-Type"]) for r in answers}) == 1
        assert not any(r.cookies for r in answers)

    def test_it_names_nobody(self):
        mine, other = account(), account()
        client, _ = carrying("cookie", other)
        text = send(client, "/api/open", mine.pk).content.decode()
        for user in (mine, other):
            assert str(user.pk) not in text and user.email not in text


class TestTheValue:
    @pytest.mark.parametrize("path", ["/api/write", "/api/open", "/api/plain", "/docs/plain"])
    @pytest.mark.parametrize("value", [
        "", " ", "me", "null", "1", "a,b", "\u00e9", "x" * 300,
        str(uuid.UUID(int=1)).replace("-", ""),
        "{%s}" % uuid.UUID(int=1),
        str(uuid.UUID(int=0xABCDEF)).upper(),
        f"{uuid.UUID(int=1)}, {uuid.UUID(int=1)}",
    ])
    def test_not_an_account_id(self, path, value):
        client, _ = carrying("cookie", account())
        before = rows()
        assert_refused(
            send(client, path, value), before, 400, ERR_400_EXPECTED_ACCOUNT_INVALID)

    @pytest.mark.parametrize("value, ok", [
        ("42", True), ("042", False), ("+42", False), ("4_2", False), ("9" * 200, True),
    ])
    def test_an_integer_key(self, value, ok):
        from django.contrib.auth.models import User as IntegerUser

        with patch("django.contrib.auth.get_user_model", return_value=IntegerUser):
            if ok:
                assert rule.parse_expected_account(value) == value
            else:
                with pytest.raises(rule.ExpectedAccountRefused):
                    rule.parse_expected_account(value)

    def test_it_is_what_the_token_and_the_profile_say(self):
        from stapel_core.django.users.presenters import UserProfilePresenter

        user = account()
        claims = pyjwt.decode(tokens(user)[0], options={"verify_signature": False})
        assert claims["user_id"] == str(UserProfilePresenter.present(user).id) == str(user.pk)
        assert rule.parse_expected_account(claims["user_id"]) == claims["user_id"]


class TestRefresh:
    """The issuer, where an expired access token is exchanged in passing."""

    @pytest.fixture(autouse=True)
    def issuer(self, service):
        with serving(
            ROOT_URLCONF="tests.expected_account_urls", MIDDLEWARE=STACK,
            JWT_REFRESH_ALLOWED=True, JWT_CREATE_USERS_FROM_TOKEN=False,
        ):
            yield

    def client(self, user):
        client = Client()
        client.cookies["stapel_jwt"] = expired(user)
        client.cookies["stapel_refresh_jwt"] = tokens(user)[1]
        return client

    def test_the_same_account(self):
        user = account()
        response = send(self.client(user), "/api/plain", user.pk)
        assert response.json() == {"user": str(user.pk)}
        assert "stapel_jwt" in response.cookies

    def test_another_account_is_not_exchanged(self):
        mine, other = account(), account()
        with patch.object(type(jwt_provider), "refresh_access_token") as exchange:
            response = send(self.client(other), "/api/plain", mine.pk)
        assert (response.status_code, RAN) == (409, [])
        exchange.assert_not_called()
        assert not response.cookies

    def test_a_token_view_is_served_on_the_next_request(self):
        """The view reads the presented cookie, which had expired; the answer
        carries the new one, as it does without the header."""
        user = account()
        client = self.client(user)
        assert send(client, "/api/open", user.pk).status_code == 409
        assert RAN == []
        assert send(client, "/api/open", user.pk).json() == {"user": str(user.pk)}


class TestSessionAuthAdmin:
    """STAPEL_ADMIN["SESSION_AUTH"]: the admin runs on its own session and a
    token beside it names nobody there."""

    @pytest.fixture(autouse=True)
    def separate(self, service):
        with override_settings(STAPEL_ADMIN={"SESSION_AUTH": True}):
            yield

    def browser(self, session, token):
        client, _ = carrying("session", session)
        client.cookies["stapel_jwt"] = tokens(token)[0]
        return client

    def test_the_admin_path_goes_by_the_session(self):
        staff, resident = account(is_staff=True), account()
        client = self.browser(staff, resident)
        before = rows()
        assert_refused(send(client, "/admin/plain", resident.pk), before)
        assert send(client, "/admin/plain", staff.pk).status_code == 200

    def test_every_other_path_goes_by_the_token(self):
        staff, resident = account(is_staff=True), account()
        client = self.browser(staff, resident)
        before = rows()
        assert_refused(send(client, "/api/write", staff.pk), before)
        assert send(client, "/api/write", resident.pk).json() == {"user": str(resident.pk)}


class TestDelegatedToken:
    @pytest.fixture(autouse=True)
    def accepting(self, service):
        with override_settings(STAPEL_DELEGATION={
            "ACCEPT": True, "SCOPES": {"r": {"paths": [r"/api/(write|open)"]}},
        }):
            yield

    def bearer(self, user, scheme="Bearer"):
        token = jwt_provider.create_delegated_token(
            user, scope="r", actor="app", session_id="s")
        return {"HTTP_AUTHORIZATION": f"{scheme} {token}"}

    @pytest.mark.parametrize("scheme", ["Bearer", "bearer"])
    def test_the_same_account(self, scheme):
        user = account()
        response = send(Client(), "/api/write", user.pk, "get", **self.bearer(user, scheme))
        assert response.json() == {"user": str(user.pk)}

    @pytest.mark.parametrize("scheme", ["Bearer", "bearer"])
    def test_another_account(self, scheme):
        mine, other = account(), account()
        before = rows()
        assert_refused(
            send(Client(), "/api/open", mine.pk, "get", **self.bearer(other, scheme)), before)

    @pytest.mark.parametrize("middleware", [STACK, WITHOUT_JWT_MIDDLEWARE])
    def test_a_service_that_does_not_accept_it(self, middleware):
        user = account()
        extra = self.bearer(user)
        before = rows()
        with override_settings(STAPEL_DELEGATION={}, MIDDLEWARE=middleware):
            assert_refused(send(Client(), "/api/open", user.pk, "get", **extra), before)

    def test_out_of_scope_stays_403(self):
        user = account()
        response = send(Client(), "/api/open", user.pk, "post", **self.bearer(user))
        assert (response.status_code, RAN) == (403, [])


class TestWithoutTheMiddleware:
    """A host that installs only the DRF class: its token views are covered."""

    @pytest.fixture(autouse=True)
    def drf_only(self, service):
        with override_settings(MIDDLEWARE=WITHOUT_JWT_MIDDLEWARE):
            yield

    def test_every_row(self):
        mine, other = account(), account()
        client, _ = carrying("cookie", other)
        assert send(client, "/api/open", other.pk).status_code == 200
        RAN.clear()
        before = rows()
        assert_refused(send(client, "/api/open", mine.pk), before)
        assert_refused(send(Client(), "/api/open", mine.pk), before)
        assert_refused(
            send(client, "/api/open", "me"), before, 400, ERR_400_EXPECTED_ACCOUNT_INVALID)

    def test_the_capability_is_not_claimed(self):
        assert rule.expected_account_enforced() is False


class TestCapability:
    def flag(self):
        body = Client().get("/svc/api/version/").json()
        return body["capabilities"][rule.EXPECTED_ACCOUNT_CAPABILITY]

    def test_it_says_the_middleware_is_there(self):
        assert self.flag() is True
        with override_settings(MIDDLEWARE=WITHOUT_JWT_MIDDLEWARE):
            assert self.flag() is False

    def test_a_subclass_counts(self):
        with override_settings(MIDDLEWARE=[f"{__name__}.HostMiddleware", "no.such.Thing"]):
            assert rule.expected_account_enforced() is True


from stapel_core.django.jwt.middleware import JWTAuthMiddleware  # noqa: E402


class HostMiddleware(JWTAuthMiddleware):
    pass


class TestCors:
    def shared_settings(self):
        """The shipped settings module, which cannot be imported next to
        configured settings (it reads the environment): its value is read in
        a fresh interpreter."""
        import json
        import subprocess
        import sys

        out = subprocess.run(
            [sys.executable, "-c",
             "import os; os.environ['DJANGO_SETTINGS_MODULE']='stapel_core.django.settings'\n"
             "from django.conf import settings; import json\n"
             "print(json.dumps(list(settings.CORS_ALLOW_HEADERS)))"],
            capture_output=True, text=True, check=True, cwd="/",
        )
        return json.loads(out.stdout.splitlines()[-1])

    def preflight(self):
        return Client().options(
            "/api/write", HTTP_ORIGIN="https://app.example.com",
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS=rule.EXPECTED_ACCOUNT_HEADER.lower(),
        )["Access-Control-Allow-Headers"]

    def test_the_shipped_list_allows_the_header(self):
        from corsheaders.defaults import default_headers

        allowed = self.shared_settings()
        assert set(default_headers) < set(allowed)
        with override_settings(CORS_ALLOW_HEADERS=allowed):
            assert rule.EXPECTED_ACCOUNT_HEADER.lower() in self.preflight()

    def test_the_package_default_does_not(self):
        assert rule.EXPECTED_ACCOUNT_HEADER.lower() not in self.preflight()

    def test_a_refusal_is_readable_cross_origin(self):
        response = send(
            Client(), "/api/write", uuid.uuid4(), HTTP_ORIGIN="https://app.example.com")
        assert response.status_code == 409
        assert response["Access-Control-Allow-Origin"] == "https://app.example.com"


class TestSchema:
    def test_operations_are_described_as_before(self):
        from django.urls import path
        from drf_spectacular.generators import SchemaGenerator

        from stapel_core.django.openapi.contract import contract_profile
        from stapel_core.django.openapi.schemas import PermissionAwareAutoSchema
        from tests.expected_account_urls import Write

        view = type("Described", (Write,), {"schema": PermissionAwareAutoSchema()})
        with contract_profile(2):
            schema = SchemaGenerator(
                patterns=[path("write", view.as_view())]).get_schema(public=True)
        text = str(schema)
        assert ERR_409_ACCOUNT_MISMATCH not in text
        assert ERR_400_EXPECTED_ACCOUNT_INVALID not in text


# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------

ORIGIN = "https://app.example.com"


def handshake(token=None, *, header=None, query=None, how="cookie", refresh=None,
              origin=ORIGIN):
    """The close code of a handshake, or the id it was accepted as."""
    from stapel_core.django.jwt.channels import JWTAuthMiddlewareStack

    headers = [(b"origin", origin.encode())]
    if how == "cookie":
        cookies = {"stapel_jwt": token, "stapel_refresh_jwt": refresh}
        pairs = "; ".join(f"{k}={v}" for k, v in cookies.items() if v)
        headers.append((b"cookie", pairs.encode()))
    elif token:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    if header is not None:
        headers.append((b"x-stapel-expected-account", str(header).encode()))
    seen, sent = [], []

    async def inner(scope, receive, send_):
        seen.append(str(scope["user"].pk))

    async def receive():
        return {"type": "websocket.connect"}

    async def send_(message):
        sent.append(message)

    scope = {"type": "websocket", "headers": headers,
             "query_string": (query or "").encode()}
    async_to_sync(JWTAuthMiddlewareStack(inner, allowed_origins=[ORIGIN]))(
        scope, receive, send_)
    return seen[0] if seen else sent[0]["code"]


class TestWebSocket:
    @pytest.mark.parametrize("how", ["cookie", "header"])
    @pytest.mark.parametrize("form", ["header", "query"])
    def test_the_same_and_another(self, how, form):
        mine, other = account(), account()

        def named(user):
            return {"header": user.pk} if form == "header" else {
                "query": f"expected_account={user.pk}"}

        token = tokens(mine)[0]
        before = rows()
        assert handshake(token, how=how) == str(mine.pk)
        assert handshake(token, how=how, **named(mine)) == str(mine.pk)
        assert handshake(token, how=how, **named(other)) == 4409
        assert rows() == before

    def test_nobody(self):
        user = account()
        assert handshake(None) == 4401
        assert handshake(None, header=user.pk) == 4409
        assert handshake(expired(user)) == 4401
        assert handshake(expired(user), header=user.pk) == 4409
        token = tokens(user)[0]
        blacklist_user(str(user.pk))
        assert handshake(token, header=user.pk) == 4409

    @pytest.mark.parametrize("given", [
        {"header": ""}, {"header": "me"}, {"query": "expected_account="},
        {"query": "expected_account=%20"},
        {"query": f"expected_account={uuid.UUID(int=1)}&expected_account={uuid.UUID(int=2)}"},
        {"query": f"expected_account={uuid.UUID(int=1)}", "header": uuid.UUID(int=2)},
    ])
    def test_not_an_account_id(self, given):
        assert handshake(tokens(account())[0], **given) == 4400

    def test_the_origin_is_judged_first(self):
        user = account()
        token = tokens(user)[0]
        elsewhere = "https://elsewhere.example.net"
        assert handshake(token, header="me", origin=elsewhere) == 4403

    def test_the_copy_is_not_created(self):
        mine, data = account(), stranger()
        before = rows()
        assert handshake(tokens(data)[0], header=mine.pk) == 4409
        assert rows() == before
        assert handshake(tokens(data)[0], header=data["user_id"]) == data["user_id"]

    def test_another_accounts_refresh_token_is_not_exchanged(self):
        mine, other = account(), account()
        with override_settings(JWT_REFRESH_ALLOWED=True):
            assert handshake(None, refresh=tokens(other)[1], header=mine.pk) == 4409
            assert handshake(None, refresh=tokens(mine)[1], header=mine.pk) == str(mine.pk)
