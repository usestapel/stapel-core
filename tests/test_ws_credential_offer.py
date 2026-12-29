"""Which credential a WebSocket handshake is answered on, shape by shape.

A handshake that offers a credential of its own is answered on that credential
alone: it is read, or the handshake closes 4401. The cookie is read only when
nothing else is offered. Every row runs against every cookie and every origin
below, and the table states both the 0.109.4 outcome (``before``) and the
current one (``now``), so the cells that differ are the ones listed here.

Tokens are real and signed; only the two user lookups are replaced.
"""
from __future__ import annotations

import asyncio
import contextlib
import itertools
import socket
import uuid

import pytest
from django.test import override_settings

pytest.importorskip("channels")

import jwt as pyjwt  # noqa: E402

from stapel_core.django.jwt import channels as ch  # noqa: E402
from stapel_core.django.jwt import utils as jwt_utils  # noqa: E402
from stapel_core.django.jwt.provider import jwt_provider  # noqa: E402

A, B = str(uuid.uuid4()), str(uuid.uuid4())
LISTED = "https://app.example.com"
ORIGINS = {
    "none": None,
    "not listed": "https://other.example.net",
    "listed": LISTED,
    "CSRF_TRUSTED_ORIGINS only": "https://csrf-only.example.com",
    "ALLOWED_HOSTS only": "https://api.example.com",
}
SETTINGS = dict(
    STAPEL_WS_ALLOWED_ORIGINS=[LISTED],
    CSRF_TRUSTED_ORIGINS=["https://csrf-only.example.com"],
    ALLOWED_HOSTS=["api.example.com"],
    JWT_REFRESH_ALLOWED=False,
    STAPEL_WS_ALLOW_QUERY_TOKEN=True,
)


def _tokens(user_id):
    return jwt_provider.create_tokens_from_data(
        {"user_id": user_id, "is_staff": False, "is_superuser": False, "is_active": True}
    )


def _expired(token):
    claims = pyjwt.decode(token, options={"verify_signature": False})
    return pyjwt.encode(
        {**claims, "iat": 1, "exp": 2},
        jwt_provider.config.get_signing_key(), algorithm="HS256",
    )


@pytest.fixture
def world(monkeypatch):
    """The tokens, the cookies made of them, and users that need no table."""
    from django.contrib.auth import get_user_model

    User = get_user_model()

    def user(user_id):
        return User(pk=uuid.UUID(str(user_id)), username=str(user_id), is_active=True)

    monkeypatch.setattr(
        jwt_utils, "get_or_create_user_from_jwt", lambda claims: user(claims["user_id"])
    )
    monkeypatch.setattr(
        jwt_utils, "load_user_by_uid",
        lambda user_id: {"user_id": str(user_id), "is_active": True},
    )
    (access_a, _), (access_b, refresh_b) = _tokens(A), _tokens(B)
    return {
        "bearers": {"valid": access_a, "expired": _expired(access_a), "garbage": "garbage"},
        "cookies": {
            "no cookie": None,
            "access A": f"stapel_jwt={access_a}",
            "access B": f"stapel_jwt={access_b}",
            "expired access A": f"stapel_jwt={_expired(access_a)}",
            "garbage access": "stapel_jwt=garbage",
            "access B + refresh B": f"stapel_jwt={access_b}; stapel_refresh_jwt={refresh_b}",
            "expired access B + refresh B":
                f"stapel_jwt={_expired(access_b)}; stapel_refresh_jwt={refresh_b}",
            "refresh B only": f"stapel_refresh_jwt={refresh_b}",
        },
    }


# ---------------------------------------------------------------------------
# The rows. "{t}" is the bearer of the row.
# ---------------------------------------------------------------------------

def header(value):
    return {"headers": [("authorization", value)]}


def offer(*protocols):
    return {"subprotocols": protocols}


def query(value):
    return {"query": value}


#: Read as a credential, before and now: A when valid, 4401 otherwise.
READ = {
    "header": (header("Bearer {t}"), "header"),
    "header, lowercase scheme": (header("bearer {t}"), "header"),
    "subprotocol pair": (offer("bearer", "{t}"), "subprotocol"),
    "subprotocol pair after another protocol": (offer("chat", "bearer", "{t}"), "subprotocol"),
    "subprotocol pair before another protocol": (offer("bearer", "{t}", "chat"), "subprotocol"),
    "subprotocol pair, authorization": (offer("authorization", "{t}"), "subprotocol"),
    "subprotocol pair, access_token": (offer("access_token", "{t}"), "subprotocol"),
    "subprotocol pair, jwt": (offer("jwt", "{t}"), "subprotocol"),
    "subprotocol pair, token": (offer("token", "{t}"), "subprotocol"),
    "subprotocol pair, raw header":
        ({"headers": [("sec-websocket-protocol", "bearer, {t}")]}, "subprotocol"),
    "subprotocol dotted": (offer("bearer.{t}"), "subprotocol"),
    "query": (query("token={t}"), "query"),
    # An offer that cannot be read does not hide a readable one.
    "other header scheme + subprotocol pair":
        ({**header("Basic dTpw"), **offer("bearer", "{t}")}, "subprotocol"),
    "scheme without a token + query": ({**offer("bearer"), **query("token={t}")}, "query"),
}

