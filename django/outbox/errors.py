"""What the outbox writes down about a failed delivery.

``last_error`` outlives the attempt and is shown in the admin, so it holds the
exception class and a short message, never the event: a handler's message
often repeats the values it was given.
"""
from __future__ import annotations

import json
import re

#: Longest text kept per exception.
MAX_MESSAGE = 300
#: A longer first line is not searched for payload values but left out.
MAX_SCANNED = 10_000
#: Handler errors described per failed delivery.
MAX_ERRORS = 5

PLACEHOLDER = "<payload>"


def _leaves(value, found: set[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and not key.isidentifier():
                _leaves(key, found)  # a map keyed by data, not by field name
            _leaves(item, found)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _leaves(item, found)
    elif isinstance(value, str):
        text = value.strip()
        if len(text) >= 3:
            found.add(text.lower())
            # The same text as repr() and as JSON print it.
            found.add(repr(text)[1:-1].lower())
            found.add(json.dumps(text)[1:-1].lower())
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        text = str(value)
        if len(text) >= 4:
            found.add(text.lower())


def _payload_values(event_json: str) -> list[str] | None:
    """Every value of the event's payload and key, longest first.

    ``None`` when the row cannot be read: then nothing can be told apart from
    the event, and the message is left out.
    """
    try:
        event = json.loads(event_json)
        found: set[str] = set()
        _leaves(event.get("payload"), found)
        _leaves(event.get("key"), found)
    except (ValueError, AttributeError, RecursionError):
        return None
    return sorted(found, key=len, reverse=True)


def _describe(exc: BaseException, values: list[str] | None) -> str:
    name = type(exc).__name__
    if values is None:
        return name
    try:
        text = str(exc)
    except Exception:  # noqa: BLE001 - a broken __str__ is not our failure
        return name
    # The first line only: database drivers put the row's data in DETAIL.
    line = text.strip().split("\n", 1)[0].strip()
    if not line:
        return name
    if len(line) > MAX_SCANNED:
        return f"{name}: (message of {len(line)} characters left out)"
    lowered = line.lower()
    present = [v for v in values if v in lowered]
    if present:
        # Short values only as whole words, so "ann" does not cut "cannot".
        pattern = "|".join(
            re.escape(v) if len(v) >= 6 else rf"(?<!\w){re.escape(v)}(?!\w)"
            for v in present
        )
        line = re.sub(pattern, PLACEHOLDER, line, flags=re.IGNORECASE)
    if len(line) > MAX_MESSAGE:
        line = line[:MAX_MESSAGE] + "..."
    return f"{name}: {line}"


def describe_failure(exc: BaseException, event_json: str) -> str:
    """*exc* as ``Class: message`` without values of the event's payload."""
    values = _payload_values(event_json)
    errors = getattr(exc, "errors", None)
    if isinstance(errors, (list, tuple)) and errors and all(
        isinstance(e, BaseException) for e in errors
    ):
        parts = [_describe(e, values) for e in errors[:MAX_ERRORS]]
        if len(errors) > MAX_ERRORS:
            parts.append(f"and {len(errors) - MAX_ERRORS} more")
        return f"{type(exc).__name__}: {len(errors)} handler(s) failed: " + "; ".join(parts)
    return _describe(exc, values)


__all__ = ["describe_failure"]
