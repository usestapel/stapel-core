"""Scope boundaries need positive evidence; access records stay with their request.

Ported from the third review's proofs of concept, asserting the fixed
behaviour on every supported Django (5.2 runs ASGI signal receivers in a copy
of the context, so there the view never sees the handler's start):

* W2: a bare ``request_finished`` ends a scope only while a test-client start
  is open on it; a discarded ``HttpResponse.close()`` never widens.
* W3: a scope that admitted a request the test client did not build is pinned:
  a test-client end never ends it.
* W1: a server handler called in-process resets the outer scope (documented).
* L1: an admission outside any request warns once per process.
* R1/R2: what the access records attribute, and to whom.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.handlers.asgi import ASGIHandler
from django.core.handlers.wsgi import WSGIHandler
from django.core.signals import request_finished, request_started
from django.db import close_old_connections
from django.http import HttpResponse
from django.test import AsyncClient, RequestFactory
from django.test.client import AsyncClientHandler, ClientHandler

from stapel_core.bus import get_bus
from stapel_core.django import workspaces as ws
from stapel_core.django.jwt import delegation as dm
from stapel_core.django.jwt.delegation import Delegation, current_delegation
from stapel_core.django.jwt.utils import serialize_user_to_jwt_data

from . import delegation_context_urls as urls
from .test_delegation_context import _json, asgi_get, wsgi_get

URLS = "tests.delegation_context_urls"
SCOPE = "ctx.read"
PATHS = [
    r"/api/ctx", r"/api/inner-close", r"/api/nested", r"/api/stream",
    r"/api/nested-server", r"/api/early-client", r"/api/subdispatch", r"/api/lazy-stream",
]
WS_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
TOPIC = "delegation.access.evidence"
ACCESS_MIDDLEWARE = "stapel_core.django.jwt.delegation.DelegationAccessMiddleware"

pytestmark = [pytest.mark.urls(URLS), pytest.mark.django_db(transaction=True)]


class _Answer:
    """A member whose workspace switched connectors off."""

    status_code = 200
    headers = {"Content-Type": "application/json"}

    def json(self):
        return {"user_id": "u", "role": "member", "connectors_allowed": False}


@pytest.fixture(autouse=True)
def _env(settings, monkeypatch):
    from stapel_core.django.jwt.provider import jwt_provider

    jwt_provider.reset()
    settings.STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": {SCOPE: {"paths": PATHS}}}
    settings.ROOT_URLCONF = URLS
    cache.clear()
    ws._resolved_prefix = None
    urls.NESTED.clear()
    urls.SEEN.clear()
    urls.STREAM_SEEN.clear()
    monkeypatch.setattr(ws.requests, "request", lambda method, url, **kw: _Answer())
    yield
    cache.clear()
    urls.NESTED.clear()
    jwt_provider.reset()


@pytest.fixture
def alice(db):
    return get_user_model().objects.create(username="alice", email="a@example.com")


@pytest.fixture
def bob(db):
    return get_user_model().objects.create(username="bob", email="b@example.com")


@pytest.fixture
def records(settings):
    settings.STAPEL_DELEGATION = {**settings.STAPEL_DELEGATION, "ACCESS_TOPIC": TOPIC}
    settings.MIDDLEWARE = [*settings.MIDDLEWARE, ACCESS_MIDDLEWARE]
    get_bus().events.clear()

    def read():
        return [e.payload for e in get_bus().events if e.event_type == "delegation.access"]

    yield read
    get_bus().events.clear()


def delegated_for(user):
    from stapel_core.django.jwt.provider import jwt_provider

    return jwt_provider.create_delegated_token(
        user, scope=SCOPE, actor="client-1", session_id=f"conn-{user.username}"
    )


def first_party_for(user):
    from stapel_core.django.jwt.provider import jwt_provider

    return jwt_provider.create_tokens_from_data(serialize_user_to_jwt_data(user))[0]


def bearer(token):
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def on_wsgi_thread(path_, token, query=""):
    with ThreadPoolExecutor(max_workers=1) as worker:
        status, body = worker.submit(wsgi_get, WSGIHandler(), path_, bearer(token), query).result()
        left = worker.submit(current_delegation).result()
    return status, _json(body), left


def on_asgi_task(path_, token, query=""):
    async def go():
        return await asyncio.create_task(asgi_get(ASGIHandler(), path_, token, query))

    status, body = async_to_sync(go)()
    return status, _json(body)


class persistent_connections:
    """What a host does to keep database connections across requests."""

    def __enter__(self):
        request_finished.disconnect(close_old_connections)

    def __exit__(self, *exc):
        request_finished.connect(close_old_connections)


def _client_close():
    """The test client's own close: close_old_connections disconnected around it."""
    with persistent_connections():
        request_finished.send(sender=None)


