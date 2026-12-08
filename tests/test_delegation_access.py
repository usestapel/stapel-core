"""Access records for delegated requests (invariants 4-7 of the spec).

HTTP-level through the test client with ``DelegationAccessMiddleware`` in
``MIDDLEWARE``, a real delegated token admitted by ``JWTCookieAuthentication``
and core's memory bus as the receiving side.
"""
from __future__ import annotations

import importlib
import json
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.core import checks
from django.db import connection
from django.test.utils import CaptureQueriesContext

from stapel_core.bus import get_bus
from stapel_core.comm import register_function
from stapel_core.comm.registry import function_registry as comm_functions
from stapel_core.django import workspaces as ws
from stapel_core.django.jwt import delegation_access
from stapel_core.django.jwt.delegation_checks import (
    E003_BAD_SHAPE,
    E004_NO_ACCESS_MIDDLEWARE,
    E005_NO_ACCESS_TOPIC,
    W003_NO_ACCESS_RECORDS,
    W004_NO_SERVICE_NAME,
    check_delegation_settings,
)
from stapel_core.django.jwt.utils import serialize_user_to_jwt_data
from stapel_core.django.workspaces import CAPABILITY_FUNCTION
from stapel_core.observability.metrics import reset_backend, set_backend

URLS = "tests.delegation_context_urls"
SCOPE = "items.read"
ITEM = "3f1c2a8e-5b7d-4e19-9a60-2c4b8d1e7f03"
WS_ID = "11111111-1111-1111-1111-111111111111"
TOPIC = "delegation.access.test"
MIDDLEWARE_PATH = "stapel_core.django.jwt.delegation.DelegationAccessMiddleware"
SCOPES = {SCOPE: {"paths": [
    r"/api/items/[^/]+/parts/[^/]+/[^/]+", r"/api/raw-items/[^/]+/parts/[^/]+/[^/]+",
    r"/api/ws/[0-9a-f-]{36}",
]}}

pytestmark = [pytest.mark.django_db, pytest.mark.urls(URLS)]
importlib.import_module(URLS)


class RecordingMetrics:
    def __init__(self):
        self.counters = []

    def counter(self, name, value, labels, description=""):
        self.counters.append((name, dict(labels or {}), value))

    def __getattr__(self, name):  # gauge/histogram: not used here
        return lambda *a, **k: None

    def count(self, outcome):
        return sum(
            v for n, labels, v in self.counters
            if n.endswith(delegation_access.ACCESS_METRIC) and labels == {"outcome": outcome}
        )


@pytest.fixture(autouse=True)
def provider():
    from stapel_core.django.jwt.provider import jwt_provider

    jwt_provider.reset()
    yield jwt_provider
    jwt_provider.reset()


@pytest.fixture(autouse=True)
def metrics():
    backend = RecordingMetrics()
    set_backend(backend)
    delegation_access._drop_log.clear()
    yield backend
    reset_backend()
    delegation_access._drop_log.clear()


@pytest.fixture
def configure(settings):
    def apply(**delegation):
        settings.STAPEL_DELEGATION = {
            "ACCEPT": True, "SCOPES": SCOPES, "ACCESS_TOPIC": TOPIC, **delegation,
        }
        settings.MIDDLEWARE = [*settings.MIDDLEWARE, MIDDLEWARE_PATH]
        settings.SERVICE_NAME = "items"
        settings.ROOT_URLCONF = URLS
        return settings

    return apply


@pytest.fixture
def user():
    return get_user_model().objects.create(username="reader", email="reader@example.com")


@pytest.fixture
def token(provider, user):
    return provider.create_delegated_token(
        user, scope=SCOPE, actor="client-7", session_id="conn-42"
    )


def bearer(tok):
    return {"HTTP_AUTHORIZATION": f"Bearer {tok}"}


def published():
    return [(e.event_type, e.payload) for e in get_bus().events]


def item_path(label="secret-label"):
    return f"/api/items/{ITEM}/parts/7/{label}"


