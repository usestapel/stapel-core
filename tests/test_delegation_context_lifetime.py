"""How long the delegation context lives inside one top-level request.

Pinned through real handlers (see ``test_delegation_scope`` for the boundary
rules and the second review's cases):

* closing some other ``HttpResponse`` inside the view (which fires
  ``request_finished`` with no handler) does not end it;
* an in-process request made from inside the view (the test client) is
  nested: it inherits the scope's narrowing, and narrowing is sticky (a
  delegated admission inside a first-party request narrows the rest of it);
* a thread the request starts does not inherit it (missing context means
  first-party), ``contextvars.copy_context().run`` does;
* a request whose response is never closed does not reach the next request
  through a server handler.
"""
from __future__ import annotations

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

from stapel_core.django import workspaces as ws
from stapel_core.django.jwt import delegation as delegation_module
from stapel_core.django.jwt.delegation import current_delegation, is_delegated
from stapel_core.django.jwt.utils import serialize_user_to_jwt_data

from .test_delegation_context import asgi_get, wsgi_get, _json

URLS = "tests.delegation_context_urls"
SCOPE = "ctx.read"
SCOPES = {SCOPE: {"paths": [
    r"/api/ctx", r"/api/inner-close", r"/api/nested", r"/api/threads",
    r"/api/ws/[0-9a-f-]{36}", r"/api/stream",
]}}
WS_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")

pytestmark = [pytest.mark.urls(URLS)]

urls_module = importlib.import_module(URLS)


@pytest.fixture(autouse=True)
def provider():
    from stapel_core.django.jwt.provider import jwt_provider

    jwt_provider.reset()
    yield jwt_provider
    jwt_provider.reset()


@pytest.fixture(autouse=True)
def accept(settings):
    settings.STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": SCOPES}
    settings.ROOT_URLCONF = URLS
    return settings


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    cache.clear()
    ws._resolved_prefix = None
    ws._no_verdict_log.clear()
    urls_module.NESTED.clear()
    # The workspaces service: a member whose workspace switched connectors
    # off. A delegated lookup must read "not a member", a first-party one
    # "member".
    monkeypatch.setattr(ws.requests, "request", lambda method, url, **kw: _Answer())
    yield
    cache.clear()
    ws._resolved_prefix = None


class _Answer:
    status_code = 200
    headers = {"Content-Type": "application/json"}

    def json(self):
        return {"user_id": "u", "role": "member", "connectors_allowed": False}


@pytest.fixture
def user(db):
    return get_user_model().objects.create(username="reader", email="reader@example.com")


@pytest.fixture
def delegated(provider, user):
    return provider.create_delegated_token(
        user, scope=SCOPE, actor="client-1", session_id="conn-1"
    )


@pytest.fixture
def first_party(provider, user):
    access, _ = provider.create_tokens_from_data(serialize_user_to_jwt_data(user))
    return access


def bearer(token):
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Another response closed inside the view
# ---------------------------------------------------------------------------


def _inner_close(handler, client, token):
    query = f"ws={WS_ID}"
    if handler == "test-client":
        response = client.get(f"/api/inner-close?{query}", **bearer(token))
        return response.status_code, response.json()
    if handler == "wsgi":
        app = WSGIHandler()
        with ThreadPoolExecutor(max_workers=1) as worker:
            status, body = worker.submit(
                wsgi_get, app, "/api/inner-close", bearer(token), query
            ).result()
        return status, _json(body)
    status, body = async_to_sync(asgi_get)(ASGIHandler(), "/api/inner-close", token, query)
    return status, _json(body)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("handler", ["test-client", "wsgi", "asgi"])
def test_inner_response_close_keeps_the_context(handler, client, delegated):
    status, body = _inner_close(handler, client, delegated)
    assert status == 200
    assert body["before"]["delegated"] is True
    # After HttpResponse.close() fired request_finished inside the view.
    assert body["after"]["delegated"] is True
    assert body["after"]["jti"] == body["before"]["jti"]
    # The lookup still reads the switch: "not a member" for this request.
    assert body["member"] is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("handler", ["test-client", "wsgi", "asgi"])