#: Not a credential, before and now: the cookie answers.
NOT_OFFERED = {
    "nothing": {},
    "header, Basic scheme": header("Basic dTpw"),
    "header, Digest scheme": header(
        'Digest username="u", realm="r.example.com", nonce="bm9uY2U=", uri="/ws/", '
        'response="6629fae49393a05397450978507c4ef1"'
    ),
    "header, Negotiate scheme": header("Negotiate YIIJvwYGKwYBBQUCoIIJszCCCa+gDTAL"),
    "header, Token scheme, value not a JWT": header("Token 9944b09199c62bcf"),
    "header, a scheme that starts like Bearer": header("BearerToken abc"),
    "header, empty": header(""),
    "Basic header + application subprotocol": {**header("Basic dTpw"), **offer("graphql-ws")},
    "application subprotocol": offer("graphql-ws"),
    "two application subprotocols": offer("graphql-transport-ws", "graphql-ws"),
    "application subprotocol with dots": offer("v1.chat.example"),
    "application subprotocol, a longer word": offer("bearer-chat", "tokens", "jwt2"),
    "unlisted scheme, value not a JWT": offer("auth", "garbage"),
    "other query parameter": query("room=7"),
    "query, access_token, not a JWT": query("access_token=room42"),
    "query, access_token, dotted, not a JWT": query("access_token=v1.room.42"),
    "other query parameter holding a JWT": query("invite={t}"),
}

#: Offered and not readable. Before: the cookie answered. Now: 4401.
UNREADABLE = {
    "header, Token scheme": header("Token {t}"),
    "header, Token scheme, lowercase": header("token {t}"),
    "header, unlisted scheme holding a JWT": header("Custom key={t}"),
    "Basic header, then Bearer without a token":
        {"headers": [("authorization", "Basic dTpw"), ("authorization", "Bearer")]},
    "Basic header + subprotocol scheme alone": {**header("Basic dTpw"), **offer("bearer")},
    "header, token without a scheme": header("{t}"),
    "header, scheme without a token": header("Bearer"),
    "header, scheme and a space": header("Bearer "),
    "subprotocol scheme alone": offer("bearer"),
    "subprotocol scheme alone, uppercase": offer("BEARER"),
    "subprotocol scheme and an empty value": offer("bearer", ""),
    "subprotocol scheme after the token": offer("{t}", "bearer"),
    "subprotocol scheme after another protocol": offer("graphql-ws", "bearer"),
    "subprotocol scheme alone, authorization": offer("authorization"),
    "subprotocol scheme alone, access_token": offer("access_token"),
    "subprotocol scheme alone, jwt": offer("jwt"),
    "subprotocol scheme alone, token": offer("token"),
    "subprotocol scheme and a dot": offer("bearer."),
    "subprotocol single value, space": offer("bearer {t}"),
    "subprotocol single value, colon": offer("bearer:{t}"),
    "subprotocol single value, equals": offer("bearer={t}"),
    "subprotocol scheme alone, raw header":
        {"headers": [("sec-websocket-protocol", "bearer")]},
    "bare JWT": offer("{t}"),
    "bare JWT beside another protocol": offer("graphql-ws", "{t}"),
    "unlisted scheme pair": offer("auth", "{t}"),
    "unlisted scheme dotted": offer("auth.{t}"),
    "query, empty": query("token="),
    "query, no value": query("token"),
    "query, access_token": query("access_token={t}"),
    "query, access_token, no value": query("access_token"),
    "query, access_token, a JWT after another value":
        query("access_token=room42&access_token={t}"),
    "query, access_token, empty": query("access_token="),
}


# ---------------------------------------------------------------------------
# Expected outcomes
# ---------------------------------------------------------------------------

def by_cookie(cookie, origin, refresh=False):
    """What the cookie alone is answered: the same before and now."""
    if cookie == "no cookie":
        return 4401
    if origin != "listed":
        return 4403
    if cookie == "access A":
        return ("A", "cookie", False)
    if cookie in ("access B", "access B + refresh B"):
        return ("B", "cookie", False)
    if refresh and "refresh B" in cookie:
        return ("B", "cookie", True)
    return 4401


def by_bearer(bearer, source):
    return ("A", source, False) if bearer == "valid" else 4401


