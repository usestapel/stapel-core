"""System checks for delegated tokens (tag ``stapel_delegation``).

E001  ``STAPEL_DELEGATION["ACCEPT"]`` is on and no scope has a usable path rule:
      every delegated request would be refused, and the opt-in reads as done.
E002  a path rule is not a string or does not compile as a regular
      expression; that rule never matches.
E003  ``SCOPES`` is not a mapping of name -> {"paths": [...]}, or
      ``MAX_LIFETIME_SECONDS`` is not a positive integer.
W001  a rule matches ``/``, the empty path or an arbitrary sentinel path
      (``.*``, ``/x|.*``, an empty rule): it grants the whole service.
W002  a scope name is empty or contains whitespace; tokens carry scopes as a
      space-separated list, so such a scope can never be granted.

All five above are security-critical: ``SILENCED_SYSTEM_CHECKS`` cannot hide
them. ``E003`` also covers a malformed ``ACCESS_TOPIC`` / ``ACCESS_QUERY_KEYS``.

Access records (ordinary checks, silenceable):

E004  ``ACCESS_TOPIC`` is set and ``DelegationAccessMiddleware`` is not in
      ``MIDDLEWARE``: the host asked for access records and gets none.
E005  the middleware is in ``MIDDLEWARE`` and ``ACCESS_TOPIC`` is not set: it
      records nothing.
W003  ``ACCEPT`` is on and ``ACCESS_TOPIC`` is not set: delegated reads leave
      no record. The library does not force one; the host decides.
W004  ``ACCESS_TOPIC`` is set and the service has no name
      (``STAPEL_COMM["SERVICE"]`` / ``SERVICE_NAME``): records carry an empty
      ``service``.
Catastrophic backtracking is NOT detected: rules are operator-trusted, and the
admission path caps the routed path at 2048 characters.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

from django.core import checks

from stapel_core.django.check_guard import (
    SecurityCriticalError,
    SecurityCriticalWarning,
    declare_security_critical,
)

E001_NO_RULES = declare_security_critical(
    "stapel_core.delegation.E001",
    "delegated tokens are accepted but no scope has a path rule",
)
E002_BAD_RULE = declare_security_critical(
    "stapel_core.delegation.E002",
    "a delegated-token path rule does not compile",
)
E003_BAD_SHAPE = declare_security_critical(
    "stapel_core.delegation.E003",
    "STAPEL_DELEGATION is malformed",
)

W001_RULE_TOO_BROAD = declare_security_critical(
    "stapel_core.delegation.W001",
    "a delegated-token path rule matches any path",
)
W002_SCOPE_NAME = declare_security_critical(
    "stapel_core.delegation.W002",
    "a delegated-token scope name can never be granted",
)

E004_NO_ACCESS_MIDDLEWARE = "stapel_core.delegation.E004"
E005_NO_ACCESS_TOPIC = "stapel_core.delegation.E005"
W003_NO_ACCESS_RECORDS = "stapel_core.delegation.W003"
W004_NO_SERVICE_NAME = "stapel_core.delegation.W004"

ACCESS_MIDDLEWARE_PATH = "stapel_core.django.jwt.delegation.DelegationAccessMiddleware"

#: Paths no real rule should match; a rule that matches one matches anything.
_SENTINEL_PATHS = (
    "/",
    "",
    "/zz9-delegation-sentinel-4f1c",
    "/zz9-delegation-sentinel-4f1c/a/b/c",
)


def _too_broad(rule: str) -> bool:
    if not rule.strip():
        return True
    try:
        pattern = re.compile(rule)
    except re.error:
        return False  # E002 reports it
    return any(pattern.fullmatch(path) for path in _SENTINEL_PATHS)


def _compiles(rule: str) -> bool:
    try:
        re.compile(rule)
    except re.error:
        return False
    return True


@checks.register("stapel_delegation")
def check_delegation_settings(app_configs=None, **kwargs):
    from .delegation import delegation_accepted, delegation_settings, scope_rules

    findings = []
    raw_scopes = delegation_settings.SCOPES
    if not isinstance(raw_scopes, Mapping):
        findings.append(SecurityCriticalError(
            f"STAPEL_DELEGATION['SCOPES'] is {type(raw_scopes).__name__}, not a "
            "mapping of scope name -> {'paths': [regex, ...]}.",
            id=E003_BAD_SHAPE,
        ))
        raw_scopes = {}
    for name, spec in raw_scopes.items():
        paths = spec.get("paths") if isinstance(spec, Mapping) else None
        if not isinstance(name, str) or not isinstance(paths, (list, tuple)):
            findings.append(SecurityCriticalError(
                f"STAPEL_DELEGATION['SCOPES'][{name!r}] must be "
                "{'paths': [regex, ...]}.",
                id=E003_BAD_SHAPE,
            ))
            continue
        if not name.strip() or any(ch.isspace() for ch in name):
            findings.append(SecurityCriticalWarning(
                f"STAPEL_DELEGATION['SCOPES'] name {name!r} is empty or contains "
                "whitespace; a token's scope claim is space-separated, so this "
                "scope can never be granted.",
                id=W002_SCOPE_NAME,
            ))
        for rule in paths:
            if not isinstance(rule, str):
                findings.append(SecurityCriticalError(
                    f"STAPEL_DELEGATION['SCOPES'][{name!r}] has a non-string "
                    f"path rule {rule!r}.",
                    id=E002_BAD_RULE,
                ))
                continue
            if _too_broad(rule):
                findings.append(SecurityCriticalWarning(
                    f"STAPEL_DELEGATION['SCOPES'][{name!r}] path rule {rule!r} "
                    "matches '/', the empty path or an arbitrary path, so the "
                    "scope grants read access to the whole service.",
                    hint="Write one rule per endpoint the scope is for.",
                    id=W001_RULE_TOO_BROAD,
                ))
            try:
                re.compile(rule)
            except re.error as exc:
                findings.append(SecurityCriticalError(
                    f"STAPEL_DELEGATION['SCOPES'][{name!r}] path rule {rule!r} "
                    f"does not compile: {exc}.",
                    hint="Rules are Python regular expressions matched with "
                         "re.fullmatch against request.path_info.",
                    id=E002_BAD_RULE,
                ))

    lifetime = delegation_settings.MAX_LIFETIME_SECONDS
    if isinstance(lifetime, bool) or not isinstance(lifetime, int) or lifetime <= 0:
        findings.append(SecurityCriticalError(
            f"STAPEL_DELEGATION['MAX_LIFETIME_SECONDS'] is {lifetime!r}, not a "
            "positive integer; the 300 s default applies.",
            id=E003_BAD_SHAPE,
        ))

    findings.extend(_access_record_findings())

    usable = [
        rule for rules in scope_rules().values() for rule in rules if _compiles(rule)
    ]
    if delegation_accepted() and not usable:
        findings.append(SecurityCriticalError(
            "STAPEL_DELEGATION['ACCEPT'] is True but no scope has a usable path "
            "rule, so every delegated request is refused.",
            hint="Add STAPEL_DELEGATION['SCOPES'] = {name: {'paths': [...]}} "
                 "or set ACCEPT to False.",
            id=E001_NO_RULES,
        ))
    return findings


def _access_middleware_installed() -> bool:
    from django.conf import settings
    from django.utils.module_loading import import_string

    from .delegation_access import DelegationAccessMiddleware

    for entry in getattr(settings, "MIDDLEWARE", None) or ():
        if entry in (ACCESS_MIDDLEWARE_PATH, "stapel_core.django.jwt.delegation_access."
                     "DelegationAccessMiddleware"):
            return True
        try:
            found = import_string(entry)
        except Exception:
            continue
        if isinstance(found, type) and issubclass(found, DelegationAccessMiddleware):
            return True
    return False


def _access_record_findings():
    from .delegation import delegation_accepted, delegation_settings

    findings = []
    topic = delegation_settings.ACCESS_TOPIC
    if topic is not None and (not isinstance(topic, str) or not topic.strip()):
        findings.append(SecurityCriticalError(
            f"STAPEL_DELEGATION['ACCESS_TOPIC'] is {topic!r}; it must be a "
            "non-empty topic name or None.",
            id=E003_BAD_SHAPE,
        ))
        topic = None
    keys = delegation_settings.ACCESS_QUERY_KEYS
    if not isinstance(keys, (list, tuple)) or not all(
        isinstance(k, str) and k for k in keys
    ):
        findings.append(SecurityCriticalError(
            f"STAPEL_DELEGATION['ACCESS_QUERY_KEYS'] is {keys!r}; it must be a "
            "list of query parameter names.",
            id=E003_BAD_SHAPE,
        ))

    installed = _access_middleware_installed()
    if topic and not installed:
        findings.append(checks.Error(
            "STAPEL_DELEGATION['ACCESS_TOPIC'] is set but "
            "DelegationAccessMiddleware is not in MIDDLEWARE, so no access "
            "record is ever published.",
            hint=f"Add '{ACCESS_MIDDLEWARE_PATH}' to MIDDLEWARE.",
            id=E004_NO_ACCESS_MIDDLEWARE,
        ))
    if installed and not topic:
        findings.append(checks.Error(
            "DelegationAccessMiddleware is in MIDDLEWARE but "
            "STAPEL_DELEGATION['ACCESS_TOPIC'] is not set, so it records nothing.",
            hint="Set ACCESS_TOPIC to the bus topic the access log consumes, "
                 "or remove the middleware.",
            id=E005_NO_ACCESS_TOPIC,
        ))
    if delegation_accepted() and not topic:
        findings.append(checks.Warning(
            "Delegated tokens are accepted and STAPEL_DELEGATION['ACCESS_TOPIC'] "
            "is not set: delegated reads leave no access record.",
            hint="Set ACCESS_TOPIC and add DelegationAccessMiddleware, or "
                 "silence this check if the service keeps no such record.",
            id=W003_NO_ACCESS_RECORDS,
        ))
    if topic:
        from stapel_core.comm.config import service_name

        if not service_name():
            findings.append(checks.Warning(
                "STAPEL_DELEGATION['ACCESS_TOPIC'] is set and this service has "
                "no name, so its access records carry an empty 'service'.",
                hint="Set SERVICE_NAME (or STAPEL_COMM['SERVICE']).",
                id=W004_NO_SERVICE_NAME,
            ))
    return findings


__all__ = [
    "ACCESS_MIDDLEWARE_PATH",
    "E004_NO_ACCESS_MIDDLEWARE",
    "E005_NO_ACCESS_TOPIC",
    "W003_NO_ACCESS_RECORDS",
    "W004_NO_SERVICE_NAME",
    "E001_NO_RULES",
    "E002_BAD_RULE",
    "E003_BAD_SHAPE",
    "W001_RULE_TOO_BROAD",
    "W002_SCOPE_NAME",
    "check_delegation_settings",
]
