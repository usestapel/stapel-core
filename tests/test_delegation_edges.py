"""Edges of the delegated lookups, the access records and the context lifetime.

Each test here pins a behaviour that a mutation of the code left the rest of
the suite green on (the inversion pass of the delegation-context review).
Lookups run under ``stapel_core.testing.delegated_context``; the workspaces
service is faked at the HTTP transport and at the comm Function.
"""
from __future__ import annotations

import contextvars
import logging
import uuid

import pytest
from django.core.cache import cache
from django.core.signals import request_started

from stapel_core.comm import register_function
from stapel_core.comm.registry import function_registry as comm_functions
from stapel_core.django import workspaces as ws
from stapel_core.django.jwt import delegation as delegation_module
from stapel_core.django.jwt import delegation_access
from stapel_core.django.jwt.delegation import Delegation, current_delegation
from stapel_core.django.workspaces import (
    CAPABILITY_FUNCTION,
    WorkspaceLookupUnavailable,
    get_membership,
    require_capability,
)
from stapel_core.testing import delegated_context

WS_ID = "11111111-1111-1111-1111-111111111111"
USER = "u1"


@pytest.fixture(autouse=True)
def _clean():
    cache.clear()
    ws._resolved_prefix = None
    ws._no_verdict_log.clear()
    comm_functions.clear()
    yield
    cache.clear()
    ws._resolved_prefix = None
    ws._no_verdict_log.clear()
    comm_functions.clear()


class Answer:
    def __init__(self, status_code, body=None, raises=None):
        self.status_code = status_code
        self._body = body
        self._raises = raises
        self.headers = {"Content-Type": "application/json"}

    def json(self):
        if self._raises:
            raise self._raises
        return self._body


@pytest.fixture
def answer(monkeypatch):
    state = {"answer": None, "calls": 0}

    def fake(method, url, **kwargs):
        state["calls"] += 1
        return state["answer"]

    monkeypatch.setattr(ws.requests, "request", fake)
    return state


# ---------------------------------------------------------------------------
# Delegated membership lookup
# ---------------------------------------------------------------------------


def test_delegated_error_status_is_no_verdict_even_with_the_field(answer):
    answer["answer"] = Answer(500, {"role": "owner", "connectors_allowed": True})
    with delegated_context(user_id=USER):
        with pytest.raises(WorkspaceLookupUnavailable) as raised:
            get_membership(WS_ID, USER, strict=True)
        assert get_membership(WS_ID, USER, strict=False) is None
    assert raised.value.reason == "status_500"


def test_delegated_404_is_not_a_member_whatever_the_body_says(answer):
    answer["answer"] = Answer(404, {"role": "owner", "connectors_allowed": True})
    with delegated_context(user_id=USER):
        assert get_membership(WS_ID, USER, strict=True) is None


@pytest.mark.parametrize("role", [None, "", 7])
def test_delegated_answer_without_a_role_is_not_a_member(answer, role):
    body = {"connectors_allowed": True}
    if role is not None:
        body["role"] = role
    answer["answer"] = Answer(200, body)
    with delegated_context(user_id=USER):
        assert get_membership(WS_ID, USER, strict=True) is None


def test_delegated_answer_that_is_not_json_is_no_verdict(answer):
    answer["answer"] = Answer(200, raises=ValueError("not json"))
    with delegated_context(user_id=USER):
        with pytest.raises(WorkspaceLookupUnavailable) as raised:
            get_membership(WS_ID, USER, strict=True)
    assert raised.value.reason == "connectors_field"


@pytest.mark.parametrize("stored", [
    {"v": 2, "role": "owner"},
    {"v": 1, "role": ""},
    {"v": 1, "role": 5},
    {"role": "owner"},
    "owner",
])
def test_unexpected_value_under_the_delegated_key_is_a_miss(answer, stored):
    cache.set(ws._delegated_cache_key(WS_ID, USER), stored, 30)
    answer["answer"] = Answer(200, {"role": "viewer", "connectors_allowed": False})
    with delegated_context(user_id=USER):
        assert get_membership(WS_ID, USER, strict=True) is None
    assert answer["calls"] == 1


def test_delegated_lookup_logs_the_recovery_after_no_verdicts(answer, caplog):
    answer["answer"] = Answer(200, {"role": "owner"})
    with delegated_context(user_id=USER):
        for _ in range(3):
            assert get_membership(WS_ID, USER) is None
        answer["answer"] = Answer(200, {"role": "owner", "connectors_allowed": True})
        with caplog.at_level(logging.INFO, logger=ws.__name__):
            assert get_membership(WS_ID, USER).role == "owner"
    recovered = [r for r in caplog.records if "answers again" in r.getMessage()]
    assert len(recovered) == 1
    assert "connectors_field=2" in recovered[0].getMessage()


# ---------------------------------------------------------------------------
# Delegated capability check
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("allowed", ["yes", 1, None])
def test_delegated_capability_needs_allowed_to_be_true(allowed):
    register_function(CAPABILITY_FUNCTION, lambda p: {
        "allowed": allowed, "role": "owner", "connectors_allowed": True,
    })
    with delegated_context(user_id=USER):
        assert require_capability(WS_ID, USER, "workspace.view", strict=True) is None


def test_delegated_capability_verdicts_are_kept_per_capability():
    register_function(CAPABILITY_FUNCTION, lambda p: {
        "allowed": p["capability"] == "workspace.view",
        "role": "viewer", "connectors_allowed": True,
    })
    with delegated_context(user_id=USER):
        assert require_capability(WS_ID, USER, "workspace.view").role == "viewer"
        assert require_capability(WS_ID, USER, "workspace.delete") is None
        assert require_capability(WS_ID, USER, "workspace.view").role == "viewer"