# ---------------------------------------------------------------------------
# Invariant 4: ids only
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("listed", [True, False])
def test_access_record_shape(listed, configure, client, token, provider, user):
    configure(ACCESS_QUERY_KEYS=["workspace_id"] if listed else [])
    response = client.get(
        item_path(), {"q": "secret", "workspace_id": WS_ID}, **bearer(token),
        HTTP_X_EXTRA="secret",
    )
    assert response.status_code == 200

    events = published()
    assert len(events) == 1
    event_type, payload = events[0]
    assert event_type == "delegation.access"
    assert "secret" not in json.dumps(payload)
    claims = provider.validate_delegated_token(token)
    expected = {
        "service": "items",
        "connection_id": "conn-42",
        "actor": "client-7",
        "user_id": str(user.pk),
        "jti": claims["jti"],
        "method": "GET",
        "route": "item-part",
        "path_params": {"item_id": ITEM, "part": 7},
        "query": {"workspace_id": WS_ID} if listed else {},
        "status": 200,
    }
    assert {k: payload[k] for k in expected} == expected
    assert set(payload) == set(expected) | {"event_id", "occurred_at"}
    uuid.UUID(payload["event_id"])
    assert payload["occurred_at"].endswith("+00:00")
    assert get_bus().events[0].event_id == payload["event_id"]
    assert get_bus().events[0].key == "conn-42"


def test_access_record_query_values_must_be_ids(configure, client, token):
    configure(ACCESS_QUERY_KEYS=["workspace_id", "page", "q"])
    client.get(item_path(), {"workspace_id": "not-an-id", "page": "3", "q": "secret"},
               **bearer(token))
    client.get(item_path() + f"?workspace_id={WS_ID}&workspace_id={WS_ID}", **bearer(token))
    first, second = (p for _, p in published())
    assert first["query"] == {"page": 3}
    assert second["query"] == {}


def test_unreadable_query_still_records_the_access(configure, client, token, metrics):
    # 1001 parameters: Django refuses to parse the query string
    # (DATA_UPLOAD_MAX_NUMBER_FIELDS). A view whose content negotiation reads
    # no query (DRF's documented "ignore the client" class) answers without
    # parsing it, so the record is the first reader. It must still be
    # published, the query marked unreadable (None, not {}).
    configure(ACCESS_QUERY_KEYS=["workspace_id"])
    many = "&".join(f"k{i}=1" for i in range(1001))
    raw = item_path().replace("/api/items/", "/api/raw-items/")
    response = client.get(f"{raw}?{many}&workspace_id={WS_ID}", **bearer(token))
    assert response.status_code == 200
    (_, payload), = published()
    assert payload["query"] is None
    assert payload["path_params"] == {"item_id": ITEM, "part": 7}
    assert payload["status"] == 200
    assert metrics.count("published") == 1 and metrics.count("dropped") == 0


def test_unreadable_path_params_still_record_the_access(configure, client, token, monkeypatch):
    configure()

    def broken(request):
        raise RuntimeError("resolver match unreadable")

    monkeypatch.setattr(delegation_access, "_path_params", broken)
    assert client.get(item_path(), {"workspace_id": WS_ID}, **bearer(token)).status_code == 200
    (_, payload), = published()
    assert payload["path_params"] is None
    assert payload["query"] == {}
    assert payload["route"] == "item-part"


def test_first_party_and_anonymous_requests_publish_nothing(configure, client, provider, user):
    configure()
    access, _ = provider.create_tokens_from_data(serialize_user_to_jwt_data(user))
    assert client.get(item_path(), **bearer(access)).status_code == 200
    client.get(item_path())
    assert published() == []


def test_nothing_published_without_a_topic(configure, client, token):
    configure(ACCESS_TOPIC=None)
    assert client.get(item_path(), **bearer(token)).status_code == 200
    assert published() == []


# ---------------------------------------------------------------------------
# Invariant 5: a failing bus never fails the read
# ---------------------------------------------------------------------------


def test_access_record_never_fails_the_read(configure, client, token, monkeypatch, metrics, caplog):
    configure()

    def down(topic, event):
        raise ConnectionError("bus is down")

    monkeypatch.setattr(get_bus(), "publish", down)
    with caplog.at_level("WARNING", logger=delegation_access.__name__):
        responses = [client.get(item_path(), **bearer(token)) for _ in range(3)]
    assert [r.status_code for r in responses] == [200, 200, 200]
    assert all(r.json() == {"ok": True} for r in responses)
    assert metrics.count("dropped") == 3
    assert metrics.count("published") == 0
    warnings = [r for r in caplog.records if "access record dropped" in r.getMessage()]
    assert len(warnings) == 1


def test_published_records_are_counted(configure, client, token, metrics):
    configure()
    client.get(item_path(), **bearer(token))
    assert metrics.count("published") == 1 and metrics.count("dropped") == 0


