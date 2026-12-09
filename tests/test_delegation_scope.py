"""The delegation scope: one per top-level request, narrowing is sticky.

Ported from the second review's proofs of concept, asserting the fixed
behaviour, through real handlers on one reused worker thread:

* F1: a first-party request never inherits an earlier principal's delegation
  (lazy admission inside a streaming body; a sub-dispatch on a request object
  of its own; a response that is never closed). No test here collects garbage.
* F2: a delegated request never continues first-party (a nested in-process
  call whose streaming answer is never consumed; a bare ``request_started``).
* Scope boundaries by signal sender, and ASGI isolation.
"""
from __future__ import annotations

import asyncio
import contextvars
import importlib
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.handlers.asgi import ASGIHandler
from django.core.handlers.wsgi import WSGIHandler
from django.core.signals import request_finished, request_started
from django.test import RequestFactory
from django.test.client import AsyncClientHandler, ClientHandler

from stapel_core.django import workspaces as ws
from stapel_core.django.jwt import delegation as dm
from stapel_core.django.jwt.delegation import Delegation, current_delegation, is_delegated
from stapel_core.django.jwt.utils import serialize_user_to_jwt_data

from .test_delegation_context import _json, asgi_get, asgi_scope, wsgi_get

URLS = "tests.delegation_context_urls"
SCOPE = "ctx.read"
PATHS = [
    r"/api/ctx", r"/api/inner-close", r"/api/nested", r"/api/stream",
    r"/api/lazy-stream", r"/api/subdispatch", r"/api/nested-stream",
    r"/api/started-only", r"/api/ws/[0-9a-f-]{36}",
]
WS_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")

pytestmark = [pytest.mark.urls(URLS), pytest.mark.django_db(transaction=True)]

urls = importlib.import_module(URLS)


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
    monkeypatch.setattr(ws.requests, "request", lambda method, url, **kw: _Answer())
    yield
    cache.clear()
    urls.SEEN.clear()
    jwt_provider.reset()


@pytest.fixture
def alice(db):
    return get_user_model().objects.create(username="alice", email="a@example.com")


@pytest.fixture
def bob(db):
    return get_user_model().objects.create(username="bob", email="b@example.com")


def delegated_for(user, sid="conn-alice"):
    from stapel_core.django.jwt.provider import jwt_provider

    return jwt_provider.create_delegated_token(
        user, scope=SCOPE, actor="client-1", session_id=sid
    )


def first_party_for(user):
    from stapel_core.django.jwt.provider import jwt_provider

    access, _ = jwt_provider.create_tokens_from_data(serialize_user_to_jwt_data(user))
    return access


def bearer(token):
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _first_party_runs(worker, app, token, n):
    """The next *n* first-party requests: what each saw after an inner close."""
    bodies = []
    for _ in range(n):
        cache.clear()
        status, body = worker.submit(
            wsgi_get, app, "/api/inner-close", bearer(token), f"ws={WS_ID}"
        ).result()
        assert status == 200
        bodies.append(_json(body))
    return bodies


def _all_first_party(bodies):
    return all(
        b["before"]["delegated"] is False and b["after"]["delegated"] is False
        and b["member"] == "member"
        for b in bodies
    )


# ---------------------------------------------------------------------------
# F1: an earlier principal's delegation never reaches a later request
# ---------------------------------------------------------------------------


def test_F1a_lazy_admission_in_a_streaming_body_ends_with_its_request(alice, bob):
    app = WSGIHandler()
    with ThreadPoolExecutor(max_workers=1) as worker:
        status, _ = worker.submit(
            wsgi_get, app, "/api/lazy-stream", bearer(delegated_for(alice))
        ).result()
        between = worker.submit(current_delegation).result()
        bodies = _first_party_runs(worker, app, first_party_for(bob), 20)
    assert status == 200
    assert urls.SEEN["lazy_ctx"]["delegated"] is True
    assert urls.SEEN["lazy_user"] == str(alice.pk)
    assert between is None
    assert _all_first_party(bodies)


