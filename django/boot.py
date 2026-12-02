"""Boot gates that actually run in production.

Django runs system checks for management commands and ``runserver``. It runs
none for ``gunicorn config.wsgi:application`` — and that is exactly how every
generated Stapel project boots (stapel-tools emits
``CMD ["gunicorn", "config.wsgi:application", ...]`` and a bare
``get_wsgi_application()``). So the 0.24.0 E-gate wave — the CORS
allow-all-with-credentials refusal, the auth-backend refusal, the rest —
guarded developer laptops and CI and possibly guarded production not at all.
A gate that only fires where the damage is cheap is decoration.

The seam Django leaves open is middleware construction.
``get_wsgi_application()`` builds a ``WSGIHandler``, whose ``__init__`` calls
``load_middleware()``, which instantiates every middleware in ``MIDDLEWARE``.
Under gunicorn that happens at worker boot, before the first request. A
middleware ``__init__`` that raises ``ImproperlyConfigured`` therefore refuses
the worker the same way ``manage.py`` refuses today — at server construction,
not at import, which is what a boot gate is. ASGI/channels take the same path.

Why not ``AppConfig.ready()``, the obvious-looking alternative:

1. ``apps.populate()`` ordering — sibling apps' ``ready()`` hooks may not have
   run, so a check could read half-built state and report a finding that is
   not real.
2. It would crash ``manage.py check`` itself during setup, so the tool whose
   whole job is printing the diagnosis could never print it. That is a gate
   lying about its cause, structurally.
3. It breaks ``shell`` and ``migrate`` on the very box an operator is using to
   debug the finding.

Django runs checks after setup, per command, for exactly those reasons. This
module does not relitigate that; it joins the WSGI boot path Django left open.

On success the middleware raises ``MiddlewareNotUsed``: Django unhooks it from
the chain, so the per-request cost is zero — the gate runs once per worker.
"""
from __future__ import annotations

import logging

from django.core import checks

logger = logging.getLogger(__name__)

