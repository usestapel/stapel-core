"""The request-scoped delegation context and the workspace lookups that read it.

Invariants 1-3 of the delegation-context spec, through real handlers: the test
client, ``WSGIHandler`` on one reused worker thread, and ``ASGIHandler`` driven
directly (sequential and 60 concurrent mixed requests). Lookups run behind a
real delegated token admitted by ``JWTCookieAuthentication``; only the
workspaces service is faked, at the HTTP transport (``requests.request``) and
at the comm Function.
"""
from __future__ import annotations

import asyncio
import importlib
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.handlers.asgi import ASGIHandler
from django.core.handlers.wsgi import WSGIHandler
from django.test import RequestFactory

from stapel_core.comm import register_function
from stapel_core.comm.registry import function_registry as comm_functions
from stapel_core.django import workspaces as ws
from stapel_core.django.jwt.delegation import current_delegation, is_delegated
from stapel_core.django.jwt.utils import serialize_user_to_jwt_data
from stapel_core.django.workspaces import (
    CAPABILITY_FUNCTION,
    WorkspaceLookupUnavailable,
    get_membership,
    invalidate_membership_cache,
    require_capability,
)

URLS = "tests.delegation_context_urls"
SCOPE = "ctx.read"
SCOPES = {SCOPE: {"paths": [r"/api/ctx", r"/api/boom", r"/api/stream", r"/api/ws/[0-9a-f-]{36}"]}}
WS_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")

pytestmark = [pytest.mark.urls(URLS)]

urls_module = importlib.import_module(URLS)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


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
def _clean():
    cache.clear()
    ws._resolved_prefix = None
    ws._no_verdict_log.clear()
    comm_functions.clear()
    urls_module.STREAM_SEEN.clear()
    yield
    cache.clear()
    ws._resolved_prefix = None
    comm_functions.clear()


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


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body
        self.headers = {"Content-Type": "application/json"}

    def json(self):
        return self._body


@pytest.fixture
def workspaces_answer(monkeypatch):
    """The workspaces internal membership endpoint, answering ``state["answer"]``."""
    state = {"answer": FakeResponse(404, {"localizable_error": "x"}), "calls": 0}

    def fake_request(method, url, **kwargs):
        state["calls"] += 1
        return state["answer"]

    monkeypatch.setattr(ws.requests, "request", fake_request)
    return state


def member(role="member", **extra):
    return FakeResponse(200, {"user_id": "u", "role": role, **extra})


def not_member(**extra):
    return FakeResponse(404, {"localizable_error": "error.404.member_not_found", **extra})


# ---------------------------------------------------------------------------
# Handlers driven directly
# ---------------------------------------------------------------------------


def wsgi_get(handler, path, headers=None, query=""):
    environ = RequestFactory()._base_environ(
        PATH_INFO=path, REQUEST_METHOD="GET", QUERY_STRING=query, **(headers or {})
    )
    captured = {}

    def start_response(status, response_headers, exc_info=None):
        captured["status"] = int(status.split()[0])

    response = handler(environ, start_response)
    try:
        body = b"".join(response)
    finally:
        response.close()
    return captured["status"], body


def asgi_scope(path, token=None, query=""):
    headers = [(b"host", b"testserver")]
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 40000),
        "server": ("testserver", 80),
    }


async def asgi_get(app, path, token=None, query=""):
    sent = []
    first = [{"type": "http.request", "body": b"", "more_body": False}]

    async def receive():
        if first:
            return first.pop()
        await asyncio.Event().wait()  # no disconnect; the handler cancels us

    async def send(message):
        sent.append(message)

    await app(asgi_scope(path, token, query), receive, send)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, body


def _json(body):
    import json

    return json.loads(body)