def test_inner_response_close_first_party_stays_first_party(handler, client, first_party):
    status, body = _inner_close(handler, client, first_party)
    assert status == 200
    assert body["before"]["delegated"] is False
    assert body["after"]["delegated"] is False
    assert body["member"] == "member"


@pytest.mark.django_db
def test_bare_request_finished_signal_does_not_end_a_delegated_request(client, delegated):
    urls_module.NESTED["signal_only"] = True
    body = client.get(f"/api/inner-close?ws={WS_ID}", **bearer(delegated)).json()
    assert body["after"]["delegated"] is True


# ---------------------------------------------------------------------------
# A request made from inside the request
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_nested_first_party_call_inside_a_delegated_request(client, delegated, first_party):
    urls_module.NESTED["token"] = first_party
    body = client.get(f"/api/nested?ws={WS_ID}", **bearer(delegated)).json()
    assert body["before"]["delegated"] is True
    # The nested request inherits the scope: it is served narrowed too.
    assert body["inner"]["status"] == 200
    assert body["inner"]["body"]["delegated"] is True
    assert body["inner"]["body"]["jti"] == body["before"]["jti"]
    # Back in the outer request: still delegated, same token, lookup narrowed.
    assert body["after"] == body["before"]
    assert body["member"] is None
    assert current_delegation() is None


@pytest.mark.django_db
def test_nested_delegated_call_narrows_the_first_party_request_that_made_it(
    client, delegated, first_party
):
    urls_module.NESTED["token"] = delegated
    body = client.get(f"/api/nested?ws={WS_ID}", **bearer(first_party)).json()
    assert body["before"]["delegated"] is False
    assert body["inner"]["body"]["delegated"] is True
    # Sticky: delegated for the rest of the outer request (fail closed).
    assert body["after"] == {
        k: body["inner"]["body"][k] for k in ("delegated", "jti", "user_id")
    }
    assert body["member"] is None
    # ...and only for that request.
    assert client.get("/api/ctx", **bearer(first_party)).json()["delegated"] is False
    assert current_delegation() is None


@pytest.mark.django_db
def test_nested_delegated_call_inside_a_delegated_request(client, provider, user, delegated):
    other = provider.create_delegated_token(
        user, scope=SCOPE, actor="client-2", session_id="conn-2"
    )
    urls_module.NESTED["token"] = other
    body = client.get(f"/api/nested?ws={WS_ID}", **bearer(delegated)).json()
    inner = body["inner"]["body"]
    assert inner["delegated"] is True and inner["jti"] != body["before"]["jti"]
    # The most recent admission is the identity for the rest of the request.
    assert body["after"]["delegated"] is True and body["after"]["jti"] == inner["jti"]
    assert current_delegation() is None


@pytest.mark.django_db(transaction=True)
def test_nested_call_on_a_wsgi_worker_thread_then_next_request_is_clean(delegated, first_party):
    urls_module.NESTED["token"] = first_party
    app = WSGIHandler()
    with ThreadPoolExecutor(max_workers=1) as worker:
        status, body = worker.submit(
            wsgi_get, app, "/api/nested", bearer(delegated), f"ws={WS_ID}"
        ).result()
        left_behind = worker.submit(current_delegation).result()
        nxt = worker.submit(wsgi_get, app, "/api/ctx", bearer(first_party)).result()
    body = _json(body)
    assert status == 200
    assert body["after"]["delegated"] is True and body["member"] is None
    assert left_behind is None
    assert _json(nxt[1])["delegated"] is False


# ---------------------------------------------------------------------------
# Threads
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_thread_the_request_starts_does_not_inherit_the_context(client, delegated):
    body = client.get("/api/threads", **bearer(delegated)).json()
    assert body["request"]["delegated"] is True
    # Missing context is first-party: a plain thread does not see it.
    assert body["plain_thread"]["delegated"] is False
    # Copying the context into the thread carries it.
    assert body["copied_context"]["delegated"] is True
    assert body["copied_context"]["jti"] == body["request"]["jti"]