def D(uid):
    return Delegation(
        user_id=uid, scopes=("s",), actor="a", session_id="sid-" + uid,
        jti="j" + uid, expires_at=2**31 - 1,
    )


class _Request:
    """A request object around a WSGI environ, as the handlers build one."""

    def __init__(self, environ):
        self.environ = environ


def run(fn):
    return contextvars.copy_context().run(fn)


# ---------------------------------------------------------------------------
# W2: a discarded response closed with the receiver disconnected
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("handler", ["wsgi", "asgi"])
def test_an_inner_close_never_widens_with_the_receiver_disconnected(handler, alice):
    with persistent_connections():
        if handler == "wsgi":
            status, body, _ = on_wsgi_thread("/api/inner-close", delegated_for(alice), f"ws={WS_ID}")
        else:
            status, body = on_asgi_task("/api/inner-close", delegated_for(alice), f"ws={WS_ID}")
    assert status == 200
    assert body["before"]["delegated"] is True
    assert body["after"] == body["before"]
    assert body["member"] is None


def test_an_inner_close_outside_a_handler_never_widens(alice):
    def job():
        request = RequestFactory().get("/api/ctx", **bearer(delegated_for(alice)))
        urls.ContextView.as_view()(request).render()
        seen = [current_delegation()]
        HttpResponse("x").close()
        seen.append(current_delegation())
        with persistent_connections():
            HttpResponse("x").close()
        seen.append(current_delegation())
        return seen

    seen = run(job)
    assert all(d is not None and d.user_id == str(alice.pk) for d in seen)


def test_a_bare_finish_with_no_client_start_open_is_ignored():
    def scenario():
        dm._admitted(D("A"))
        _client_close()
        _client_close()
        return current_delegation()

    assert run(scenario) == D("A")


def test_a_finish_from_an_unknown_sender_never_ends_a_client_scope():
    def scenario():
        environ = {}
        request_started.send(sender=ClientHandler, environ=environ)
        dm._admitted(D("A"), _Request(environ))
        with persistent_connections():
            request_finished.send(sender=object)
        return current_delegation(), dm._CURRENT.get().clients

    assert run(scenario) == (D("A"), 1)


def test_the_client_s_own_request_closing_never_ends_a_server_scope():
    def scenario():
        request_started.send(sender=WSGIHandler, environ={})
        environ = {}
        request_started.send(sender=ClientHandler, environ=environ)
        dm._admitted(D("A"), _Request(environ))
        _client_close()
        scope = dm._CURRENT.get()
        return current_delegation(), scope.clients, scope.pinned

    assert run(scenario) == (D("A"), 0, False)


def test_a_bare_finish_inside_a_server_scope_with_no_client_open_is_ignored():
    def scenario():
        request_started.send(sender=WSGIHandler, environ={})
        dm._admitted(D("A"))
        _client_close()
        return current_delegation(), dm._CURRENT.get().clients

    assert run(scenario) == (D("A"), 0)


# ---------------------------------------------------------------------------
# W3: a test-client call opened before an admission it did not build
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("handler", ["wsgi", "asgi"])
def test_an_admission_after_an_early_client_call_survives_its_close(handler, alice):
    urls.NESTED["token"] = first_party_for(alice)
    if handler == "wsgi":
        status, body, left = on_wsgi_thread("/api/early-client", delegated_for(alice), f"ws={WS_ID}")
        assert left is None
    else:
        status, body = on_asgi_task("/api/early-client", delegated_for(alice), f"ws={WS_ID}")
    assert status == 200
    assert body["mid"]["delegated"] is True
    assert body["after"] == body["mid"]
    assert body["member"] is None