#: Check tags run at worker boot.
#:
#: The roster is an explicit ALLOWLIST, never "everything registered", and the
#: admission rule is: settings-only and DB-free. Installed libraries add their
#: own tags with :func:`register_boot_gate_tag`; they cannot remove these. A boot gate that needs the
#: database up is not a config gate, it is a liveness probe wearing one —
#: it would turn "Postgres is 3 seconds behind the app" into "the fleet
#: refuses to start". DB-touching checks stay in ``stapel_preflight``.
#:
#: Deliberately EXCLUDED, and why, so the next person does not "helpfully"
#: add them back: ``stapel_mounts``/``stapel_nav``/``stapel_admin`` resolve
#: URLconfs and read the admin registry — loading the URLconf from inside
#: ``load_middleware()`` is a re-entrancy trap; ``stapel_access``,
#: ``stapel_adoption`` and ``stapel_cdn`` inspect models and views;
#: ``stapel_netintel``, ``stapel_secrets`` and ``stapel_templates`` are
#: W-only, so they would never refuse a boot anyway and are better read from
#: ``manage.py check``. ``stapel_blacklist`` is settings-only too, but its
#: E001/E002 (revocation cache alias, tombstone TTL) have never refused a
#: worker; adding the tag would start refusing deployments that boot today,
#: which is a decision of its own and not taken here.
#:
#: ``stapel_config`` was on this roster and came off it: it resolves manifest
#: keys out of ``os.environ`` alone, so a deployment that supplies its secret
#: as ``DJANGO_SECRET_KEY`` and has a valid ``settings.SECRET_KEY`` is refused;
#: and it discovers the manifest by walking up from ``Path.cwd()``, so the same
#: image with the same environment answers differently depending on the
#: directory the process started in. It stays registered for ``manage.py
#: check`` / ``stapel_preflight``. It can return once required keys are
#: resolved against the settings the process actually uses and the manifest is
#: discovered explicitly rather than by cwd.
BOOT_GATE_TAGS: tuple[str, ...] = (
    # E: a backend that overrides authenticate() without declaring that it
    # verifies a credential — the shape that turned a password login into
    # "any nonempty string".
    "stapel_auth_backends",
    # E: allow-all origins combined with credentials — django-cors-headers
    # then reflects the caller's Origin.
    "stapel_cors",
    # W: an env var that is set and silently ignored. W-only, so it never
    # refuses a boot; it rides along because a worker boot is the moment an
    # operator's belief about the environment is most likely to be wrong.
    "stapel_conf",
    # E: schema validation is on but jsonschema is not importable.
    "stapel_comm",
    # E: the configured bus backend's client library is not installed.
    "stapel_bus",
    # E: a captcha backend is named but cannot be built — the shape that
    # silently degraded to "pass every token".
    "stapel_captcha",
    # E: a blanket SILENCED_SYSTEM_CHECKS line mutes a security-critical
    # check. Settings-only, and it belongs here more than anywhere: the whole
    # point is that the silencing route must not be the quiet one.
    "stapel_check_guard",
    # E: a placeholder or short SECRET_KEY, or the shipped default database
    # password. Settings-only. This is the tag that closes prodguard's
    # adoption gap — under gunicorn nothing else runs the guards, which is
    # exactly where a settings module that forgot to call them is deployed.
    "stapel_prodguard",
    # E: a configured storage root (MEDIA_ROOT / STATIC_ROOT / a file log
    # handler's directory) that this uid cannot write. Settings-only and
    # DB-free — it reads settings and makes two syscalls against the local
    # filesystem, once per worker. It belongs here more than most: the
    # failure it names is a WRITE failure, and the process that does the
    # writing is the gunicorn worker, not the management command that
    # happened to run at deploy time.
    "stapel_storage",
    # E: STAPEL_JWT_SHADOW_IDENTITY_CONFLICT is not a known mode (E003, a
    # typo that looks like a decision). Settings-only. Its W003 ("rekey", the
    # destructive mode, is active) never refuses; the middleware logs it once
    # per worker at ERROR (BOOT_ANNOUNCEMENTS).
    "stapel_shadow_identity",
    # E: delegated tokens accepted with no usable path rule, a rule that does
    # not compile, or malformed STAPEL_DELEGATION. Settings-only, DB-free:
    # it reads the setting and compiles regular expressions.
    "stapel_delegation",
)

#: Tags core keeps OFF the roster on purpose (see the note above). A library
#: cannot contribute them: each resolves URLconfs, walks models or views, or
#: would start refusing deployments that boot today.
CORE_EXCLUDED_TAGS = frozenset({
    "stapel_mounts", "stapel_nav", "stapel_admin", "stapel_access",
    "stapel_adoption", "stapel_cdn", "stapel_netintel", "stapel_secrets",
    "stapel_templates", "stapel_blacklist", "stapel_config", "stapel_mandate",
    "stapel_boot",
})

#: ``{tag: {owner, ...}}`` contributed by installed apps through
#: :func:`register_boot_gate_tag`. Additive only: core's roster is a constant.
_contributed: dict[str, set[str]] = {}

E001_BOOT_CHECK_TOUCHED_DATABASE = "stapel_core.boot.E001"


