"""
Cross-service workspace membership helpers.

Other services (recordings, billing, ...) ask stapel-workspaces over HTTP
whether a given user has the required role in a given workspace.  The
result is cached briefly in Redis (or the local cache) so a single
request burst doesn't fan out into N HTTP calls.

Service-to-service authentication uses the SERVICE_API_KEY header.

Three answers, never two
------------------------
Every helper here answers an AUTHORIZATION question, and each of them can be
in one of three states: granted, denied, or *could not be asked*. The third is
not a variety of the second. ``WorkspaceLookupUnavailable`` is how it is said —
callers turn it into 503, never 403 — and the two places that used to swallow
it (``require_capability`` on ``FunctionCallError``, and the degrade path's
membership lookup) stopped in 0.47.0. A user locked out by an outage and a user
correctly refused must not receive the same answer.

Delegated requests
------------------
While the request being served was admitted under a delegated token
(``stapel_core.django.jwt.delegation.current_delegation()``), every lookup
here also needs the workspace's ``connectors_allowed`` switch in the answer
(stapel-workspaces >= 0.42.0 sends it in every per-(workspace, user) answer):

* ``false`` → not a member, for this request;
* absent or not a bool → no verdict: :class:`WorkspaceLookupUnavailable`
  under ``strict``, ``None`` otherwise. An older workspaces service therefore
  fails closed for delegated requests and changes nothing for first-party ones.

Delegated verdicts live under their own cache keys
(``workspaces:membership-delegated:v1:<ws>:<user>`` and
``workspaces:capability-delegated:v1:<ws>:<user>:<capability>``) and hold a
structured value ``{"v": 1, "role": <role or None>}``; anything else found
there is a miss. First-party keys and values are unchanged. Neither family is
ever read for the other kind of request.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Optional
from uuid import UUID

import requests
from django.core.cache import cache

from stapel_core.conf import env_number
from stapel_core.core.drop import DropReport, drop_cache_key, service_namespace
from stapel_core.django.peers import service_answered

logger = logging.getLogger(__name__)


WORKSPACES_SERVICE_URL = os.getenv(
    "WORKSPACES_SERVICE_URL", "http://stapel-workspaces:8000"
)
SERVICE_API_KEY = os.getenv("SERVICE_API_KEY", "")

# The internal API's mount point, newest first (owner-reported live incident,
# 2026-07-26). stapel-workspaces 0.4.2 moved its whole API under `v1/` (the
# §60 v1-canon sweep) and this client kept asking for the pre-v1 path. Django
# answered 404 — "no such ROUTE" — and `get_membership` below read that as
# "no such MEMBERSHIP", cached the non-answer for 30 seconds, and every
# service that asks about membership started telling the workspace's own
# OWNER "Forbidden: not a member of this workspace". A client that hardcodes
# a peer's URL and treats any 404 as a verdict has two bugs, and this fixes
# both: the path is discovered rather than assumed, and a routing 404 is
# never a verdict (see `_service_answered`).
INTERNAL_API_PREFIXES = (
    "/workspaces/api/workspaces/v1/internal",   # workspaces >= 0.4.2
    "/workspaces/api/workspaces/internal",      # legacy
)

#: Prefix that last answered, so the probe cost is paid once per process.
_resolved_prefix: Optional[str] = None

# Role hierarchy mirrored from stapel-workspaces.workspaces.permissions
ROLE_HIERARCHY = ["viewer", "member", "admin", "owner"]
CACHE_TTL_SECONDS = 30

#: Comm Function answering capability checks (workspaces 0.6+).
CAPABILITY_FUNCTION = "workspaces.check_capability"

# FALLBACK table only — stapel-workspaces owns the authoritative registry
# (builtin roles + STAPEL_WORKSPACES["ROLES"] overlay). This mirror of the
# builtin four (org-program spec §A1) exists so require_capability() can
# degrade gracefully against an old workspaces service that does not yet
# expose workspaces.check_capability: membership lookup + this map. Client
# custom roles / overlays are invisible here by design.
BUILTIN_ROLES = {
    "owner": {"rank": 400, "capabilities": ["*"]},
    "admin": {"rank": 300, "capabilities": [
        "workspace.view", "workspace.update",
        "members.view", "members.invite", "members.remove",
        "members.role.change", "members.provision",
        "workspace.security.manage",
    ]},
    "member": {"rank": 200, "capabilities": ["workspace.view", "members.view"]},
    "viewer": {"rank": 100, "capabilities": ["workspace.view", "members.view"]},
}


class WorkspaceLookupUnavailable(Exception):
    """The workspaces service did not render a verdict.

    Distinct from "not a member", which is a real answer. This is the
    membership equivalent of a 502: the peer was unreachable, returned 5xx,
    or answered 404 from Django's URL resolver rather than from the view (a
    version skew between this client and the service — see
    `INTERNAL_API_PREFIXES`). Callers that turn `None` into HTTP 403 should
    turn this into 503 instead: telling a user "you are not a member" on the
    strength of a routing mistake is worse than telling them the truth.

    ``reason`` is a short, bounded classification of why (``transport``,
    ``path_skew``, ``status_<code>``, ``capability_call``) — the message
    carries ids and URLs, the reason never does, so it can key a log throttle.
    """

    def __init__(self, message: str = "", *, reason: str = "unknown"):
        super().__init__(message)
        self.reason = reason


#: Seconds one (peer, reason) WARNING stands for. During a peer outage every
#: request asks again and fails the same way; the first failure in a window is
#: logged at WARNING with its context, the rest are counted and the count is
#: reported on the next WARNING (or on recovery, at INFO).
NO_VERDICT_LOG_WINDOW_SECONDS = env_number(
    "WORKSPACES_NO_VERDICT_LOG_WINDOW_SECONDS", 60.0
)

#: Upper bound on distinct (peer, reason) pairs remembered; the oldest is
#: forgotten first. Keys are bounded by construction — this is the backstop.
NO_VERDICT_LOG_MAX_KEYS = 64


class _NoVerdictLog:
    """Per-process throttle for "the workspaces peer reached no verdict" lines.

    In-process on purpose: it needs no cache (the cache may be what is down)
    and costs one dict lookup. Each worker logs at most one WARNING per
    (peer, reason) per window.
    """

    def __init__(self, *, window: float, max_keys: int, clock=time.monotonic):
        self.window = window
        self.max_keys = max_keys
        self.clock = clock
        self._entries: OrderedDict[tuple[str, str], list] = OrderedDict()
        self._lock = threading.Lock()

    def report(self, peer: str, reason: str, detail: str) -> bool:
        """Record one no-verdict; return True when it was logged at WARNING."""
        key = (peer, reason)
        now = self.clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and self.window > 0 and now - entry[0] < self.window:
                entry[1] += 1
                loud, suppressed = False, entry[1]
            else:
                suppressed = entry[1] if entry is not None else 0
                self._entries[key] = [now, 0]
                self._entries.move_to_end(key)
                while len(self._entries) > self.max_keys:
                    self._entries.popitem(last=False)
                loud = True
        if loud:
            logger.warning(
                "workspaces lookup reached no verdict (peer=%s reason=%s): %s%s",
                peer, reason, detail,
                f" [{suppressed} more like it suppressed in the previous window]"
                if suppressed else "",
            )
        else:
            logger.debug(
                "workspaces lookup reached no verdict (peer=%s reason=%s, "
                "%d suppressed this window): %s", peer, reason, suppressed, detail,
            )
        return loud

    def recovered(self, peer: str) -> None:
        """The peer answered: forget its open windows, summarise what was hidden."""
        if not self._entries:
            return
        with self._lock:
            keys = [k for k in self._entries if k[0] == peer]
            hidden = {k[1]: self._entries.pop(k)[1] for k in keys}
        if not keys:
            return
        total = sum(hidden.values())
        logger.info(
            "workspaces peer %s answers again; %d no-verdict lookup(s) were "
            "not logged individually (%s)",
            peer, total,
            ", ".join(f"{r}={n}" for r, n in sorted(hidden.items())) or "none",
        )

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_no_verdict_log = _NoVerdictLog(
    window=NO_VERDICT_LOG_WINDOW_SECONDS, max_keys=NO_VERDICT_LOG_MAX_KEYS
)


@dataclass
class Membership:
    workspace_id: UUID
    user_id: UUID
    role: str


def _cache_key(workspace_id, user_id) -> str:
    return f"workspaces:membership:{workspace_id}:{user_id}"


#: Version of the structured value stored under the delegated cache keys.
DELEGATED_VERDICT_VERSION = 1

#: Field of the workspaces answers a delegated verdict requires.
CONNECTORS_FIELD = "connectors_allowed"


def _delegated_cache_key(workspace_id, user_id) -> str:
    # A different prefix, not a suffix: no workspace, user or capability
    # string can make a first-party key equal a delegated one.
    return (
        f"workspaces:membership-delegated:v{DELEGATED_VERDICT_VERSION}:"
        f"{workspace_id}:{user_id}"
    )


def _delegated_capability_cache_key(workspace_id, user_id, capability) -> str:
    return (
        f"workspaces:capability-delegated:v{DELEGATED_VERDICT_VERSION}:"
        f"{workspace_id}:{user_id}:{capability}"
    )


def _is_delegated() -> bool:
    """Is the request being served admitted under a delegated token?"""
    from stapel_core.django.jwt.delegation import current_delegation

    return current_delegation() is not None


def _read_delegated(key: str) -> tuple[bool, Optional[str]]:
    """``(hit, role)`` from a delegated cache key; anything unexpected is a miss."""
    value = cache.get(key)
    if not isinstance(value, dict) or value.get("v") != DELEGATED_VERDICT_VERSION:
        return False, None
    role = value.get("role")
    if role is None or (isinstance(role, str) and role):
        return True, role
    return False, None


def _store_delegated(key: str, role: Optional[str]) -> None:
    cache.set(
        key, {"v": DELEGATED_VERDICT_VERSION, "role": role}, CACHE_TTL_SECONDS
    )


def _connectors_allowed(body) -> Optional[bool]:
    """The answer's ``connectors_allowed`` when it is a real bool, else ``None``."""
    if not isinstance(body, dict):
        return None
    value = body.get(CONNECTORS_FIELD)
    return value if isinstance(value, bool) else None


