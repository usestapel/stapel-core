"""Validated access-token claims carry ``exp`` and ``iat``.

A WebSocket consumer cannot see the token again after the handshake; what it
has is ``scope["stapel_claims"]``, the dict ``jwt_provider.validate_token``
returned. A consumer that closes the socket when ``stapel_claims["exp"]``
passes never closed it, because the claims had ``exp`` stripped. The keys are
added as the integers the verified payload carries; nothing else changes, and
a token minted from these claims gets its own ``exp``/``iat``.
"""
import asyncio
import time
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from stapel_core.django.jwt import channels as ch


@pytest.fixture
def provider():
    from stapel_core.django.jwt.provider import jwt_provider

    jwt_provider.reset()
    yield jwt_provider
    jwt_provider.reset()


def _claims():
    return {"user_id": str(uuid.uuid4()), "email": "ws@example.com",
            "username": "ws_user", "is_staff": False}


def _payload(provider, token):
    return provider.handler.decode_token(token, verify=False)


def test_validate_token_returns_exp_and_iat_as_in_the_payload(provider):
    access, _ = provider.create_tokens_from_data(_claims())
    payload = _payload(provider, access)

    claims = provider.validate_token(access)

    assert claims is not None
    assert claims["exp"] == payload["exp"]
    assert claims["iat"] == payload["iat"]
    assert isinstance(claims["exp"], int) and isinstance(claims["iat"], int)
    assert claims["exp"] > time.time()
    for key in ("user_id", "email", "username", "is_staff"):
        assert claims[key] == _claims()[key] or key == "user_id"
    assert "jti" not in claims and "token_type" not in claims


def test_the_socket_scope_carries_exp(provider):
    access, _ = provider.create_tokens_from_data(_claims())
    payload = _payload(provider, access)
    inner_scope = {}

    async def inner(scope, receive, send):
        inner_scope.update(scope)

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        pass

    scope = {"type": "websocket", "query_string": b"",
             "headers": [(b"authorization", f"Bearer {access}".encode())]}
    with patch(
        "stapel_core.django.jwt.utils.get_or_create_user_from_jwt",
        lambda claims: SimpleNamespace(pk=claims["user_id"], is_authenticated=True),
    ):
        asyncio.run(ch.JWTAuthMiddleware(inner)(scope, receive, send))

    assert inner_scope["stapel_claims"]["exp"] == payload["exp"]
    assert inner_scope["stapel_claims"]["iat"] == payload["iat"]


def test_a_token_minted_from_validated_claims_gets_its_own_expiry(provider):
    """Nothing in core re-mints from these claims today; if something does,
    the old ``exp`` must not carry over."""
    access, _ = provider.create_tokens_from_data(_claims())
    claims = provider.validate_token(access)
    stale = dict(claims, exp=int(time.time()) - 3600, iat=int(time.time()) - 7200)

    fresh, _ = provider.create_tokens_from_data(stale)
    payload = _payload(provider, fresh)

    assert payload["exp"] > time.time()
    assert payload["iat"] >= stale["iat"] + 7000
    assert provider.validate_token(fresh) is not None


def _expired(scope, now):
    """What a socket consumer's heartbeat does with the handshake claims."""
    exp = (scope.get("stapel_claims") or {}).get("exp")
    return exp is not None and float(exp) <= now


def test_a_socket_admitted_with_a_token_sees_it_expire(provider):
    access, _ = provider.create_tokens_from_data(_claims())
    inner_scope = {}

    async def inner(scope, receive, send):
        inner_scope.update(scope)

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        pass

    scope = {"type": "websocket", "query_string": b"",
             "headers": [(b"authorization", f"Bearer {access}".encode())]}
    with patch(
        "stapel_core.django.jwt.utils.get_or_create_user_from_jwt",
        lambda claims: SimpleNamespace(pk=claims["user_id"], is_authenticated=True),
    ):
        asyncio.run(ch.JWTAuthMiddleware(inner)(scope, receive, send))

    exp = inner_scope["stapel_claims"]["exp"]
    assert _expired(inner_scope, time.time()) is False
    assert _expired(inner_scope, exp + 1) is True
