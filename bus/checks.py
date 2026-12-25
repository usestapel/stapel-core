"""System check for the message-bus backend (tag ``stapel_bus``).

E-level — the effective ``STAPEL_BUS_BACKEND`` names a known transport whose
client library is not importable in this environment. This is meant to be
caught at ``manage.py check`` / boot-smoke time, not on the first
``publish()`` call in production: a Kafka/NATS backend without its extra
installed raises ``ModuleNotFoundError`` deep inside the backend, which a
fail-soft caller (``notifications.request_notification``, by contract) turns
into a silently dropped event — e.g. OTP emails that never left the process,
with only a logged traceback nobody was watching.
"""
from __future__ import annotations

import importlib

from django.core import checks

E001_MISSING_TRANSPORT_LIBRARY = "stapel_core.bus.E001"
E002_UNKNOWN_GROUP_START = "stapel_core.bus.E002"
W003_UNUSABLE_TIMEOUT = "stapel_core.bus.W003"

#: Backend shorthand -> (module to probe for importability, pip extra name).
#: ``memory`` and ``routing`` need no extra third-party client and are
#: omitted; ``routing`` fans out to other backends, each checked on their own
#: merits if also named directly.
_TRANSPORT_LIBRARIES = {
    "kafka": ("confluent_kafka", "kafka"),
    "nats": ("nats", "nats"),
    "redis_streams": ("redis", "redis-bus"),
}


def _configured_shorthand() -> str | None:
    """The shorthand name of the effective backend, or None (dotted/custom)."""
    from .router import SHORTHANDS, _resolve_backend_path

    dotted = _resolve_backend_path()
    for shorthand, path in SHORTHANDS.items():
        if path == dotted:
            return shorthand
    return None


@checks.register("stapel_bus")
def check_bus_backend_library(app_configs=None, **kwargs):
    """E001 — the configured bus backend's transport library is missing."""
    shorthand = _configured_shorthand()
    if shorthand is None:
        return []
    probe = _TRANSPORT_LIBRARIES.get(shorthand)
    if probe is None:
        return []
    module_name, extra = probe
    try:
        importlib.import_module(module_name)
    except ImportError:
        return [
            checks.Error(
                f"bus backend {shorthand!r} is configured (STAPEL_BUS_BACKEND), "
                f"but {module_name!r} is not installed — publish()/consume() will "
                "fail at runtime (ModuleNotFoundError on every call).",
                hint=f"pip install 'stapel-core[{extra}]'",
                id=E001_MISSING_TRANSPORT_LIBRARY,
            )
        ]
    return []


@checks.register("stapel_bus")
def check_new_group_start(app_configs=None, **kwargs):
    """E002 — ``STAPEL_BUS_NEW_GROUP_START`` is neither earliest nor latest.

    Whether a group was RENAMED is not checked: a broker does not say which
    group a service used before. A new group is logged when it is created.
    """
    from .new_group import new_group_start

    try:
        new_group_start()
    except ValueError as exc:
        return [checks.Error(
            f"{exc}. A consumer refuses to start on it.",
            hint="earliest: a new consumer group reads everything the broker still "
                 "holds (the default). latest: only what is published from now on.",
            id=E002_UNKNOWN_GROUP_START,
        )]
    return []


@checks.register("stapel_bus")
def check_timeouts(app_configs=None, **kwargs):
    """W003 — a bus timeout that is not a usable number of seconds.

    A Warning: the default is in use, and the bus works with it.
    """
    from ._config import SECONDS_SETTINGS, rejected_seconds

    return [
        checks.Warning(
            f"{name}={raw!r} is not usable, {default:g} is in use.",
            hint="Seconds as a number above 0"
                 + (", or 0 to turn it off." if SECONDS_SETTINGS[name][1] else "."),
            id=W003_UNUSABLE_TIMEOUT,
        )
        for name, raw, default in rejected_seconds()
    ]


__all__ = [
    "E001_MISSING_TRANSPORT_LIBRARY",
    "E002_UNKNOWN_GROUP_START",
    "W003_UNUSABLE_TIMEOUT",
    "check_bus_backend_library",
    "check_new_group_start",
    "check_timeouts",
]
