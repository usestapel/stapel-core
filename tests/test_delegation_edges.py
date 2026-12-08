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
from django.core.handlers.wsgi import WSGIHandler
from django.core.signals import request_finished, request_started
from django.test.client import ClientHandler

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
# Context lifetime: the second review's surviving mutants, in the scope model
# ---------------------------------------------------------------------------


def _scoped(fn):
    return contextvars.copy_context().run(fn)


def _client_close():
    from django.db import close_old_connections

    request_finished.disconnect(close_old_connections)
    try:
        request_finished.send(sender=None)
    finally:
        request_finished.connect(close_old_connections)


def _d(uid):
    return Delegation(
        user_id=uid, scopes=("s",), actor="a", session_id="sid-" + uid,
        jti="j" + uid, expires_at=2**31 - 1,
    )


@pytest.mark.django_db  # request signals close stale DB connections
def test_a_late_bare_close_of_another_response_does_not_strip_the_served_one():
    # Review 2, m5: another request's response closed late, mid-request.
    def scenario():
        request_started.send(sender=WSGIHandler, environ={})
        delegation_module._admitted(_d("B"))
        request_finished.send(sender=None)
        return current_delegation()

    assert _scoped(scenario) == _d("B")


@pytest.mark.django_db
def test_nothing_from_an_ended_request_comes_back():
    # Review 2, m7/m10: an ended scope is never restored into a later one.
    def scenario():
        request_started.send(sender=WSGIHandler, environ={})
        delegation_module._admitted(_d("A"))
        request_finished.send(sender=WSGIHandler)
        request_started.send(sender=WSGIHandler, environ={})
        request_finished.send(sender=None)
        _client_close()
        return current_delegation()

    assert _scoped(scenario) is None


@pytest.mark.django_db
def test_the_top_level_finish_ends_what_was_admitted_inside_it():
    # Review 2, m8: a sub-dispatch admitted on another request object.
    def scenario():
        request_started.send(sender=WSGIHandler, environ={})
        delegation_module._admitted(_d("A"))
        delegation_module._admitted(_d("B"))
        request_finished.send(sender=WSGIHandler)
        return delegation_module._CURRENT.get()

    assert _scoped(scenario) is None


@pytest.mark.django_db
def test_a_nested_delegated_request_leaves_its_identity_and_the_scope_delegated():
    # Review 2, m9: most recent admission wins, the scope stays narrowed.
    def scenario():
        request_started.send(sender=WSGIHandler, environ={})
        delegation_module._admitted(_d("A"))
        request_started.send(sender=ClientHandler, environ={})
        delegation_module._admitted(_d("B"))
        _client_close()
        return current_delegation()

    assert _scoped(scenario) == _d("B")


@pytest.mark.django_db
def test_two_levels_of_nested_first_party_calls_keep_the_delegation():
    # Review 2, m11.
    def scenario():
        request_started.send(sender=ClientHandler, environ={})
        delegation_module._admitted(_d("A"))
        request_started.send(sender=ClientHandler, environ={})
        request_started.send(sender=ClientHandler, environ={})
        _client_close()
        _client_close()
        return current_delegation()

    assert _scoped(scenario) == _d("A")


@pytest.mark.django_db(transaction=True)
def test_a_raising_resource_closer_still_ends_the_scope(monkeypatch):
    # Review 2, m12: the end does not depend on the request's own close().
    from django.http import HttpResponse

    def scenario():
        request_started.send(sender=WSGIHandler, environ={})
        delegation_module._admitted(_d("A"))
        response = HttpResponse("x")
        response._handler_class = WSGIHandler

        def broken():
            raise RuntimeError("upload cleanup failed")

        response._resource_closers.append(broken)
        try:
            response.close()
        except RuntimeError:
            pass
        return delegation_module._CURRENT.get()

    assert _scoped(scenario) is None