@pytest.mark.parametrize("handler", [ClientHandler, AsyncClientHandler])
def test_a_client_start_stamps_the_request_it_builds(handler):
    environ, asgi_scope = {}, {}
    run(lambda: request_started.send(sender=handler, environ=environ, scope=asgi_scope))
    assert environ.get(dm._CLIENT_MARK) is True
    assert asgi_scope.get(dm._CLIENT_MARK) is True


def test_server_and_unknown_starts_stamp_nothing():
    stamps = []
    for sender in (WSGIHandler, ASGIHandler, None, object):
        environ = {}
        run(lambda: request_started.send(sender=sender, environ=environ))
        stamps.append(dm._CLIENT_MARK in environ)
    assert stamps == [False, False, False, False]


def test_an_admission_the_client_did_not_build_pins_the_scope():
    def scenario():
        environ = {}
        request_started.send(sender=ClientHandler, environ=environ)
        dm._admitted(D("A"), _Request(environ))
        unpinned = dm._CURRENT.get().pinned
        dm._admitted(D("B"), _Request({}))
        pinned = dm._CURRENT.get().pinned
        _client_close()
        _client_close()
        return unpinned, pinned, current_delegation()

    assert run(scenario) == (False, True, D("B"))


def test_an_admission_of_the_client_s_own_request_ends_with_it():
    def scenario():
        environ = {}
        request_started.send(sender=ClientHandler, environ=environ)
        dm._admitted(D("A"), _Request(environ))
        _client_close()
        return dm._CURRENT.get()

    assert run(scenario) is None


def test_a_client_built_request_admitted_with_no_scope_open_ends_with_the_client():
    # Django 5.2's async client: its start never reaches the view's context.
    def scenario():
        dm._admitted(D("A"), _Request({dm._CLIENT_MARK: True}))
        opened = dm._CURRENT.get().clients
        _client_close()
        return opened, dm._CURRENT.get()

    assert run(scenario) == (1, None)


def test_a_forged_stamp_value_is_not_the_client_s():
    def scenario():
        dm._admitted(D("A"), _Request({dm._CLIENT_MARK: "1"}))
        _client_close()
        return current_delegation()

    assert run(scenario) == D("A")


def test_the_async_client_ends_its_own_scope(alice, bob):
    async def go():
        client = AsyncClient()
        first = await client.get(
            "/api/ctx", headers={"Authorization": f"Bearer {delegated_for(alice)}"}
        )
        between = current_delegation()
        second = await client.get(
            "/api/ctx", headers={"Authorization": f"Bearer {first_party_for(bob)}"}
        )
        return first.json(), between, second.json(), current_delegation()

    first, between, second, after = async_to_sync(go)()
    assert first["delegated"] is True
    assert between is None
    assert second["delegated"] is False and second["principal"] == str(bob.pk)
    assert after is None


# ---------------------------------------------------------------------------
# W1: a server handler called in-process
# ---------------------------------------------------------------------------


def test_a_server_handler_called_inside_a_request_resets_the_outer_scope(alice):
    urls.NESTED["token"] = first_party_for(alice)
    status, body, left = on_wsgi_thread("/api/nested-server", delegated_for(alice), f"ws={WS_ID}")
    assert status == 200
    assert body["before"]["delegated"] is True
    assert body["after"]["delegated"] is False
    assert body["member"] == "member"
    assert left is None


# ---------------------------------------------------------------------------
# L1: an admission outside any request
# ---------------------------------------------------------------------------


def _outside_warnings(caplog):
    return [
        r for r in caplog.records
        if r.name == dm.logger.name and r.levelno == logging.WARNING
        and "outside any request" in r.getMessage()
    ]