# ---------------------------------------------------------------------------
# Invariant 6: a scope refusal is recorded, a bad token is not
# ---------------------------------------------------------------------------


def test_access_record_for_scope_denial(configure, client, token):
    configure()
    refused = client.post(item_path(), **bearer(token))
    assert refused.status_code == 403
    assert refused.json()["localizable_error"] == "error.403.delegation_scope"
    outside = client.get("/api/outside", **bearer(token))
    assert outside.status_code == 403

    events = [p for _, p in published()]
    assert [(p["method"], p["route"], p["status"]) for p in events] == [
        ("POST", "item-part", 403), ("GET", "outside", 403),
    ]
    assert all(p["connection_id"] == "conn-42" for p in events)

    bad = client.get(item_path(), **bearer(token[:-4] + "AAAA"))
    assert bad.status_code == 401
    assert len(published()) == 2


def test_record_carries_the_status_of_an_admitted_request(configure, client, token, settings):
    configure()
    settings.DEBUG_PROPAGATE_EXCEPTIONS = False
    # Admitted, then the view answers 403 itself: recorded as admitted.
    register_function(CAPABILITY_FUNCTION, lambda p: {
        "allowed": True, "role": "owner", "connectors_allowed": False,
    })
    try:
        answer = client.get(f"/api/ws/{WS_ID}?how=capability", **bearer(token))
    finally:
        comm_functions.clear()
    assert answer.status_code == 403
    (_, payload), = published()
    assert payload["route"] == "ws-membership"
    assert payload["path_params"] == {"ws_id": WS_ID}
    assert payload["status"] == 403


# ---------------------------------------------------------------------------
# Invariant 7: no database write
# ---------------------------------------------------------------------------


def test_no_db_write(configure, client, token, monkeypatch):
    configure()

    def answer(method, url, **kwargs):
        class R:
            status_code = 200
            headers = {"Content-Type": "application/json"}

            def json(self):
                return {"role": "owner", "connectors_allowed": True}

        return R()

    monkeypatch.setattr(ws.requests, "request", answer)
    register_function(CAPABILITY_FUNCTION, lambda p: {
        "allowed": True, "role": "owner", "connectors_allowed": True,
    })
    try:
        with CaptureQueriesContext(connection) as queries:
            assert client.get(item_path(), **bearer(token)).status_code == 200
            assert client.get(f"/api/ws/{WS_ID}", **bearer(token)).status_code == 200
            assert client.get(f"/api/ws/{WS_ID}?how=capability", **bearer(token)).status_code == 200
            assert client.post(item_path(), **bearer(token)).status_code == 403
    finally:
        comm_functions.clear()
    writes = [
        q["sql"] for q in queries.captured_queries
        if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE"))
    ]
    assert writes == []
    # The reads that happened are admission's user-row lookups, nothing else.
    assert queries.captured_queries, "the gate saw no queries at all"
    assert len(published()) == 4


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def _ids(settings):
    return sorted(f.id for f in check_delegation_settings())


def test_check_topic_without_middleware(settings):
    settings.STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": SCOPES, "ACCESS_TOPIC": TOPIC}
    settings.SERVICE_NAME = "items"
    assert _ids(settings) == [E004_NO_ACCESS_MIDDLEWARE]


def test_check_middleware_without_topic(settings):
    settings.STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": SCOPES}
    settings.MIDDLEWARE = [*settings.MIDDLEWARE, MIDDLEWARE_PATH]
    assert _ids(settings) == [E005_NO_ACCESS_TOPIC, W003_NO_ACCESS_RECORDS]


def test_check_accept_without_topic_is_a_warning(settings):
    settings.STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": SCOPES}
    found = check_delegation_settings()
    assert [f.id for f in found] == [W003_NO_ACCESS_RECORDS]
    assert found[0].level == checks.WARNING


def test_check_wired_is_clean(settings):
    settings.STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": SCOPES, "ACCESS_TOPIC": TOPIC}
    settings.MIDDLEWARE = [*settings.MIDDLEWARE, MIDDLEWARE_PATH]
    settings.SERVICE_NAME = "items"
    assert _ids(settings) == []


def test_check_middleware_by_its_defining_module(settings):
    settings.STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": SCOPES, "ACCESS_TOPIC": TOPIC}
    settings.MIDDLEWARE = [
        *settings.MIDDLEWARE,
        "stapel_core.django.jwt.delegation_access.DelegationAccessMiddleware",
    ]
    settings.SERVICE_NAME = "items"
    assert _ids(settings) == []