def register_boot_gate_tag(tag: str, *, owner: str) -> None:
    """Run the checks registered under *tag* at worker boot, next to core's.

    Call it from the contributing app's ``AppConfig.ready()``. The admission
    rule is core's: every check under *tag* reads settings only and touches
    no database. The boot gate enforces the database half: a contributed check
    that runs a query while the gate runs it is reported as
    ``stapel_core.boot.E001`` (which refuses the worker under ``enforce``),
    naming the check, the tag and *owner*.

    A contribution only adds: core's tags stay on the roster whatever is
    registered. A core tag is already on it (no-op); a tag core keeps off on
    purpose (:data:`CORE_EXCLUDED_TAGS`) or one of Django's own tags raises
    ``ValueError``. The same tag from the same or another owner is idempotent.
    """
    if not isinstance(tag, str) or not tag.strip() or tag != tag.strip():
        raise ValueError(f"boot-gate tag must be a non-empty string without surrounding spaces, got {tag!r}")
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError("register_boot_gate_tag needs owner= (the contributing app or library)")
    if tag in BOOT_GATE_TAGS:
        return
    django_tags = {v for k, v in vars(checks.Tags).items() if not k.startswith("_")}
    if tag in CORE_EXCLUDED_TAGS or tag in django_tags:
        raise ValueError(
            f"{tag!r} is kept off the boot roster on purpose (it is not settings-only "
            "or DB-free); it cannot be contributed"
        )
    _contributed.setdefault(tag, set()).add(owner.strip())


def contributed_boot_gate_tags() -> dict[str, tuple[str, ...]]:
    """``{tag: (owner, ...)}`` for every contributed tag, sorted."""
    return {tag: tuple(sorted(owners)) for tag, owners in sorted(_contributed.items())}


def boot_gate_tags() -> tuple[str, ...]:
    """The whole roster: :data:`BOOT_GATE_TAGS`, then contributed tags."""
    return BOOT_GATE_TAGS + tuple(contributed_boot_gate_tags())


class _DatabaseTouched(Exception):
    pass


def _run_contributed(tags) -> list:
    """Run the checks under contributed *tags* that core's run did not cover,
    each with every database connection refusing queries."""
    from contextlib import ExitStack

    from django.db import connections

    wanted, core = set(tags), set(BOOT_GATE_TAGS)
    owners = contributed_boot_gate_tags()
    findings = []
    for check in checks.registry.registry.get_checks():
        check_tags = set(getattr(check, "tags", ()))
        if not check_tags & wanted or check_tags & core:
            continue
        touched = []

        def refuse(execute, sql, params, many, context, _touched=touched):
            _touched.append(sql)
            raise _DatabaseTouched()

        try:
            with ExitStack() as stack:
                for alias in connections:
                    stack.enter_context(connections[alias].execute_wrapper(refuse))
                result = check(app_configs=None, databases=None)
        except _DatabaseTouched:
            result = []
        if touched:
            name = f"{getattr(check, '__module__', '?')}.{getattr(check, '__qualname__', check)}"
            mine = sorted(check_tags & wanted)
            by = sorted({o for t in mine for o in owners.get(t, ())})
            findings.append(checks.Error(
                f"Boot-gate check {name} (tag {', '.join(mine)}, contributed by "
                f"{', '.join(by)}) queried the database. Checks on the worker boot "
                "roster must read settings only and touch no database.",
                hint="Move the check to a tag that is not on the boot roster "
                     "(manage.py check and stapel_preflight still run it), or "
                     "make it settings-only.",
                id=E001_BOOT_CHECK_TOUCHED_DATABASE,
            ))
            continue
        findings.extend(e for e in result if not e.is_silenced())
    return findings


#: Warnings on the roster that are logged at ERROR, once per worker process,
#: with a stable key, because nothing else reads warnings under gunicorn.
#: ``{check id: log key}``.
BOOT_ANNOUNCEMENTS: dict[str, str] = {
    "stapel_core.jwt.W003": "shadow_identity_rekey_active",
    "stapel_core.jwt.W004": "shadow_refusal_memory_inert",
}

#: Announcements logged at WARNING instead of ERROR: a condition worth one
#: line per worker, not an alarm.
BOOT_ANNOUNCEMENTS_AT_WARNING = frozenset({"stapel_core.jwt.W004"})

#: Check ids already announced by this process.
_announced: set[str] = set()

# Deliberately NOT on the roster, with the reason: `stapel_mandate` resolves
# the URLconf to find the views that gate on a mandate, and loading the URLconf
# from inside `load_middleware()` is the re-entrancy trap this list already
# excludes `stapel_mounts`/`stapel_nav` for. `stapel_preflight` lifts it into
# the deploy gate instead.