def _json_body(resp):
    try:
        return resp.json()
    except Exception:  # not JSON: no field to read
        return None


def _no_delegated_verdict(peer: str, detail: str, *, strict: bool):
    """A delegated lookup whose answer lacks ``connectors_allowed``."""
    _no_verdict_log.report(
        peer, "connectors_field",
        f"{detail}: the answer has no boolean {CONNECTORS_FIELD} "
        "(stapel-workspaces < 0.42.0?); a delegated request gets no verdict",
    )
    if strict:
        raise WorkspaceLookupUnavailable(
            f"{detail}: no {CONNECTORS_FIELD} in the answer",
            reason="connectors_field",
        )
    return None


def _role_at_least(role: str, minimum: str) -> bool:
    try:
        return ROLE_HIERARCHY.index(role) >= ROLE_HIERARCHY.index(minimum)
    except ValueError:
        return False


#: Did the VIEW answer, or did the URL resolver? A 404 from stapel-workspaces'
#: internal API is a real answer ("that user is not a member") and carries a
#: JSON body, because DRF renders it; a 404 from Django's URL resolver carries
#: an HTML error page. Same-status/different-meaning is exactly how a
#: client/server path skew turned into "the owner is not a member of their own
#: workspace" for weeks. The rule now lives in ``stapel_core.django.peers`` so
#: every cross-service client shares it (translate's key collectors do);
#: re-exported under the historical private name for in-module callers.
_service_answered = service_answered