def test_F1b_subdispatch_narrows_its_own_request_only(alice, bob):
    app = WSGIHandler()
    urls.NESTED["token"] = delegated_for(alice)
    with ThreadPoolExecutor(max_workers=1) as worker:
        status, body = worker.submit(
            wsgi_get, app, "/api/subdispatch", bearer(first_party_for(bob)), f"ws={WS_ID}"
        ).result()
        between = worker.submit(current_delegation).result()
        bodies = _first_party_runs(worker, app, first_party_for(bob), 10)
    body = _json(body)
    assert status == 200
    assert body["before"]["delegated"] is False
    # Sticky: the first-party view that dispatched a delegated sub-request is
    # delegated for the rest of its own request (fail closed)...
    assert body["after"]["delegated"] is True
    assert body["after"]["user_id"] == str(alice.pk)
    assert body["member"] is None
    # ...and not one request longer, although the sub-request is still alive.
    assert "sub_request" in urls.SEEN
    assert between is None
    assert _all_first_party(bodies)


def test_F1c_unclosed_response_then_next_request_is_first_party(alice, bob):
    app = WSGIHandler()

    def unclosed():
        environ = RequestFactory()._base_environ(
            PATH_INFO="/api/ctx", REQUEST_METHOD="GET", **bearer(delegated_for(alice))
        )
        response = app(environ, lambda status, headers, exc_info=None: None)
        body = b"".join(response)
        urls.SEEN["unclosed"] = response  # the server never calls close()
        return _json(body), current_delegation()

    with ThreadPoolExecutor(max_workers=1) as worker:
        (first, during), = [worker.submit(unclosed).result()]
        bodies = _first_party_runs(worker, app, first_party_for(bob), 20)
        after = worker.submit(current_delegation).result()
    assert first["delegated"] is True
    # The scope outlives an unclosed response on its own thread (narrow)...
    assert during is not None and during.user_id == str(alice.pk)
    # ...until the next server-handler start drops it.
    assert _all_first_party(bodies)
    assert after is None


# ---------------------------------------------------------------------------
# F2: nothing inside a delegated request widens it
# ---------------------------------------------------------------------------


def test_F2a_unconsumed_nested_stream_leaves_the_outer_request_delegated(alice):
    app = WSGIHandler()
    urls.NESTED["token"] = first_party_for(alice)
    with ThreadPoolExecutor(max_workers=1) as worker:
        status, body = worker.submit(
            wsgi_get, app, "/api/nested-stream", bearer(delegated_for(alice)), f"ws={WS_ID}"
        ).result()
        after = worker.submit(current_delegation).result()
    body = _json(body)
    assert status == 200
    assert body["before"]["delegated"] is True
    assert body["after"]["delegated"] is True
    assert body["after"]["jti"] == body["before"]["jti"]
    assert body["member"] is None
    assert cache.get(ws._cache_key(WS_ID, alice.pk)) is None  # no first-party verdict
    # The nested stream (inherited the scope) saw the delegation too.
    assert after is None


def test_F2b_bare_request_started_mid_view_changes_nothing(alice):
    app = WSGIHandler()
    with ThreadPoolExecutor(max_workers=1) as worker:
        status, body = worker.submit(
            wsgi_get, app, "/api/started-only", bearer(delegated_for(alice)), f"ws={WS_ID}"
        ).result()
    body = _json(body)
    assert status == 200
    assert body["before"]["delegated"] is True
    assert body["after"] == body["before"]
    assert body["member"] is None


def test_F2a_through_the_test_client(client, alice):
    urls.NESTED["token"] = first_party_for(alice)
    body = client.get(
        f"/api/nested-stream?ws={WS_ID}", **bearer(delegated_for(alice))
    ).json()
    assert body["after"]["delegated"] is True and body["member"] is None


# ---------------------------------------------------------------------------
# ASGI: one scope per request task
# ---------------------------------------------------------------------------


