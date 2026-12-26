"""The close codes of a named account, as a WebSocket client receives them.

A real client against a real ASGI server in this process: a server answers a
close sent before accept with HTTP 403, and then the code reaches nobody. Only
a client with a token this fleet signed is accepted to be told the code.
"""
from __future__ import annotations

import asyncio
import contextlib
import socket
import uuid

import pytest

pytest.importorskip("channels")

import uvicorn  # noqa: E402
from websockets.asyncio.client import connect  # noqa: E402
from websockets.exceptions import ConnectionClosed, InvalidStatus  # noqa: E402

from stapel_core.django.jwt.channels import JWTAuthMiddleware  # noqa: E402
from stapel_core.django.jwt.provider import jwt_provider  # noqa: E402

MINE, OTHER = str(uuid.uuid4()), str(uuid.uuid4())
#: Only a hang guard, far above any busy machine.
PATIENT = 60


async def _consumer(scope, receive, send):
    raise AssertionError("a refused handshake reached the consumer")


@contextlib.asynccontextmanager
async def serving(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", lifespan="off"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield f"ws://127.0.0.1:{sock.getsockname()[1]}/ws/"
    finally:
        server.should_exit = True
        await task


def outcome(query="", **options):
    """``(close code, chosen subprotocol)``, or ``(HTTP status, None)``."""

    async def run():
        async with serving(JWTAuthMiddleware(_consumer)) as url:
            try:
                async with connect(url + query, open_timeout=PATIENT, **options) as ws:
                    with pytest.raises(ConnectionClosed):
                        await asyncio.wait_for(ws.recv(), PATIENT)
                    return ws.protocol.close_code, ws.subprotocol
            except InvalidStatus as refused:
                return refused.response.status_code, None

    return asyncio.run(run())


def _token_of(user_id):
    return jwt_provider.create_tokens_from_data(
        {"user_id": user_id, "is_staff": False, "is_superuser": False, "is_active": True}
    )[0]


@pytest.fixture
def token():
    return _token_of(MINE)


def test_another_account_is_told_4409(token):
    bearer = {"Authorization": f"Bearer {token}"}
    assert outcome(f"?expected_account={OTHER}", additional_headers=bearer) == (4409, None)
    named = {**bearer, "X-Stapel-Expected-Account": OTHER}
    assert outcome(additional_headers=named) == (4409, None)


def signed(user_id, key, **claims):
    import jwt

    return jwt.encode(
        {**jwt.decode(_token_of(MINE), options={"verify_signature": False}),
         "user_id": user_id, **claims},
        key, algorithm="HS256",
    )


def test_an_expired_token_of_another_account_is_told_4409(token):
    expired = signed(MINE, jwt_provider.config.get_signing_key(), exp=1)
    bearer = {"Authorization": f"Bearer {expired}"}
    assert outcome(f"?expected_account={OTHER}", additional_headers=bearer) == (4409, None)


def unverified():
    """Peers that present nothing this fleet signed."""
    forged = signed(OTHER, "not-the-key-of-this-fleet-at-all")
    return [None, "garbage", forged]


@pytest.mark.parametrize("shape", [0, 1, 2], ids=["nothing", "garbage", "forged"])
@pytest.mark.parametrize("named", [OTHER, "not-an-id"], ids=["account", "malformed"])
def test_a_peer_without_a_genuine_token_never_reaches_accept(shape, named):
    credential = unverified()[shape]
    sent = {"Authorization": f"Bearer {credential}"} if credential else {}
    assert outcome(f"?expected_account={named}", additional_headers=sent) == (403, None)


def test_unverified_peers_hold_no_connection():
    """100 raw peers that never answer anything are each refused before accept,
    so none is left for the server to wait for in a close handshake."""
    sent_by_server = []
    middleware = JWTAuthMiddleware(_consumer)

    async def app(scope, receive, send):
        async def record(message):
            sent_by_server.append(message["type"])
            await send(message)

        await middleware(scope, receive, record)

    async def peer(port, credential, named):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        header = f"Authorization: Bearer {credential}\r\n" if credential else ""
        writer.write((
            f"GET /ws/?expected_account={named} HTTP/1.1\r\nHost: x\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
            f"Sec-WebSocket-Version: 13\r\n{header}\r\n"
        ).encode())
        answer = await reader.read()  # until the server closes
        writer.close()
        return answer.split(b"\r\n", 1)[0]

    async def run():
        async with serving(app) as url:
            port = int(url.split(":")[2].split("/")[0])
            shapes = [(c, n) for c in unverified() for n in (OTHER, "x")]
            peers = [peer(port, *shapes[i % len(shapes)]) for i in range(100)]
            return await asyncio.wait_for(asyncio.gather(*peers), PATIENT)

    assert {line.split(b" ")[1] for line in asyncio.run(run())} == {b"403"}
    assert sent_by_server == ["websocket.close"] * 100


@pytest.mark.parametrize("value", ["", "not-an-id", f"{MINE}&expected_account={OTHER}"])
def test_a_value_that_is_not_an_account_is_told_4400(token, value):
    bearer = {"Authorization": f"Bearer {token}"}
    assert outcome(f"?expected_account={value}", additional_headers=bearer) == (4400, None)


def test_the_offered_scheme_is_answered_and_the_token_never_is(token):
    """A browser drops the connection, code included, when it offered
    subprotocols and none was chosen."""
    query = f"?expected_account={OTHER}"
    assert outcome(query, subprotocols=["bearer", token]) == (4409, "bearer")
    assert outcome(query, subprotocols=[f"bearer.{token}"]) == (4409, None)


def test_other_refusals_are_still_made_before_accept():
    assert outcome() == (403, None)