# ---------------------------------------------------------------------------
# The handshake
# ---------------------------------------------------------------------------

async def handshake(shape, token="", cookie=None, origin=None):
    """``(user, source, re-minted)`` of an admitted handshake, or the close code."""
    headers = [
        (name.encode(), value.replace("{t}", token).encode())
        for name, value in shape.get("headers", ())
    ]
    if cookie:
        headers.append((b"cookie", cookie.encode()))
    if origin:
        headers.append((b"origin", origin.encode()))
    scope = {
        "type": "websocket",
        "headers": headers,
        "query_string": shape.get("query", "").replace("{t}", token).encode(),
    }
    if "subprotocols" in shape:
        scope["subprotocols"] = [p.replace("{t}", token) for p in shape["subprotocols"]]
    seen, sent = [], []

    async def inner(scope, receive, send):
        name = {A: "A", B: "B"}[str(scope["user"].pk)]
        seen.append((
            name, scope["stapel_auth_source"], "stapel_refreshed_access_token" in scope,
        ))

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message)

    await ch.JWTAuthMiddleware(inner)(scope, receive, send)
    if seen:
        assert sent == []
        return seen[0]
    (refusal,) = sent
    assert refusal["type"] == "websocket.close"
    return refusal["code"]


def outcome(*args):
    return asyncio.run(handshake(*args))


def grid(world, shape, token=""):
    """The outcome in every cell of cookie x origin."""
    async def run():
        return {
            (cookie, origin):
                await handshake(shape, token, world["cookies"][cookie], ORIGINS[origin])
            for cookie, origin in itertools.product(world["cookies"], ORIGINS)
        }

    return asyncio.run(run())


def cookie_grid(world, refresh=False):
    return {
        (cookie, origin): by_cookie(cookie, origin, refresh)
        for cookie, origin in itertools.product(world["cookies"], ORIGINS)
    }


#: The cells whose outcome differs from 0.109.4 for an unreadable offer: every
#: one where a cookie was sent and was not itself answered 4401.
CHANGED_CELLS = {
    (cookie, origin)
    for cookie in (
        "access A", "access B", "expired access A", "garbage access",
        "access B + refresh B", "expired access B + refresh B", "refresh B only",
    )
    for origin in ORIGINS
    if origin != "listed"
} | {("access A", "listed"), ("access B", "listed"), ("access B + refresh B", "listed")}


@pytest.mark.parametrize("refresh", [False, True], ids=["refresh off", "refresh on"])
@pytest.mark.parametrize("bearer", ["valid", "expired", "garbage"])
@pytest.mark.parametrize("name", READ)
def test_a_readable_offer_is_answered_on_itself(world, name, bearer, refresh):
    shape, source = READ[name]
    with override_settings(**{**SETTINGS, "JWT_REFRESH_ALLOWED": refresh}):
        cells = grid(world, shape, world["bearers"][bearer])
    assert cells == dict.fromkeys(cells, by_bearer(bearer, source))


@pytest.mark.parametrize("refresh", [False, True], ids=["refresh off", "refresh on"])
@pytest.mark.parametrize("name", NOT_OFFERED)
def test_without_an_offer_the_cookie_answers(world, name, refresh):
    with override_settings(**{**SETTINGS, "JWT_REFRESH_ALLOWED": refresh}):
        cells = grid(world, NOT_OFFERED[name], world["bearers"]["valid"])
    assert cells == cookie_grid(world, refresh)


@pytest.mark.parametrize("refresh", [False, True], ids=["refresh off", "refresh on"])
@pytest.mark.parametrize("name", UNREADABLE)
def test_an_unreadable_offer_closes_4401(world, name, refresh):
    with override_settings(**{**SETTINGS, "JWT_REFRESH_ALLOWED": refresh}):
        cells = grid(world, UNREADABLE[name], world["bearers"]["valid"])
    assert cells == dict.fromkeys(cells, 4401)
    before = cookie_grid(world, refresh)
    differs = {cell for cell in cells if before[cell] != cells[cell]}
    reminted = {("expired access B + refresh B", "listed"), ("refresh B only", "listed")}
    assert differs == (CHANGED_CELLS | reminted if refresh else CHANGED_CELLS)


@pytest.mark.parametrize("bearer", ["valid", "expired", "garbage"])
@pytest.mark.parametrize("off", [
    {"STAPEL_WS_ALLOW_QUERY_TOKEN": False},
    {"STAPEL_WS_ALLOW_QUERY_TOKEN": None,
     "STAPEL_POSTURE": {"PRESET": "private_space", "OPTIONS": {"door": "invite_only"}}},
], ids=["setting", "posture"])
def test_a_query_token_closes_4401_while_the_channel_is_off(world, off, bearer):
    with override_settings(**{**SETTINGS, **off}):
        cells = grid(world, query("token={t}"), world["bearers"][bearer])
        other = grid(world, query("room=7"))
    assert cells == dict.fromkeys(cells, 4401)
    before = cookie_grid(world)
    assert other == before
    assert {cell for cell in cells if before[cell] != cells[cell]} == CHANGED_CELLS


