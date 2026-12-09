"""Access records for delegated requests.

:class:`DelegationAccessMiddleware` publishes one event, after the response,
for every request that was admitted under a delegated token and for every
delegated request refused 403 by scope. A request answered 401 on its own
(the token did not verify) publishes nothing: there is no verified connection
to attribute it to. Inside a scope that already admitted a delegation (a
nested in-process call) it is recorded under that scope, like any nested
request.

The event holds identifiers only::

    {"event_id": "<uuid4>", "occurred_at": "<iso8601 UTC>", "service": "<name>",
     "connection_id": "<sid>", "actor": "<act.sub>", "user_id": "<id>",
     "jti": "<jti>", "method": "GET", "route": "<resolver view_name>",
     "path_params": {"<kwarg>": "<uuid>" | <int>},
     "query": {"<allow-listed key>": "<uuid>" | <int>}, "status": 200}

* ``path_params``: URL kwargs whose value is a UUID or an integer; any other
  value is dropped.
* ``query``: only keys listed in ``STAPEL_DELEGATION["ACCESS_QUERY_KEYS"]``,
  each with exactly one UUID or integer value. Never a search text, a body or
  a header.
* Either one is ``null`` when that part of the request could not be read
  (for example a query string with more parameters than
  ``DATA_UPLOAD_MAX_NUMBER_FIELDS``); the record is published all the same.

It is published with ``stapel_core.bus.publish`` directly, not through the
outbox: a delegated request writes nothing to the service's database. The
publish runs synchronously inside the request, after the view and before the
response is returned: a stalled bus stalls the delegated response, and the
subscribers of an in-process bus run inside the request (still under its
delegation context). Any failure is swallowed, counted as
``stapel_delegation_access_total{outcome="dropped"}`` and logged at WARNING at
most once a minute; the response is never changed. Delivery is therefore
at-most-once, and the consumer must treat ``event_id`` as its idempotency key.

When the request is admitted only after the middleware returned (DRF's lazy
authentication, first reading the user inside a streaming body), the record
is published when the response is closed instead, under the request's own
admission only. A request that is never admitted itself but whose scope
admitted a sub-request (a view dispatching a DRF view on a request object of
its own) is recorded, when the middleware returns, under the scope's most
recent admission. One record per request either way. A nested in-process
request served inside a delegated scope is recorded too, under that scope.

Settings (``STAPEL_DELEGATION``): ``ACCESS_TOPIC`` (default ``None``: nothing
is published) and ``ACCESS_QUERY_KEYS`` (default ``[]``).
"""
from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from .delegation import (
    _REFUSED_ATTR,
    _REQUEST_ATTR,
    Delegation,
    current_delegation,
    delegation_settings,
)

#: Set on the request once its record is published (or dropped).
_RECORDED_ATTR = "_stapel_delegation_recorded"

logger = logging.getLogger(__name__)

__all__ = [
    "ACCESS_EVENT_TYPE",
    "ACCESS_METRIC",
    "DelegationAccessMiddleware",
    "access_event",
    "access_topic",
    "record_access",
]

#: ``Event.event_type`` of an access record.
ACCESS_EVENT_TYPE = "delegation.access"

#: Counter of access records by ``outcome`` (``published`` / ``dropped``).
ACCESS_METRIC = "stapel_delegation_access_total"

#: Seconds one "access record dropped" WARNING stands for.
DROP_LOG_WINDOW_SECONDS = 60.0

#: Longest integer an access record carries, in digits.
_MAX_INT_DIGITS = 18

_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_INT_RE = re.compile(r"-?[0-9]{1,%d}" % _MAX_INT_DIGITS)


def access_topic() -> Optional[str]:
    """The configured topic, or ``None`` when access records are off."""
    topic = delegation_settings.ACCESS_TOPIC
    return topic if isinstance(topic, str) and topic.strip() else None


def _query_keys() -> tuple:
    keys = delegation_settings.ACCESS_QUERY_KEYS
    if isinstance(keys, str) or not isinstance(keys, (list, tuple, set, frozenset)):
        return ()
    return tuple(k for k in keys if isinstance(k, str) and k)


def _identifier(value: Any):
    """*value* as a UUID string or an int, or ``None`` when it is neither."""
    if isinstance(value, bool):
        return None
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, int):
        return value if len(str(abs(value))) <= _MAX_INT_DIGITS else None
    if isinstance(value, str):
        if _UUID_RE.fullmatch(value):
            return value.lower()
        if _INT_RE.fullmatch(value):
            return int(value)
    return None


def _path_params(request) -> Dict[str, Any]:
    match = getattr(request, "resolver_match", None)
    kwargs = getattr(match, "kwargs", None) or {}
    out = {}
    for name, value in kwargs.items():
        found = _identifier(value)
        if found is not None:
            out[str(name)] = found
    return out