def _internal_get(path_suffix: str, *, method: str = "get", timeout: float = 3.0):
    """Call the workspaces internal API, discovering its mount point.

    Tries the known prefixes newest-first and remembers the one that answers,
    so a mixed-version fleet (this library ahead of, or behind, the service)
    keeps working instead of silently reading routing 404s as verdicts.
    Raises :class:`WorkspaceLookupUnavailable` when NO prefix produced an
    answer from the view.
    """
    global _resolved_prefix

    headers = {"Accept": "application/json"}
    if SERVICE_API_KEY:
        headers["X-API-KEY"] = SERVICE_API_KEY

    ordered = INTERNAL_API_PREFIXES
    if _resolved_prefix:
        ordered = (_resolved_prefix,) + tuple(
            p for p in INTERNAL_API_PREFIXES if p != _resolved_prefix
        )

    last_error: Optional[str] = None
    for prefix in ordered:
        url = f"{WORKSPACES_SERVICE_URL}{prefix}{path_suffix}"
        try:
            resp = requests.request(method, url, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            # Transport, not routing: another prefix cannot help.
            raise WorkspaceLookupUnavailable(
                f"{url}: {exc}", reason="transport"
            ) from exc
        if resp.status_code == 404 and not _service_answered(resp):
            last_error = f"{url}: 404 from the URL resolver (not the view)"
            continue  # wrong mount point — try the next one
        if prefix != _resolved_prefix:
            _resolved_prefix = prefix
            logger.info("workspaces internal API resolved at %s", prefix)
        return resp

    raise WorkspaceLookupUnavailable(
        "no known mount point for the workspaces internal API — this service "
        f"and stapel-workspaces disagree about its path ({last_error}). "
        f"Tried: {', '.join(INTERNAL_API_PREFIXES)}",
        reason="path_skew",
    )


def get_membership(workspace_id, user_id, *, strict: bool = False) -> Optional[Membership]:
    """Resolve the user's role in the workspace, or None if not a member.

    Cached briefly to avoid an HTTP roundtrip on every request.

    `strict=True` raises :class:`WorkspaceLookupUnavailable` when no verdict
    could be obtained (peer down, 5xx, path skew) instead of returning
    ``None``. Prefer it in any caller that renders `None` as HTTP 403 — see
    that exception's docstring for why. The default stays ``None`` so
    existing callers keep compiling; what changed regardless of the flag is
    that a NON-answer is never cached and never silently equated with "not a
    member".
    """
    if _is_delegated():
        return _get_delegated_membership(workspace_id, user_id, strict=strict)

    key = _cache_key(workspace_id, user_id)
    cached = cache.get(key)
    if cached is not None:
        if cached == "__none__":
            return None
        return Membership(workspace_id=workspace_id, user_id=user_id, role=cached)

    try:
        resp = _internal_get(f"/{workspace_id}/members/{user_id}")
    except WorkspaceLookupUnavailable as exc:
        _no_verdict_log.report(
            WORKSPACES_SERVICE_URL, exc.reason, f"membership lookup failed: {exc}"
        )
        if strict:
            raise
        return None

    if resp.status_code in (200, 404):
        _no_verdict_log.recovered(WORKSPACES_SERVICE_URL)
    if resp.status_code == 404:
        # The VIEW answered (see `_service_answered`) — a genuine "not a
        # member", safe to remember.
        cache.set(key, "__none__", CACHE_TTL_SECONDS)
        return None
    if resp.status_code != 200:
        reason = f"status_{resp.status_code}"
        _no_verdict_log.report(
            WORKSPACES_SERVICE_URL, reason,
            f"membership lookup returned {resp.status_code} for "
            f"{workspace_id}/{user_id}",
        )
        if strict:
            raise WorkspaceLookupUnavailable(
                f"workspaces answered {resp.status_code}", reason=reason
            )
        return None
    role = (resp.json() or {}).get("role")
    if not role:
        return None
    cache.set(key, role, CACHE_TTL_SECONDS)
    return Membership(workspace_id=workspace_id, user_id=user_id, role=role)


def _get_delegated_membership(
    workspace_id, user_id, *, strict: bool
) -> Optional[Membership]:
    """:func:`get_membership` for a request under a delegated token."""
    key = _delegated_cache_key(workspace_id, user_id)
    hit, role = _read_delegated(key)
    if hit:
        if role is None:
            return None
        return Membership(workspace_id=workspace_id, user_id=user_id, role=role)

    try:
        resp = _internal_get(f"/{workspace_id}/members/{user_id}")
    except WorkspaceLookupUnavailable as exc:
        _no_verdict_log.report(
            WORKSPACES_SERVICE_URL, exc.reason, f"membership lookup failed: {exc}"
        )
        if strict:
            raise
        return None

    if resp.status_code not in (200, 404):
        reason = f"status_{resp.status_code}"
        _no_verdict_log.report(
            WORKSPACES_SERVICE_URL, reason,
            f"membership lookup returned {resp.status_code} for "
            f"{workspace_id}/{user_id}",
        )
        if strict:
            raise WorkspaceLookupUnavailable(
                f"workspaces answered {resp.status_code}", reason=reason
            )
        return None

    body = _json_body(resp)
    allowed = _connectors_allowed(body)
    if allowed is None:
        return _no_delegated_verdict(
            WORKSPACES_SERVICE_URL,
            f"membership lookup for {workspace_id}/{user_id}",
            strict=strict,
        )
    _no_verdict_log.recovered(WORKSPACES_SERVICE_URL)
    if resp.status_code == 404 or allowed is False:
        _store_delegated(key, None)
        return None
    role = body.get("role")
    if not isinstance(role, str) or not role:
        return None
    _store_delegated(key, role)
    return Membership(workspace_id=workspace_id, user_id=user_id, role=role)


def require_role(
    workspace_id, user_id, minimum: str, *, strict: bool = True
) -> Optional[Membership]:
    """Return membership if the user has at least `minimum`, else None.

    `strict` forwards to :func:`get_membership` — with it, a lookup that
    reached no verdict raises :class:`WorkspaceLookupUnavailable` instead of
    being reported as insufficient role.

    **The default flipped to ``True`` in 0.47.0**, with
    :func:`require_capability`. The two ``require_*`` verbs are authorization
    gates: whatever they return goes straight into a 403, so a default that
    turns an outage into "insufficient role" hands the caller a fabricated
    verdict. :func:`get_membership` keeps ``strict=False`` because it is a
    *reader* with legitimate non-authorization callers (showing a role,
    deciding what to prefetch) — but any caller that renders its ``None`` as
    403 must pass ``strict=True``, as its own docstring has said since 0.31.0.
    """
    membership = get_membership(workspace_id, user_id, strict=strict)
    if membership and _role_at_least(membership.role, minimum):
        return membership
    return None


def _capability_cache_key(workspace_id, user_id, capability) -> str:
    return f"workspaces:capability:{workspace_id}:{user_id}:{capability}"


def _capability_matches(capability: str, granted: str) -> bool:
    """Match one granted capability string against the requested one.

    Supports the registry wildcards: ``"*"`` (everything) and prefix
    wildcards like ``"members.*"``.
    """
    if granted == "*" or granted == capability:
        return True
    if granted.endswith(".*"):
        return capability.startswith(granted[:-1])
    return False


def _require_capability_fallback(workspace_id, user_id, capability: str) -> Optional[Membership]:
    """Degrade path for pre-capability workspaces: membership + builtin map.

    ``strict=True``: this path exists to answer an authorization question, and
    a membership lookup that reached no verdict must not be reported here as
    "no such capability". It swallowed the exception until 0.47.0, which is how
    a workspaces outage reached a caller as a plain deny.
    """
    membership = get_membership(workspace_id, user_id, strict=True)
    if membership is None:
        return None
    granted = BUILTIN_ROLES.get(membership.role, {}).get("capabilities", [])
    if any(_capability_matches(capability, g) for g in granted):
        return membership
    return None


def require_capability(
    workspace_id, user_id, capability: str, *, strict: bool = True
) -> Optional[Membership]:
    """Return membership if the user holds *capability* in the workspace.

    Asks the ``workspaces.check_capability`` comm Function (workspaces 0.6+),
    caching the verdict briefly like :func:`get_membership`. Against an old
    workspaces deployment where the Function is not registered/routed, it
    degrades to :func:`get_membership` plus the builtin role→capability
    fallback table (custom roles are unknowable there and deny).

    Three answers, not two (0.47.0)
    -------------------------------
    * a membership → the user holds the capability;
    * ``None`` → the workspaces service said no. A verdict;
    * :class:`WorkspaceLookupUnavailable` → **the question could not be
      asked**: the provider raised, the call timed out, or the membership
      lookup behind the degrade path reached no verdict.

    Until 0.47.0 the third collapsed into the second — a ``FunctionCallError``
    was logged and ``None`` returned, and ``_require_capability_fallback``
    swallowed the lookup failure besides. Downstream that meant an
    authorization layer's ``unavailable → 503`` branch could never fire, so a
    workspaces outage rendered **403**: a user locked out by an outage and a
    user correctly refused got the same answer, and the operator watching had
    nothing to tell them apart. stapel-forms 0.3.0 could not fix it from
    outside and published the caveat in its machine-readable contract instead
    (every capability entry's ``gates.behavior``), pinning the behaviour with
    ``test_a_workspaces_outage_still_renders_403_not_503`` so the caveat would
    die with the defect. This is that death: that test is expected to go red.

    ``strict=False`` restores the old shape for a caller that genuinely wants
    an outage to read as a deny — a soft, non-authorization use of the same
    helper. It is not the default, because the default is what the caller who
    never thought about it gets, and for an authorization question that must
    be refusal-with-a-reason rather than a fabricated verdict.

    A no-verdict is never cached either way: the next call retries.

    Under a delegated token the answer must also carry ``connectors_allowed``
    (see the module docstring); the degrade path goes through
    :func:`get_membership`, which applies the same rule.
    """
    delegated = _is_delegated()
    if delegated:
        key = _delegated_capability_cache_key(workspace_id, user_id, capability)
        hit, role = _read_delegated(key)
        if hit:
            if role is None:
                return None
            return Membership(workspace_id=workspace_id, user_id=user_id, role=role)
    else:
        key = _capability_cache_key(workspace_id, user_id, capability)
        cached = cache.get(key)
        if cached is not None:
            if cached == "__deny__":
                return None
            return Membership(workspace_id=workspace_id, user_id=user_id, role=cached)

    from stapel_core.comm import call
    from stapel_core.comm.exceptions import (
        FunctionCallError,
        FunctionNotRegistered,
        FunctionRouteNotConfigured,
    )

    try:
        result = call(
            CAPABILITY_FUNCTION,
            {
                "workspace_id": str(workspace_id),
                "user_id": str(user_id),
                "capability": capability,
            },
            timeout=3.0,
        )
    except (FunctionNotRegistered, FunctionRouteNotConfigured) as exc:
        # Not an outage: the seam is absent by deployment shape, and the
        # builtin role map is a real (narrower) answer. See comm/functions.py.
        logger.debug(
            "workspaces.check_capability unavailable (%s) — degrading to "
            "membership + builtin role map", exc,
        )
        try:
            return _require_capability_fallback(workspace_id, user_id, capability)
        except WorkspaceLookupUnavailable:
            if strict:
                raise
            logger.warning(
                "workspaces membership lookup reached no verdict for %s/%s; "
                "strict=False, so this is being reported as a denial",
                workspace_id, user_id,
            )
            return None
    except FunctionCallError as exc:
        # The provider raised or the call failed: no verdict was rendered.
        # Reporting that as a denial is how an outage becomes a 403 (see the
        # docstring). Not cached — the next call retries.
        _no_verdict_log.report(
            CAPABILITY_FUNCTION, "capability_call",
            f"capability check for {workspace_id}/{user_id}: {exc}",
        )
        if strict:
            raise WorkspaceLookupUnavailable(
                f"{CAPABILITY_FUNCTION} did not render a verdict for "
                f"{workspace_id}/{user_id}: {exc}",
                reason="capability_call",
            ) from exc
        return None

    if delegated:
        connectors = _connectors_allowed(result)
        if connectors is None:
            return _no_delegated_verdict(
                CAPABILITY_FUNCTION,
                f"capability check for {workspace_id}/{user_id}",
                strict=strict,
            )
        _no_verdict_log.recovered(CAPABILITY_FUNCTION)
        role = result.get("role")
        if connectors and result.get("allowed") is True and isinstance(role, str) and role:
            _store_delegated(key, role)
            return Membership(workspace_id=workspace_id, user_id=user_id, role=role)
        _store_delegated(key, None)
        return None

    _no_verdict_log.recovered(CAPABILITY_FUNCTION)
    allowed = bool((result or {}).get("allowed"))
    role = (result or {}).get("role")
    if allowed and role:
        cache.set(key, role, CACHE_TTL_SECONDS)
        return Membership(workspace_id=workspace_id, user_id=user_id, role=role)
    cache.set(key, "__deny__", CACHE_TTL_SECONDS)
    return None


def invalidate_membership_cache(
    workspace_id, user_id, *, absence_is_normal: bool = False
) -> DropReport:
    """Forget this service's cached membership verdict; reports what it did.

    Same shape as the drops fixed in 0.47.0, found in the same sweep: it
    returned ``None`` over a cache holding an authorization answer. The cache
    is per-service (``namespace`` on the report says so), so a ``DROPPED``
    here is a measurement about this process only — a peer keeps its own copy
    until its own :data:`CACHE_TTL_SECONDS` runs out.

    *absence_is_normal* is for the membership AUTHORITY dropping on every
    write (join, provision, role change, suspension): it rarely holds a
    cached verdict of its own, so a miss there is the ordinary case and is
    logged at DEBUG instead of a warning per membership change.

    The delegated verdict for the same pair (its own key) is dropped too; the
    report describes the first-party key.
    """
    try:
        cache.delete(_delegated_cache_key(workspace_id, user_id))
    except Exception as exc:  # the first-party drop below reports the cache state
        logger.warning("could not drop the delegated membership verdict: %s", exc)
    return drop_cache_key(
        cache,
        _cache_key(workspace_id, user_id),
        what="cached workspace membership",
        namespace=service_namespace(),
        log=logger,
        hint=(
            "this cache is per-service and short-lived; a peer holds its own "
            "copy for up to CACHE_TTL_SECONDS"
        ),
        absence_is_normal=absence_is_normal,
    )


def get_or_create_personal_workspace(user_id) -> Optional[str]:
    """Call workspaces service to get-or-create the user's personal workspace.

    Returns the workspace_id string, or None on failure (non-fatal: caller
    should log and continue — missing workspace is not a hard error at
    registration time).
    """
    try:
        resp = _internal_get(
            f"/users/{user_id}/personal", method="post", timeout=5.0
        )
    except WorkspaceLookupUnavailable as exc:
        # Same path-skew blast radius as membership: this used to 404 against
        # a v1-mounted service and return None, so registration quietly
        # produced accounts with no personal workspace and logged nothing
        # that named the cause.
        logger.warning(
            "get_or_create_personal_workspace failed for user %s: %s", user_id, exc
        )
        return None
    if resp.status_code == 200:
        return resp.json().get("workspace_id")
    logger.warning(
        "get_or_create_personal_workspace: unexpected %s for user %s",
        resp.status_code,
        user_id,
    )
    return None