# ---------------------------------------------------------------------------
# A response that is never closed
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_unclosed_delegated_response_does_not_leak_into_the_next_request(
    delegated, first_party
):
    app = WSGIHandler()
    kept = []

    def unclosed():
        environ = RequestFactory()._base_environ(
            PATH_INFO="/api/ctx", REQUEST_METHOD="GET", **bearer(delegated)
        )
        response = app(environ, lambda status, headers, exc_info=None: None)
        body = b"".join(response)
        kept.append(response)  # alive, and never closed
        return _json(body)

    with ThreadPoolExecutor(max_workers=1) as worker:
        first = worker.submit(unclosed).result()
        second = worker.submit(wsgi_get, app, "/api/ctx", bearer(first_party)).result()
        after = worker.submit(current_delegation).result()
    assert first["delegated"] is True
    assert _json(second[1])["delegated"] is False
    assert after is None


@pytest.mark.django_db
def test_signals_outside_any_request_are_harmless():
    request_started.send(sender=None, environ={})
    request_finished.send(sender=None)
    request_finished.send(sender=None)
    assert current_delegation() is None and is_delegated() is False
    assert delegation_module._CURRENT.get() is None


# ---------------------------------------------------------------------------
# stapel_core.testing helpers
# ---------------------------------------------------------------------------


def test_delegated_context_helper_sets_and_restores():
    from stapel_core.testing import delegated_context

    assert current_delegation() is None
    with delegated_context(user_id="42") as outer:
        assert current_delegation() is outer and outer.user_id == "42"
        with delegated_context(jti="inner") as inner:
            assert current_delegation() is inner
        assert current_delegation() is outer
    assert current_delegation() is None
    with pytest.raises(TypeError):
        delegated_context(outer, user_id="1")


def test_delegated_context_helper_narrows_the_lookup():
    from stapel_core.testing import delegated_context

    with delegated_context(user_id="u"):
        assert ws.get_membership(WS_ID, "u") is None  # connectors_allowed: false
    assert ws.get_membership(WS_ID, "u").role == "member"


@pytest.mark.django_db
def test_delegated_context_helper_scopes_test_client_requests_inside(client, first_party):
    from stapel_core.testing import delegated_context

    with delegated_context() as outer:
        # A test-client request inside the block is nested: it inherits it.
        assert client.get("/api/ctx", **bearer(first_party)).json()["delegated"] is True
        assert current_delegation() is outer
    assert current_delegation() is None


def test_delegation_context_clean_fixture_is_autouse(request):
    assert "delegation_context_clean" in request.fixturenames
    assert delegation_module._CURRENT.get() is None


@pytest.mark.django_db
def test_a_direct_view_call_keeps_the_rest_of_the_test_narrowed_until_reset(
    client, delegated, first_party
):
    from stapel_core.testing import reset_delegation_context

    request = RequestFactory().get("/api/ctx", **bearer(delegated))
    urls_module.ContextView.as_view()(request).render()
    # Pinned: a later test-client request in the same test inherits it.
    assert client.get("/api/ctx", **bearer(first_party)).json()["delegated"] is True
    reset_delegation_context()
    assert current_delegation() is None
    assert client.get("/api/ctx", **bearer(first_party)).json()["delegated"] is False


@pytest.mark.django_db
def test_an_unconsumed_delegated_stream_keeps_the_test_narrowed_until_reset(
    client, delegated, first_party
):
    from stapel_core.testing import reset_delegation_context

    kept = client.get("/api/stream?marker=kept", **bearer(delegated))
    assert kept.status_code == 200 and kept.streaming
    assert current_delegation() is not None
    reset_delegation_context()
    assert client.get("/api/ctx", **bearer(first_party)).json()["delegated"] is False
    kept.close()
