"""The close codes of a named account, as a WebSocket client receives them.

A real client against a real ASGI server in this process: a server answers a
close sent before accept with HTTP 403, and then the code reaches nobody.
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
                async with connect(url + query, open_timeout=5, **options) as ws:
                    with pytest.raises(ConnectionClosed):
                        await asyncio.wait_for(ws.recv(), 5)
                    return ws.protocol.close_code, ws.subprotocol
            except InvalidStatus as refused:
                return refused.response.status_code, None

    return asyncio.run(run())


@pytest.fixture
def token():
    return jwt_provider.create_tokens_from_data(
        {"user_id": MINE, "is_staff": False, "is_superuser": False, "is_active": True}
    )[0]


def test_another_account_is_told_4409(token):
    bearer = {"Authorization": f"Bearer {token}"}
    assert outcome(f"?expected_account={OTHER}", additional_headers=bearer) == (4409, None)
    named = {**bearer, "X-Stapel-Expected-Account": OTHER}
    assert outcome(additional_headers=named) == (4409, None)


def test_no_credential_is_told_4409():
    assert outcome(f"?expected_account={OTHER}") == (4409, None)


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