def test_an_admission_outside_any_request_warns_once_and_stays_until_a_server_start(
    alice, bob, monkeypatch, caplog
):
    monkeypatch.setattr(dm, "_server_seen", False)
    monkeypatch.setattr(dm, "_outside_warned", False)

    def job(user):
        request = RequestFactory().get("/api/ctx", **bearer(delegated_for(user)))
        urls.ContextView.as_view()(request).render()

    def later():
        found = current_delegation()
        return found.user_id if found else None

    caplog.set_level(logging.WARNING, logger=dm.logger.name)
    contextvars.Context().run(job, bob)  # another context, the same process
    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(job, alice).result()
        worker.submit(job, alice).result()
        narrowed = [worker.submit(later).result() for _ in range(3)]
        worker.submit(wsgi_get, WSGIHandler(), "/api/ctx", bearer(first_party_for(bob))).result()
        after_server = worker.submit(later).result()
    warned = _outside_warnings(caplog)
    assert len(warned) == 1
    assert "stapel_core.testing.delegated_context()" in warned[0].getMessage()
    assert narrowed == [str(alice.pk)] * 3
    assert after_server is None


def test_no_outside_warning_once_a_server_handler_started(alice, monkeypatch, caplog):
    monkeypatch.setattr(dm, "_server_seen", False)
    monkeypatch.setattr(dm, "_outside_warned", False)
    caplog.set_level(logging.WARNING, logger=dm.logger.name)
    run(lambda: request_started.send(sender=WSGIHandler, environ={}))
    request = RequestFactory().get("/api/ctx", **bearer(delegated_for(alice)))
    run(lambda: urls.ContextView.as_view()(request).render())
    assert _outside_warnings(caplog) == []


def test_no_outside_warning_for_a_test_client_request(alice, client, monkeypatch, caplog):
    monkeypatch.setattr(dm, "_server_seen", False)
    monkeypatch.setattr(dm, "_outside_warned", False)
    caplog.set_level(logging.WARNING, logger=dm.logger.name)
    assert client.get("/api/ctx", **bearer(delegated_for(alice))).json()["delegated"] is True
    assert _outside_warnings(caplog) == []


# ---------------------------------------------------------------------------
# R1/R2: access records
# ---------------------------------------------------------------------------


def test_a_nested_unauthenticated_call_is_recorded_under_the_outer_connection(alice, records):
    urls.NESTED["token"] = "not-a-token"
    status, body, _ = on_wsgi_thread("/api/nested", delegated_for(alice), f"ws={WS_ID}")
    assert status == 200 and body["inner"]["status"] == 401
    got = sorted((r["route"], r["status"], r["connection_id"]) for r in records())
    assert got == [("ctx", 401, "conn-alice"), ("nested", 200, "conn-alice")]


def test_an_unauthenticated_request_of_its_own_publishes_nothing(records):
    status, _, _ = on_wsgi_thread("/api/ctx", "not-a-token")
    assert status == 401
    assert records() == []


def test_a_late_close_records_only_the_request_s_own_admission(alice, records):
    from stapel_core.django.jwt.delegation_access import DelegationAccessMiddleware
    from stapel_core.testing import delegated_context

    request = RequestFactory().get("/api/ctx")
    response = DelegationAccessMiddleware(lambda r: HttpResponse("first-party"))(request)
    assert records() == []
    with delegated_context(user_id=str(alice.pk), session_id="conn-alice"):
        response.close()
    assert records() == []


def test_a_late_close_still_records_a_lazily_admitted_request(alice, records):
    with ThreadPoolExecutor(max_workers=1) as worker:
        status, _ = worker.submit(
            wsgi_get, WSGIHandler(), "/api/lazy-stream", bearer(delegated_for(alice))
        ).result()
    assert status == 200
    got = [(r["route"], r["connection_id"]) for r in records()]
    assert got == [("lazy-stream", "conn-alice")]


def test_middleware_time_attribution_still_falls_back_to_the_scope(bob, alice, records):
    urls.NESTED["token"] = delegated_for(alice)
    status, body, _ = on_wsgi_thread("/api/subdispatch", first_party_for(bob), f"ws={WS_ID}")
    assert status == 200 and body["after"]["delegated"] is True
    got = [(r["route"], r["connection_id"]) for r in records()]
    assert got == [("subdispatch", "conn-alice")]