# ---------------------------------------------------------------------------
# Invariant 1: the context never outlives its request
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("handler", ["test-client", "wsgi-worker-thread", "asgi"])
def test_context_reset_between_requests(handler, client, delegated, first_party):
    if handler == "test-client":
        first = client.get("/api/ctx", **bearer(delegated))
        second = client.get("/api/ctx", **bearer(first_party))
        first, second = (first.status_code, first.json()), (second.status_code, second.json())
    elif handler == "wsgi-worker-thread":
        app = WSGIHandler()
        with ThreadPoolExecutor(max_workers=1) as worker:
            def run(token):
                status, body = wsgi_get(app, "/api/ctx", bearer(token))
                # Read on the worker thread after the request finished.
                return status, _json(body), current_delegation()

            s1, b1, after_first = worker.submit(run, delegated).result()
            s2, b2, after_second = worker.submit(run, first_party).result()
        assert after_first is None and after_second is None
        first, second = (s1, b1), (s2, b2)
    else:
        app = ASGIHandler()

        async def both():
            return (
                await asgi_get(app, "/api/ctx", delegated),
                await asgi_get(app, "/api/ctx", first_party),
            )

        (s1, b1), (s2, b2) = async_to_sync(both)()
        first, second = (s1, _json(b1)), (s2, _json(b2))

    assert first[0] == 200 and first[1]["delegated"] is True
    assert first[1]["jti"]
    assert second[0] == 200
    assert second[1] == {"delegated": False, "jti": None, "user_id": None,
                         "principal": first[1]["principal"]}
    assert current_delegation() is None


@pytest.mark.django_db(transaction=True)
def test_context_reset_after_exception_mid_view(delegated, first_party):
    app = WSGIHandler()
    with ThreadPoolExecutor(max_workers=1) as worker:
        boom = worker.submit(wsgi_get, app, "/api/boom", bearer(delegated)).result()
        left_behind = worker.submit(current_delegation).result()
        after = worker.submit(wsgi_get, app, "/api/ctx", bearer(first_party)).result()
    assert boom[0] == 500
    assert left_behind is None
    assert after[0] == 200 and _json(after[1])["delegated"] is False


@pytest.mark.django_db(transaction=True)
def test_context_reset_after_exception_mid_view_asgi(delegated, first_party):
    app = ASGIHandler()

    async def both():
        return (
            await asgi_get(app, "/api/boom", delegated),
            await asgi_get(app, "/api/ctx", first_party),
        )

    boom, after = async_to_sync(both)()
    assert boom[0] == 500
    assert after[0] == 200 and _json(after[1])["delegated"] is False


@pytest.mark.django_db(transaction=True)
def test_streaming_body_stays_delegated_then_resets(delegated, first_party):
    app = WSGIHandler()
    with ThreadPoolExecutor(max_workers=1) as worker:
        streamed = worker.submit(
            wsgi_get, app, "/api/stream", bearer(delegated), "marker=d"
        ).result()
        left_behind = worker.submit(current_delegation).result()
        worker.submit(wsgi_get, app, "/api/stream", bearer(first_party), "marker=f").result()
    assert streamed == (200, b"chunk")
    # The body is produced after the view returned, still inside the request.
    assert urls_module.STREAM_SEEN["d"]["delegated"] is True
    assert left_behind is None
    assert urls_module.STREAM_SEEN["f"]["delegated"] is False


@pytest.mark.django_db(transaction=True)
def test_streaming_body_stays_delegated_asgi(delegated, first_party):
    app = ASGIHandler()

    async def both():
        return (
            await asgi_get(app, "/api/stream", delegated, "marker=d"),
            await asgi_get(app, "/api/stream", first_party, "marker=f"),
        )

    d, f = async_to_sync(both)()
    assert d == (200, b"chunk") and f == (200, b"chunk")
    assert urls_module.STREAM_SEEN["d"]["delegated"] is True
    assert urls_module.STREAM_SEEN["f"]["delegated"] is False