def test_asgi_lazy_stream_then_first_party_requests_each_in_own_task(alice, bob):
    app = ASGIHandler()
    a_tok, b_tok = delegated_for(alice), first_party_for(bob)

    async def run():
        out = []
        await asyncio.create_task(asgi_get(app, "/api/lazy-stream", a_tok))
        for _ in range(5):
            _, body = await asyncio.create_task(
                asgi_get(app, "/api/inner-close", b_tok, f"ws={WS_ID}")
            )
            out.append(_json(body))
        # The same task, sequentially: each request's own start resets.
        await asgi_get(app, "/api/lazy-stream", a_tok)
        _, body = await asgi_get(app, "/api/inner-close", b_tok, f"ws={WS_ID}")
        out.append(_json(body))
        return out, current_delegation()

    out, left = async_to_sync(run)()
    assert urls.SEEN["lazy_ctx"]["delegated"] is True
    assert _all_first_party(out)
    assert left is None


def test_asgi_client_disconnect_leaks_nothing(alice, bob):
    """A delegated request whose client goes away: the handler's own finish is
    sent, and neither the caller nor the next request sees the delegation.

    Django 6 runs the handler's signal receivers so that their effect reaches
    the handler's context; Django 5.2 runs them in a copy that does not. On
    both, the request is served in its own task, so nothing it admits
    reaches the caller.
    """
    app = ASGIHandler()
    finished = []

    def record(sender, **kwargs):
        finished.append(sender)

    request_finished.connect(record)

    async def run():
        sent = []
        messages = [{"type": "http.request", "body": b"", "more_body": False},
                    {"type": "http.disconnect"}]

        async def receive():
            if messages:
                return messages.pop(0)
            await asyncio.Event().wait()

        async def send(message):
            sent.append(message)

        await app(asgi_scope("/api/ctx", delegated_for(alice)), receive, send)
        left = current_delegation()
        _, body = await asgi_get(app, "/api/inner-close", first_party_for(bob), f"ws={WS_ID}")
        return left, _json(body), current_delegation()

    try:
        left, nxt, after = async_to_sync(run)()
    finally:
        request_finished.disconnect(record)
    assert ASGIHandler in finished
    assert left is None and after is None
    assert _all_first_party([nxt])


# ---------------------------------------------------------------------------
# Boundaries, unit level (no request handler)
# ---------------------------------------------------------------------------


def D(uid):
    return Delegation(
        user_id=uid, scopes=("s",), actor="a", session_id="sid-" + uid,
        jti="j" + uid, expires_at=2**31 - 1,
    )


class ServerSubclass(WSGIHandler):
    """A server handler subclass (runserver's static handler is one)."""


class ClientSubclass(ClientHandler):
    """A test-client handler subclass (DRF's APIClient handler is one)."""


def run(fn):
    return contextvars.copy_context().run(fn)


@pytest.mark.parametrize("handler", [WSGIHandler, ASGIHandler, ServerSubclass])
def test_a_server_start_drops_a_delegated_scope(handler):
    def scenario():
        dm._admitted(D("A"))
        request_started.send(sender=handler, environ={})
        return current_delegation(), dm._CURRENT.get().clients

    assert run(scenario) == (None, 0)


@pytest.mark.parametrize("handler", [WSGIHandler, ASGIHandler, ServerSubclass])
def test_a_server_finish_ends_the_scope_at_any_depth(handler):
    def scenario():
        request_started.send(sender=handler, environ={})
        dm._admitted(D("A"))
        request_started.send(sender=ClientHandler, environ={})
        request_started.send(sender=ClientHandler, environ={})
        request_finished.send(sender=handler)
        return dm._CURRENT.get()

    assert run(scenario) is None


@pytest.mark.parametrize("handler", [ClientHandler, AsyncClientHandler, ClientSubclass])
def test_a_client_start_inside_a_scope_inherits_it(handler):
    def scenario():
        dm._admitted(D("A"))
        request_started.send(sender=handler, environ={})
        return current_delegation(), dm._CURRENT.get().clients

    assert run(scenario) == (D("A"), 1)