#: ``"enforce"`` (default) | ``"warn"`` | ``"off"``.
BOOT_GATES_SETTING = "STAPEL_BOOT_GATES"
ENFORCE, WARN, OFF = "enforce", "warn", "off"

W001_BOOT_GATES_NOT_ENFORCED = "stapel_core.boot.W001"
W002_BOOT_GATE_MIDDLEWARE_MISSING = "stapel_core.boot.W002"

MIDDLEWARE_PATH = "stapel_core.django.boot.BootGateMiddleware"


def boot_gate_mode() -> str:
    """Read the mode, normalised. An unreadable value means enforce.

    Failing to parse the switch must not open the gate: a typo in
    ``STAPEL_BOOT_GATES`` is exactly the moment someone would otherwise ship a
    silently ungated fleet.
    """
    from django.conf import settings

    raw = getattr(settings, BOOT_GATES_SETTING, ENFORCE)
    mode = str(raw).strip().lower()
    return mode if mode in (ENFORCE, WARN, OFF) else ENFORCE


def run_boot_gates() -> list:
    """Run the allowlisted checks and return every ERROR-or-worse finding.

    Split out from the middleware so the roster is testable without building a
    WSGI handler, and so a caller (preflight, a test) can ask "what would the
    boot gate say?" without the boot gate's consequences.
    """
    return [f for f in _roster_findings() if f.level >= checks.ERROR]


def _roster_findings() -> list:
    findings = list(checks.run_checks(tags=list(BOOT_GATE_TAGS)))
    if _contributed:
        findings += _run_contributed(_contributed)
    return findings


def announce(findings) -> None:
    """Log each :data:`BOOT_ANNOUNCEMENTS` finding once per process, at ERROR
    (WARNING for :data:`BOOT_ANNOUNCEMENTS_AT_WARNING`)."""
    for finding in findings:
        key = BOOT_ANNOUNCEMENTS.get(finding.id)
        if key is None or finding.id in _announced:
            continue
        _announced.add(finding.id)
        level = (logging.WARNING if finding.id in BOOT_ANNOUNCEMENTS_AT_WARNING
                 else logging.ERROR)
        logger.log(
            level,
            "%s check=%s %s%s",
            key,
            finding.id,
            finding.msg,
            f" HINT: {finding.hint}" if finding.hint else "",
        )


def format_findings(findings) -> str:
    """Every finding, verbatim, in one refusal.

    All of them, not the first: an operator who has to redeploy to discover
    the second misconfiguration learns to distrust the gate. Message and hint
    are reproduced as the check wrote them — the gate names its causes and
    never paraphrases them.
    """
    lines = [
        f"{len(findings)} configuration error(s) refuse this worker "
        f"({BOOT_GATES_SETTING}={ENFORCE!r}):"
    ]
    for finding in findings:
        lines.append(f"  [{finding.id}] {finding.msg}")
        if finding.hint:
            lines.append(f"      HINT: {finding.hint}")
    lines.append(
        f"Run `manage.py stapel_preflight` (or `manage.py check`) to see the "
        f"same findings before deploying. Set {BOOT_GATES_SETTING}='warn' to "
        f"log instead of refusing — a stated, check-reported choice."
    )
    return "\n".join(lines)