@pytest.mark.parametrize("first,second", [
    (header("Bearer garbage"), offer("bearer", "{t}")),
    (offer("bearer", "garbage"), query("token={t}")),
], ids=["header, then subprotocol", "subprotocol, then query"])
def test_the_first_readable_offer_decides(world, first, second):
    with override_settings(**SETTINGS):
        cells = grid(world, {**first, **second}, world["bearers"]["valid"])
    assert cells == dict.fromkeys(cells, 4401)


@pytest.mark.parametrize("name", UNREADABLE)
def test_a_named_account_is_answered_as_without_a_credential(world, name):
    """4409, and 4400 for a malformed name: no verifiable credential."""
    shape = UNREADABLE[name]
    rest = [shape["query"]] if shape.get("query") else []
    token, cookie = world["bearers"]["valid"], world["cookies"]["access A"]
    with override_settings(**SETTINGS):
        for named, code in ((A, 4409), (B, 4409), ("not-an-id", 4400)):
            asked = {**shape, "query": "&".join([f"expected_account={named}", *rest])}
            assert outcome(asked, token, cookie, LISTED) == code


def test_the_refusal_is_logged_without_the_value(world, caplog):
    token = world["bearers"]["valid"]
    with caplog.at_level("DEBUG", logger=ch.logger.name), override_settings(
        **{**SETTINGS, "STAPEL_WS_ALLOW_QUERY_TOKEN": False}
    ):
        for shape in (*UNREADABLE.values(), query("token={t}")):
            outcome(shape, token)
    assert "cannot be read" in caplog.text
    assert token not in caplog.text
    assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]


# ---------------------------------------------------------------------------
# Through a real server, as a client sees it
# ---------------------------------------------------------------------------

#: Only a hang guard, far above any busy machine.
PATIENT = 60


@pytest.mark.parametrize("protocols,headers,cookie,expected", [
    (None, {"Authorization": "Bearer {t}"}, False, "A header"),
    (["bearer", "{t}"], {}, True, "A subprotocol"),
    (None, {}, True, "B cookie"),
    (["graphql-ws"], {}, True, "B cookie"),
    (None, {"Authorization": "Basic dTpw"}, True, "B cookie"),
    (["bearer"], {}, True, 403),
    (["{t}", "bearer"], {}, True, 403),
    (["{t}"], {}, True, 403),
    (None, {"Authorization": "Token {t}"}, True, 403),
], ids=["header", "pair", "cookie", "application subprotocol", "Basic scheme",
        "scheme alone",
        "scheme last", "bare JWT", "Token scheme"])
def test_the_answer_a_client_receives(world, protocols, headers, cookie, expected):
    uvicorn = pytest.importorskip("uvicorn")
    from websockets.asyncio.client import connect
    from websockets.exceptions import InvalidStatus

    token = world["bearers"]["valid"]
    sent = {name: value.replace("{t}", token) for name, value in headers.items()}
    if cookie:
        sent.update(Cookie=world["cookies"]["access B"], Origin=LISTED)
    offered = [p.replace("{t}", token) for p in protocols] if protocols else None

    async def consumer(scope, receive, send):
        name = {A: "A", B: "B"}[str(scope["user"].pk)]
        await receive()
        await send({
            "type": "websocket.accept",
            "subprotocol": offered[0] if offered else None,
        })
        await send({"type": "websocket.send", "text": f"{name} {scope['stapel_auth_source']}"})
        await send({"type": "websocket.close", "code": 1000})

    @contextlib.asynccontextmanager
    async def serving():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            server = uvicorn.Server(uvicorn.Config(
                ch.JWTAuthMiddleware(consumer), log_level="critical", lifespan="off",
            ))
            task = asyncio.create_task(server.serve(sockets=[sock]))
            while not server.started:
                await asyncio.sleep(0.01)
            try:
                yield f"ws://127.0.0.1:{sock.getsockname()[1]}/ws/"
            finally:
                server.should_exit = True
                await task

    async def run():
        async with serving() as url:
            try:
                async with connect(
                    url, subprotocols=offered, additional_headers=sent, open_timeout=PATIENT,
                ) as ws:
                    return await asyncio.wait_for(ws.recv(), PATIENT)
            except InvalidStatus as refused:
                return refused.response.status_code

    with override_settings(**SETTINGS):
        assert asyncio.run(run()) == expected