def test_delegated_capability_logs_the_recovery(caplog):
    answers = iter([
        {"allowed": True, "role": "owner"},
        {"allowed": True, "role": "owner", "connectors_allowed": True},
    ])
    register_function(CAPABILITY_FUNCTION, lambda p: next(answers))
    with delegated_context(user_id=USER):
        assert require_capability(WS_ID, USER, "workspace.view", strict=False) is None
        with caplog.at_level(logging.INFO, logger=ws.__name__):
            assert require_capability(WS_ID, USER, "workspace.view").role == "owner"
    assert any("answers again" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------------------
# Access records: what a record may carry
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value, expected", [
    (True, None),
    (False, None),
    (7, 7),
    (10**17, 10**17),
    (10**18, None),
    ("1" * 19, None),
    ("A1B2C3D4-0000-4000-8000-00000000000F", "a1b2c3d4-0000-4000-8000-00000000000f"),
    (uuid.UUID("a1b2c3d4-0000-4000-8000-00000000000f"), "a1b2c3d4-0000-4000-8000-00000000000f"),
    ("search text", None),
])
def test_identifier_keeps_only_ids(value, expected):
    assert delegation_access._identifier(value) == expected


@pytest.mark.parametrize("keys, expected", [
    ("workspace_id", ()),
    (["workspace_id", 5, "", None, "page"], ("workspace_id", "page")),
    (None, ()),
])
def test_query_keys_shape(settings, keys, expected):
    settings.STAPEL_DELEGATION = {"ACCESS_QUERY_KEYS": keys}
    assert delegation_access._query_keys() == expected


@pytest.mark.parametrize("topic", ["", "   ", 5])
def test_blank_topic_publishes_nothing(settings, topic):
    settings.STAPEL_DELEGATION = {"ACCESS_TOPIC": topic}
    assert delegation_access.access_topic() is None


def _delegation():
    return Delegation(
        user_id="1", scopes=("s",), actor="a", session_id="c", jti="j", expires_at=1,
    )


class _Request:
    pass


class _Response:
    def __init__(self, status_code):
        self.status_code = status_code


def test_a_scope_refusal_is_recorded_only_as_a_403():
    request = _Request()
    setattr(request, delegation_module._REFUSED_ATTR, _delegation())
    assert delegation_access._attributed(request, _Response(403)) is not None
    # A later layer turned the refusal into something else: not attributed.
    assert delegation_access._attributed(request, _Response(404)) is None


def test_drop_log_reports_what_it_suppressed(caplog):
    now = [0.0]
    log = delegation_access._DropLog(60.0, clock=lambda: now[0])
    with caplog.at_level(logging.WARNING, logger=delegation_access.__name__):
        assert log.report(RuntimeError("a")) is True
        assert log.report(RuntimeError("b")) is False
        assert log.report(RuntimeError("c")) is False
        now[0] = 61.0
        assert log.report(RuntimeError("d")) is True
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 2
    assert "[2 more dropped in the previous window]" in messages[1]
    assert "more dropped" not in messages[0]


# ---------------------------------------------------------------------------
# Checks: the middleware found by class
# ---------------------------------------------------------------------------


class SubclassedAccessMiddleware(delegation_access.DelegationAccessMiddleware):
    pass


def test_check_finds_a_subclass_of_the_access_middleware(settings):
    from stapel_core.django.jwt.delegation_checks import (
        E004_NO_ACCESS_MIDDLEWARE,
        check_delegation_settings,
    )

    settings.STAPEL_DELEGATION = {
        "ACCEPT": True, "SCOPES": {"s": {"paths": [r"/api/x"]}}, "ACCESS_TOPIC": "t",
    }
    settings.SERVICE_NAME = "svc"
    settings.MIDDLEWARE = [*settings.MIDDLEWARE, f"{__name__}.SubclassedAccessMiddleware"]
    ids = {finding.id for finding in check_delegation_settings()}
    assert E004_NO_ACCESS_MIDDLEWARE not in ids


# ---------------------------------------------------------------------------
# Context lifetime: what a request start keeps
# ---------------------------------------------------------------------------


class _Http:
    """A request object: weak-referenceable, with a close() to be wrapped."""

    def close(self):
        pass


@pytest.mark.django_db  # request_started closes stale DB connections
def test_a_closed_delegation_is_not_restored_from_another_context():
    http = _Http()
    outer = contextvars.copy_context()

    def admit_here():
        delegation_module._enter_delegation(http, _delegation())

    outer.run(admit_here)
    # The response is closed in a copy of the context (an executor): the
    # owner is done, the original context still holds the frame.
    outer.copy().run(http.close)

    def start_next():
        request_started.send(sender=None, environ={})
        return delegation_module._CURRENT.get()

    assert outer.run(start_next) is None


@pytest.mark.django_db  # request_started closes stale DB connections
def test_a_start_after_a_dead_request_keeps_no_frame():
    def run():
        http = _Http()
        delegation_module._enter_delegation(http, _delegation())
        del http  # the server dropped the request without closing it
        import gc

        gc.collect()
        request_started.send(sender=None, environ={})
        return delegation_module._CURRENT.get(), current_delegation()

    assert contextvars.copy_context().run(run) == (None, None)


@pytest.mark.django_db  # request_started closes stale DB connections
def test_a_start_inside_a_live_delegated_request_saves_it():
    http = _Http()

    def run():
        delegation_module._enter_delegation(http, _delegation())
        request_started.send(sender=None, environ={})
        nested = current_delegation()
        frame = delegation_module._CURRENT.get()
        return nested, frame.parent.delegation

    nested, saved = contextvars.copy_context().run(run)
    assert nested is None and saved == _delegation()