def test_check_no_service_name(settings):
    settings.STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": SCOPES, "ACCESS_TOPIC": TOPIC}
    settings.MIDDLEWARE = [*settings.MIDDLEWARE, MIDDLEWARE_PATH]
    settings.SERVICE_NAME = ""
    assert _ids(settings) == [W004_NO_SERVICE_NAME]


@pytest.mark.parametrize("delegation", [
    {"ACCESS_TOPIC": ""},
    {"ACCESS_TOPIC": 5},
    {"ACCESS_QUERY_KEYS": "workspace_id"},
    {"ACCESS_QUERY_KEYS": [""]},
])
def test_check_malformed_access_settings(settings, delegation):
    settings.STAPEL_DELEGATION = {"SCOPES": SCOPES, **delegation}
    assert E003_BAD_SHAPE in _ids(settings)


def test_checks_quiet_when_delegation_is_off(settings):
    settings.STAPEL_DELEGATION = {}
    assert _ids(settings) == []


# ---------------------------------------------------------------------------
# Admission after the middleware returned, and through real handlers
# ---------------------------------------------------------------------------


def _wsgi(method, path_, token):
    from django.core.handlers.wsgi import WSGIHandler
    from django.test import RequestFactory

    app = WSGIHandler()
    environ = RequestFactory()._base_environ(
        PATH_INFO=path_, REQUEST_METHOD=method, HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    got = {}
    response = app(environ, lambda s, h, e=None: got.setdefault("status", int(s.split()[0])))
    try:
        b"".join(response)
    finally:
        response.close()
    return got["status"]


LATE_SCOPES = {SCOPE: {"paths": [
    r"/api/ctx", r"/api/stream", r"/api/boom", r"/api/lazy-stream", r"/api/subdispatch",
]}}


@pytest.mark.django_db(transaction=True)
def test_A1_lazily_admitted_streaming_request_is_recorded_at_close(configure, token, user):
    from tests import delegation_context_urls as urls

    configure(SCOPES=LATE_SCOPES)
    urls.SEEN.clear()
    assert _wsgi("GET", "/api/lazy-stream", token) == 200
    assert urls.SEEN["lazy_ctx"]["delegated"] is True
    (_, payload), = published()
    assert payload["route"] == "lazy-stream"
    assert payload["status"] == 200
    assert payload["user_id"] == str(user.pk)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("method, path_, status", [
    ("GET", "/api/ctx", 200), ("HEAD", "/api/ctx", 200), ("GET", "/api/stream", 200),
    ("GET", "/api/boom", 500), ("POST", "/api/ctx", 403), ("GET", "/api/lazy-stream", 200),
])
def test_exactly_one_record_per_admitted_request(configure, token, method, path_, status):
    configure(SCOPES=LATE_SCOPES)
    assert _wsgi(method, path_, token) == status
    records = [p for _, p in published()]
    assert [r["status"] for r in records] == [status]


@pytest.mark.django_db(transaction=True)
def test_subdispatch_admission_is_recorded_on_the_top_level_request(
    configure, provider, user, token
):
    from stapel_core.django.jwt.utils import serialize_user_to_jwt_data
    from tests import delegation_context_urls as urls

    configure(SCOPES=LATE_SCOPES)
    urls.NESTED["token"] = token
    first_party, _ = provider.create_tokens_from_data(serialize_user_to_jwt_data(user))
    try:
        assert _wsgi("GET", "/api/subdispatch", first_party) == 200
    finally:
        urls.NESTED.clear()
    (_, payload), = published()
    assert payload["route"] == "subdispatch"
    assert payload["connection_id"] == "conn-42"


def test_a_closer_that_finds_nothing_publishes_nothing(configure, client, provider, user):
    from stapel_core.django.jwt.utils import serialize_user_to_jwt_data

    configure()
    access, _ = provider.create_tokens_from_data(serialize_user_to_jwt_data(user))
    response = client.get(item_path(), **bearer(access))
    response.close()
    assert published() == []


def test_one_record_even_when_the_middleware_is_installed_twice(configure, client, token, settings):
    configure()
    settings.MIDDLEWARE = [*settings.MIDDLEWARE, MIDDLEWARE_PATH]
    assert client.get(item_path(), **bearer(token)).status_code == 200
    assert len(published()) == 1