def _query(request) -> Dict[str, Any]:
    out = {}
    params = getattr(request, "GET", None)
    if params is None:
        return out
    for key in _query_keys():
        values = params.getlist(key)
        if len(values) != 1:
            continue
        found = _identifier(values[0])
        if found is not None:
            out[key] = found
    return out


def _service() -> str:
    from stapel_core.comm.config import service_name

    return service_name()


def _attributed(request, response, *, scope: bool = True) -> Optional[Delegation]:
    """The delegation this response is to be recorded under, or ``None``.

    The request's own admission first, then a scope refusal answered 403,
    then, when *scope* is true, the most recent admission in the request's
    scope (a sub-request dispatched on another request object).
    """
    admitted = getattr(request, _REQUEST_ATTR, None)
    if isinstance(admitted, Delegation):
        return admitted
    refused = getattr(request, _REFUSED_ATTR, None)
    if isinstance(refused, Delegation) and getattr(response, "status_code", None) == 403:
        return refused
    return current_delegation() if scope else None


def access_event(request, response, delegation: Delegation) -> dict:
    """The access-record payload for *request* answered with *response*."""
    match = getattr(request, "resolver_match", None)
    return {
        "event_id": str(uuid.uuid4()),
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "service": _service(),
        "connection_id": delegation.session_id,
        "actor": delegation.actor,
        "user_id": delegation.user_id,
        "jti": delegation.jti,
        "method": request.method,
        "route": getattr(match, "view_name", None) or "",
        "path_params": _readable(_path_params, request),
        "query": _readable(_query, request),
        "status": int(response.status_code),
    }


def _readable(extract, request) -> Optional[Dict[str, Any]]:
    """*extract(request)*, or ``None`` when that part of the request cannot be
    read (a query string Django refuses to parse): the record is still sent."""
    try:
        return extract(request)
    except Exception as exc:
        logger.debug("access record part unreadable (%s)", type(exc).__name__)
        return None


class _DropLog:
    """At most one WARNING per window for dropped access records."""

    def __init__(self, window: float, clock=time.monotonic):
        self.window = window
        self.clock = clock
        self._last: Optional[float] = None
        self._suppressed = 0
        self._lock = threading.Lock()

    def report(self, exc: BaseException) -> bool:
        now = self.clock()
        with self._lock:
            if self._last is not None and now - self._last < self.window:
                self._suppressed += 1
                return False
            suppressed, self._suppressed, self._last = self._suppressed, 0, now
        logger.warning(
            "delegated access record dropped (%s: %s)%s",
            type(exc).__name__, exc,
            f" [{suppressed} more dropped in the previous window]" if suppressed else "",
        )
        return True

    def clear(self) -> None:
        with self._lock:
            self._last, self._suppressed = None, 0


_drop_log = _DropLog(DROP_LOG_WINDOW_SECONDS)


def _count(outcome: str) -> None:
    from stapel_core.observability.metrics import counter

    counter(
        ACCESS_METRIC, labels={"outcome": outcome},
        description="Delegated access records by outcome (published, dropped).",
    )


def record_access(request, response, *, scope: bool = True) -> bool:
    """Publish the access record for this request, if it needs one. Never raises.

    ``False`` when the request is not (yet) attributable to a delegation:
    the caller may try again once the response is closed. With *scope*
    false only the request's own admission (or 403 refusal) counts, not its
    scope's. At most one record per request.
    """
    try:
        topic = access_topic()
        if topic is None or getattr(request, _RECORDED_ATTR, False):
            return True
        delegation = _attributed(request, response, scope=scope)
        if delegation is None:
            return False
        setattr(request, _RECORDED_ATTR, True)
        from stapel_core.bus import Event, publish

        payload = access_event(request, response, delegation)
        publish(topic, Event(
            event_type=ACCESS_EVENT_TYPE,
            service=payload["service"],
            payload=payload,
            event_id=payload["event_id"],
            key=delegation.session_id,
        ))
    except Exception as exc:
        try:
            _count("dropped")
            _drop_log.report(exc)
        except Exception:  # the record is best-effort all the way down
            pass
        return True
    _count("published")
    return True


def _record_at_close(request, response) -> None:
    """Try once more when the response closes: admission may happen later
    (DRF's lazy authentication inside a streaming body)."""
    closers = getattr(response, "_resource_closers", None)
    if not isinstance(closers, list):
        return

    def closer():
        # Whatever scope is current at close time is not this request's.
        record_access(request, response, scope=False)

    closers.append(closer)


class DelegationAccessMiddleware:
    """Publish an access record after each delegated response (see the module)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if not record_access(request, response):
            _record_at_close(request, response)
        return response