class BootGateMiddleware:
    """Refuse a worker whose configuration an E-gate rejects.

    Placed at index 0 of ``COMMON_MIDDLEWARE`` so every project that
    instantiates that list is covered on its next core bump, with no
    entrypoint edit anywhere in the fleet.

    This middleware never handles a request. Either it raises, or it raises
    ``MiddlewareNotUsed`` and Django drops it from the chain.
    """

    def __init__(self, get_response):
        from django.core.exceptions import ImproperlyConfigured, MiddlewareNotUsed

        mode = boot_gate_mode()
        if mode == OFF:
            # Silent here on purpose — the W-check is what says it out loud,
            # in the one place an operator is already reading findings.
            raise MiddlewareNotUsed()

        everything = _roster_findings()
        announce(everything)
        findings = [f for f in everything if f.level >= checks.ERROR]
        if findings and mode == ENFORCE:
            raise ImproperlyConfigured(format_findings(findings))
        if findings:
            logger.error(
                "%s=%r: booting with %d configuration error(s) that would "
                "otherwise refuse this worker.\n%s",
                BOOT_GATES_SETTING, WARN, len(findings), format_findings(findings),
            )

        raise MiddlewareNotUsed()

    def __call__(self, request):  # pragma: no cover - unreachable by construction
        raise AssertionError(
            "BootGateMiddleware always raises MiddlewareNotUsed in __init__"
        )


@checks.register("stapel_boot")
def check_boot_gates_enforced(app_configs=None, **kwargs):
    """W001 — the boot gate is not enforcing.

    Same idiom as ``STAPEL_BLACKLIST_FAIL_OPEN``: turning a gate down is a
    legitimate stance during an incident, and a stance that becomes forgotten
    configuration is how the next incident happens. So it reports itself at
    every boot smoke.
    """
    mode = boot_gate_mode()
    if mode == ENFORCE:
        return []
    return [checks.Warning(
        f"{BOOT_GATES_SETTING}={mode!r}: configuration errors that would "
        f"refuse a worker "
        + ("are logged and ignored." if mode == WARN else "are not even checked.")
        + " Under gunicorn nothing else runs these checks, so this service can "
          "start on a configuration its own gates reject.",
        hint=f"Remove {BOOT_GATES_SETTING} (or set it to 'enforce', the "
             f"default) once the findings are fixed. `manage.py check` and "
             f"`manage.py stapel_preflight` list them.",
        id=W001_BOOT_GATES_NOT_ENFORCED,
    )]


@checks.register("stapel_boot")
def check_boot_gate_middleware_installed(app_configs=None, **kwargs):
    """W002 — a hand-rolled MIDDLEWARE that never picked up the gate.

    Projects reusing ``COMMON_MIDDLEWARE`` get this by construction; projects
    that spelled their own list get nothing and would never know. Visible in
    CI and ``manage.py check``; stapel-tools' adoption_lint carries the
    fleet-sweepable error form of the same condition.
    """
    from django.conf import settings

    middleware = list(getattr(settings, "MIDDLEWARE", None) or ())
    if MIDDLEWARE_PATH in middleware:
        return []
    return [checks.Warning(
        "MIDDLEWARE does not include BootGateMiddleware, so this project's "
        "system checks do not run under gunicorn/uvicorn — only under "
        "manage.py. A configuration its own E-gates reject will boot in "
        "production and be caught nowhere.",
        hint=f"Add {MIDDLEWARE_PATH!r} as the FIRST entry of MIDDLEWARE, or "
             f"build MIDDLEWARE from stapel_core.django.settings."
             f"COMMON_MIDDLEWARE, which already contains it.",
        id=W002_BOOT_GATE_MIDDLEWARE_MISSING,
    )]


__all__ = [
    "BOOT_ANNOUNCEMENTS",
    "BOOT_ANNOUNCEMENTS_AT_WARNING",
    "BOOT_GATE_TAGS",
    "BOOT_GATES_SETTING",
    "CORE_EXCLUDED_TAGS",
    "E001_BOOT_CHECK_TOUCHED_DATABASE",
    "BootGateMiddleware",
    "MIDDLEWARE_PATH",
    "W001_BOOT_GATES_NOT_ENFORCED",
    "W002_BOOT_GATE_MIDDLEWARE_MISSING",
    "announce",
    "boot_gate_mode",
    "boot_gate_tags",
    "contributed_boot_gate_tags",
    "register_boot_gate_tag",
    "format_findings",
    "check_boot_gate_middleware_installed",
    "check_boot_gates_enforced",
    "run_boot_gates",
]