def test_a_bare_finish_is_ignored():
    def scenario():
        dm._admitted(D("A"))
        request_finished.send(sender=None)  # close_old_connections connected
        request_finished.send(sender=object)
        return current_delegation(), dm._CURRENT.get().clients

    assert run(scenario) == (D("A"), 0)


def _client_close():
    """The test client's own close: close_old_connections disconnected around it."""
    from django.db import close_old_connections

    request_finished.disconnect(close_old_connections)
    try:
        request_finished.send(sender=None)
    finally:
        request_finished.connect(close_old_connections)


class _ClientRequest:
    """The request a test-client start built: it carries the stamped environ."""

    def __init__(self, environ):
        self.environ = environ


def test_test_client_requests_nest_and_end_by_count():
    def scenario():
        seen = []
        environ = {}
        request_started.send(sender=ClientHandler, environ=environ)  # outer, 1 open
        dm._admitted(D("A"), _ClientRequest(environ))
        request_started.send(sender=ClientHandler, environ={})       # nested, 2 open
        request_started.send(sender=ClientHandler, environ={})       # nested, 3 open
        _client_close()
        seen.append(current_delegation())
        _client_close()
        seen.append(current_delegation())
        _client_close()                                            # outer ends
        seen.append(dm._CURRENT.get())
        return seen

    assert run(scenario) == [D("A"), D("A"), None]


def test_a_client_finish_never_ends_a_server_scope():
    def scenario():
        request_started.send(sender=WSGIHandler, environ={})
        dm._admitted(D("A"))
        _client_close()
        _client_close()
        return current_delegation(), dm._CURRENT.get().clients

    assert run(scenario) == (D("A"), 0)


def test_an_unknown_start_changes_nothing():
    def scenario():
        out = []
        request_started.send(sender=None, environ={})
        out.append(dm._CURRENT.get())                    # nothing opened
        dm._admitted(D("A"))
        request_started.send(sender=None, environ={})
        request_started.send(sender=object, environ={})
        out.append((current_delegation(), dm._CURRENT.get().clients))
        return out

    assert run(scenario) == [None, (D("A"), 0)]


def test_nested_admission_replaces_the_identity_and_first_party_never_clears():
    def scenario():
        request_started.send(sender=WSGIHandler, environ={})
        dm._admitted(D("A"))
        request_started.send(sender=ClientHandler, environ={})   # first-party nested
        nested_first_party = current_delegation()
        _client_close()
        dm._admitted(D("B"))                                     # sub-dispatch
        return nested_first_party, current_delegation(), is_delegated()

    assert run(scenario) == (D("A"), D("B"), True)


def test_admission_outside_any_request_lasts_until_a_server_start():
    def scenario():
        out = []
        dm._admitted(D("A"))
        request_started.send(sender=ClientHandler, environ={})
        _client_close()
        out.append(current_delegation())                 # still narrowed
        request_started.send(sender=WSGIHandler, environ={})
        out.append(current_delegation())
        return out

    assert run(scenario) == [D("A"), None]


def test_an_unknown_receiver_layout_is_not_a_client_close(monkeypatch):
    monkeypatch.setattr(request_finished, "receivers", [object()])

    def scenario():
        request_started.send(sender=ClientHandler, environ={})
        dm._admitted(D("A"))
        dm._on_request_finished(sender=None)
        return current_delegation()

    assert run(scenario) == D("A")


def test_threads_do_not_inherit_and_async_children_do():
    async def main():
        dm._admitted(D("A"))

        async def child():
            return current_delegation() is not None

        gathered = await asyncio.gather(child(), child())
        task = await asyncio.create_task(child())
        to_thread = await asyncio.to_thread(lambda: current_delegation() is not None)
        raw = await asyncio.get_running_loop().run_in_executor(
            None, lambda: current_delegation() is not None
        )
        return gathered, task, to_thread, raw

    assert run(lambda: asyncio.run(main())) == ([True, True], True, True, False)