@pytest.mark.django_db(transaction=True)
def test_asgi_concurrent_mixed_requests_no_cross_talk(
    provider, user, first_party, workspaces_answer
):
    # One member answer with the switch OFF: a delegated request must read
    # "not a member" (403), a first-party one "member" (200). 60 requests,
    # interleaved, each delegated one with its own jti.
    workspaces_answer["answer"] = member("member", connectors_allowed=False)
    tokens = [
        provider.create_delegated_token(
            user, scope=SCOPE, actor="client-1", session_id=f"conn-{i}"
        )
        for i in range(30)
    ]
    app = ASGIHandler()
    path = f"/api/ws/{WS_ID}"

    async def all_of_them():
        jobs = []
        for token in tokens:
            jobs.append(asgi_get(app, path, token))
            jobs.append(asgi_get(app, path, first_party))
        return await asyncio.gather(*jobs)

    results = async_to_sync(all_of_them)()
    assert len(results) == 60
    for index, (status, body) in enumerate(results):
        body = _json(body)
        if index % 2 == 0:
            expected_jti = provider.validate_delegated_token(tokens[index // 2])["jti"]
            assert (status, body["member"], body["delegated"], body["jti"]) == (
                403, None, True, expected_jti
            ), index
        else:
            assert (status, body["member"], body["delegated"], body["jti"]) == (
                200, "member", False, None
            ), index
    assert current_delegation() is None


# ---------------------------------------------------------------------------
# Invariant 2: a delegated verdict needs connectors_allowed
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("answer", [member("owner"), not_member()], ids=["200", "404"])
def test_delegated_lookup_requires_field(
    answer, client, delegated, first_party, workspaces_answer
):
    workspaces_answer["answer"] = answer
    path = f"/api/ws/{WS_ID}"

    refused = client.get(path, **bearer(delegated))
    assert refused.status_code == 503
    assert refused.json()["reason"] == "connectors_field"
    # Not strict: no verdict reads as None, never as admission.
    soft = client.get(path + "?strict=0", **bearer(delegated))
    assert soft.status_code == 403 and soft.json()["member"] is None
    # No verdict is never cached.
    assert cache.get(ws._delegated_cache_key(WS_ID, delegated_user_id(delegated))) is None

    first = client.get(path, **bearer(first_party))
    if answer.status_code == 200:
        assert first.status_code == 200 and first.json()["member"] == "owner"
    else:
        assert first.status_code == 403


def delegated_user_id(token):
    from stapel_core.django.jwt.provider import jwt_provider

    return jwt_provider.validate_delegated_token(token)["user_id"]


@pytest.mark.django_db
@pytest.mark.parametrize("how", ["role", "capability"])
def test_delegated_lookup_requires_field_role_and_capability(
    how, client, delegated, first_party, workspaces_answer
):
    workspaces_answer["answer"] = member("owner")
    if how == "capability":
        register_function(CAPABILITY_FUNCTION, lambda p: {"allowed": True, "role": "owner"})
    path = f"/api/ws/{WS_ID}?how={how}"
    assert client.get(path, **bearer(delegated)).status_code == 503
    assert client.get(path, **bearer(first_party)).status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize("value", ["false", 0, 1, None, "true"])
def test_delegated_lookup_non_bool_field_is_no_verdict(
    value, client, delegated, workspaces_answer
):
    workspaces_answer["answer"] = member("owner", connectors_allowed=value)
    assert client.get(f"/api/ws/{WS_ID}", **bearer(delegated)).status_code == 503


# ---------------------------------------------------------------------------
# Invariant 3: delegated and first-party verdicts never share a cache entry
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_delegated_verdict_not_shared(client, delegated, first_party, workspaces_answer):
    workspaces_answer["answer"] = member("owner", connectors_allowed=False)
    path = f"/api/ws/{WS_ID}"

    first = client.get(path, **bearer(first_party))
    assert first.status_code == 200 and first.json()["member"] == "owner"
    assert workspaces_answer["calls"] == 1

    # The first-party "member" verdict is cached; the delegated request must
    # not read it, asks the service itself, and is refused.
    second = client.get(path, **bearer(delegated))
    assert second.status_code == 403 and second.json()["member"] is None
    assert workspaces_answer["calls"] == 2

    # First-party again: still a member, and still from its own cache entry.
    third = client.get(path, **bearer(first_party))
    assert third.status_code == 200 and third.json()["member"] == "owner"
    assert workspaces_answer["calls"] == 2

    # Delegated again: its own cached verdict, no new call.
    fourth = client.get(path, **bearer(delegated))
    assert fourth.status_code == 403
    assert workspaces_answer["calls"] == 2


@pytest.mark.django_db
def test_delegated_verdict_not_shared_reverse(client, delegated, first_party, workspaces_answer):
    workspaces_answer["answer"] = member("owner", connectors_allowed=False)
    path = f"/api/ws/{WS_ID}"
    assert client.get(path, **bearer(delegated)).status_code == 403
    # A cached delegated "not a member" never reaches a first-party request.
    first = client.get(path, **bearer(first_party))
    assert first.status_code == 200 and first.json()["member"] == "owner"
    assert workspaces_answer["calls"] == 2


@pytest.mark.django_db
def test_delegated_capability_verdict_not_shared(client, delegated, first_party):
    calls = []

    def check(payload):
        calls.append(payload)
        return {"allowed": True, "role": "owner", "connectors_allowed": False}

    register_function(CAPABILITY_FUNCTION, check)
    path = f"/api/ws/{WS_ID}?how=capability"
    assert client.get(path, **bearer(first_party)).status_code == 200
    assert client.get(path, **bearer(delegated)).status_code == 403
    assert client.get(path, **bearer(first_party)).status_code == 200
    assert client.get(path, **bearer(delegated)).status_code == 403
    assert len(calls) == 2


@pytest.mark.django_db
def test_legacy_cached_verdict_is_not_a_delegated_verdict(
    client, delegated, first_party, workspaces_answer, user
):
    # A verdict cached by a core before this change: a bare role string under
    # the first-party key. Planted under the delegated key too, in case a
    # writer ever put one there: both are a miss for a delegated request.
    cache.set(ws._cache_key(WS_ID, user.pk), "owner", 30)
    cache.set(ws._delegated_cache_key(WS_ID, user.pk), "owner", 30)
    cache.set(ws._delegated_capability_cache_key(WS_ID, user.pk, "workspace.view"), "owner", 30)
    workspaces_answer["answer"] = member("owner", connectors_allowed=False)
    register_function(
        CAPABILITY_FUNCTION,
        lambda p: {"allowed": True, "role": "owner", "connectors_allowed": False},
    )

    assert client.get(f"/api/ws/{WS_ID}", **bearer(delegated)).status_code == 403
    assert workspaces_answer["calls"] == 1
    assert client.get(f"/api/ws/{WS_ID}?how=capability", **bearer(delegated)).status_code == 403
    # The first-party legacy entry still answers first-party requests, unchanged.
    assert client.get(f"/api/ws/{WS_ID}", **bearer(first_party)).json()["member"] == "owner"
    assert workspaces_answer["calls"] == 1


# ---------------------------------------------------------------------------
# Every answer shape, delegated and first-party
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    "answer, delegated_status, first_party_status",
    [
        (member("admin", connectors_allowed=True), 200, 200),
        (not_member(connectors_allowed=True), 403, 403),
        (not_member(connectors_allowed=False), 403, 403),
        (member("admin", connectors_allowed=False), 403, 200),
        (member("admin"), 503, 200),
        (not_member(), 503, 403),
    ],
    ids=["member", "404", "404-switch-off", "switch-off", "field-absent", "404-field-absent"],
)
def test_every_answer_shape(
    answer, delegated_status, first_party_status, client, delegated, first_party,
    workspaces_answer,
):
    workspaces_answer["answer"] = answer
    path = f"/api/ws/{WS_ID}"
    assert client.get(path, **bearer(delegated)).status_code == delegated_status
    assert client.get(path, **bearer(first_party)).status_code == first_party_status


@pytest.mark.django_db
def test_capability_fallback_reads_the_context(client, delegated, first_party, workspaces_answer):
    # No Function registered: the degrade path goes through get_membership.
    workspaces_answer["answer"] = member("owner", connectors_allowed=False)
    path = f"/api/ws/{WS_ID}?how=capability"
    assert client.get(path, **bearer(delegated)).status_code == 403
    assert client.get(path, **bearer(first_party)).status_code == 200
    workspaces_answer["answer"] = member("owner")
    cache.clear()
    assert client.get(path, **bearer(delegated)).status_code == 503


@pytest.mark.django_db
def test_capability_function_shapes(client, delegated, first_party):
    answers = iter([
        {"allowed": True, "role": "owner", "connectors_allowed": True},
        {"allowed": False, "role": "viewer", "connectors_allowed": True},
    ])
    register_function(CAPABILITY_FUNCTION, lambda p: next(answers))
    path = f"/api/ws/{WS_ID}?how=capability"
    assert client.get(path, **bearer(delegated)).json()["member"] == "owner"
    cache.clear()
    assert client.get(path, **bearer(delegated)).status_code == 403


# ---------------------------------------------------------------------------
# First party is unchanged
# ---------------------------------------------------------------------------


def test_first_party_outside_a_request_uses_the_unchanged_keys(monkeypatch):
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append(url)
        return member("admin")  # no connectors_allowed: an old workspaces service

    monkeypatch.setattr(ws.requests, "request", fake_request)
    assert current_delegation() is None and is_delegated() is False
    found = get_membership(WS_ID, "u1", strict=True)
    assert found.role == "admin"
    assert cache.get(f"workspaces:membership:{WS_ID}:u1") == "admin"
    assert get_membership(WS_ID, "u1", strict=True).role == "admin"
    assert len(calls) == 1

    register_function(CAPABILITY_FUNCTION, lambda p: {"allowed": True, "role": "admin"})
    assert require_capability(WS_ID, "u1", "workspace.view").role == "admin"
    assert cache.get(f"workspaces:capability:{WS_ID}:u1:workspace.view") == "admin"


def test_delegated_keys_cannot_collide_with_first_party_keys():
    # A suffix scheme would let capability "x:delegated" share a key with the
    # delegated verdict for capability "x"; the prefix scheme cannot.
    fp = {ws._cache_key(a, b) for a in ("w", "membership-delegated") for b in ("u", "v1:w:u")}
    fp |= {ws._capability_cache_key("w", "u", c) for c in ("x", "x:delegated")}
    dk = {ws._delegated_cache_key("w", "u"), ws._delegated_capability_cache_key("w", "u", "x")}
    assert not fp & dk
    assert all(k.startswith(("workspaces:membership:", "workspaces:capability:")) for k in fp)
    assert not any(k.startswith(("workspaces:membership:", "workspaces:capability:")) for k in dk)


def test_invalidation_drops_the_delegated_verdict_too():
    ws._store_delegated(ws._delegated_cache_key(WS_ID, "u1"), "owner")
    cache.set(ws._cache_key(WS_ID, "u1"), "owner", 30)
    invalidate_membership_cache(WS_ID, "u1")
    assert cache.get(ws._delegated_cache_key(WS_ID, "u1")) is None
    assert cache.get(ws._cache_key(WS_ID, "u1")) is None


def test_no_verdict_is_logged_once_per_window(monkeypatch, caplog):
    from stapel_core.django.jwt import delegation as d

    monkeypatch.setattr(ws.requests, "request", lambda *a, **k: member("owner"))
    token = d._CURRENT.set(object())  # any non-None value reads as delegated
    try:
        with caplog.at_level("WARNING", logger=ws.__name__):
            for _ in range(5):
                with pytest.raises(WorkspaceLookupUnavailable):
                    get_membership(WS_ID, "u1", strict=True)
    finally:
        d._CURRENT.reset(token)
    lines = [r for r in caplog.records if "connectors_field" in r.getMessage()]
    assert len(lines) == 1
