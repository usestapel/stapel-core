"""Named deployment postures (tag ``stapel_presets``) — values plus the check
that keeps them true.

A posture is the handful of settings that decide *what kind of installation
this is*: does a person off the street get an account, and does that account
get a mandate. Until now the fleet had no artifact for it. A client's stand
carried its posture as a bespoke settings tier — sixty-five lines of product
code that re-read the mock-OTP flags from the environment, defaulting them
**on**, over a production layer that pinned them off, and silenced the two
auth checks that report exactly that combination. It was not wrong by
accident: nothing named the posture, so there was nothing to reuse and nothing
to contradict.

Two halves, and neither is useful alone
---------------------------------------
**(a) A generator of explicit values.** :func:`private_space` /
:func:`public_space` return per-namespace dicts a settings module *spreads*::

    from stapel_core.django.presets import private_space

    _preset = private_space(door="requests")
    STAPEL_POSTURE = _preset["STAPEL_POSTURE"]
    STAPEL_AUTH = {**STAPEL_AUTH, **_preset["STAPEL_AUTH"]}
    STAPEL_WORKSPACES = {**STAPEL_WORKSPACES, **_preset["STAPEL_WORKSPACES"]}

Values, not runtime indirection: they land in settings at settings-definition
time, so the fleet rule "an explicit value always wins" stays literal and an
override is a greppable line *below* the spread. There is no preset object
resolving anything per request.

**(b) A coherence check.** A preset alone is a snapshot, and a snapshot
without a drift gate goes stale silently — the product overrides one line, the
posture comes apart, and the name stays. So the invariant does not live in the
generator: :func:`check_posture_coherence` re-derives the posture from
``STAPEL_POSTURE`` (which records the preset NAME and its options, never the
values — a manifest that carried values could be edited to launder an
override) and compares it against what the deployment actually runs.

The comparison asks the running namespace, not the literal dict, whenever the
module is installed here: ``AppSettings`` applies env layering, and a posture
that an environment variable can undo is not a posture. Overriding remains
allowed — a private cloud fronted by a corporate IdP legitimately reopens
``AUTH_SSO_REGISTRATION`` — but a security-relevant override is never
*silent*: it is a :class:`~stapel_core.django.check_guard.SecurityCriticalError`
that ``SILENCED_SYSTEM_CHECKS`` cannot mute, and the only route to quiet is
``STAPEL_SECURITY_CHECK_WAIVERS = {"stapel_core.presets.E001": "why"}``, which
is reported at every boot with its reason.

What a preset does not contain
------------------------------
Secrets and environment addresses (``ALLOWED_HOSTS``, hosts, URLs, provider
credentials — those are the deployment's, and a posture that shipped them
would be wrong on its second consumer), ``INSTALLED_APPS`` (topology, not
posture), and any value it cannot justify: every key carries its reason in
:class:`PresetValue`, and a preset of settings-just-in-case is a design
document in Python.

Stage: a deployment can be production and not yet launched
----------------------------------------------------------
A stand can be run as production — public host, real TLS, real data — while
nobody has been told about it yet. On such a stand a mock channel is a
deliberate choice, not an oversight, and the only way to keep it was to
silence the library check that reports it: ``SILENCED_SYSTEM_CHECKS`` erases
the finding and records no intent, so the next reader cannot tell a decision
from a leftover.

So the posture carries a ``stage``: ``"live"`` (the default) or
``"prototype"``. It changes two things and nothing else.

* The ``prototype`` spread says **nothing** about the mock keys — they are
  absent from it, so the deployment sets them freely and
  :func:`check_posture_coherence` has nothing to compare. In ``live`` they
  stay pinned off and security-relevant, as before.
* A library check that produced an Error about a mock/console/stub channel
  passes it through :func:`stage_finding`, which downgrades it to a Warning
  carrying the same message plus the sentence that says why it is expected —
  in the ``prototype`` stage only. Undeclared or ``live``: unchanged Error.

The stage is a value in the deployment's own settings file and in the
declared manifest, so "this is a prototype" is greppable, is reported at
every boot, and stops being true the moment somebody flips it. W003 keeps it
from outliving its reason.

Retired environment variables
-----------------------------
Adopting a posture usually stops some environment variable from being read —
and the variable stays in every stand's ``.env``, looking live, telling the
operator a flag still does something. ``STAPEL_RETIRED_ENV = {name: why}``
declares those names; W002 reports each one that is actually set here. It is
the same idea as ``stapel_core.conf.W001`` (set-but-ignored variables on
``no_env`` keys), for the names a *product* used to read in its own settings
module, which no library naming convention can find.

Checks
------
E001  a security-relevant posture value is not what the declared preset says
      (``SecurityCriticalError``: waivable per id, never silenceable).
E002  ``STAPEL_POSTURE`` is malformed, names no known preset, or carries
      options the preset refuses.
W001  a posture value that is not security-relevant differs, or a
      security-relevant one moved toward safety (an open registration door
      found shut) — visibility, not judgement.
W002  a declared retired environment variable is set on this deployment and
      nothing reads it.
W003  the ``prototype`` stage is declared and nothing prototypical is on.
E004  ``STAPEL_SECURITY["SAFE_FETCH_PROTOTYPE_HOSTS"]`` is non-empty and the
      stage is not ``prototype``: a local stack's plain-http, private-address
      fetch allowance reached a deployment that has not declared itself a
      prototype. The fetcher ignores the list there; this says so at boot.
W004  the same list in the ``prototype`` stage, reported at every boot so the
      relaxation is visible and cannot outlive the stage.

What this does not catch
------------------------
* **Namespaces this process does not install.** In a split deployment the
  auth service has no ``STAPEL_WORKSPACES`` and the check can only read the
  raw dict the settings file spread; if the fragment was never spread there,
  the finding says so, but nothing here reaches across processes. The fleet
  gate is the cross-service place for that.
* **Whether the posture is the right one.** Nothing here reasons about
  whether a deployment should be private; it reports that what is declared
  and what runs have come apart.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from django.core import checks

from stapel_core.django.check_guard import (
    SecurityCriticalError,
    declare_security_critical,
)

#: The setting a project assigns from a preset's ``STAPEL_POSTURE`` entry. It
#: records the preset's NAME and OPTIONS only — the values are re-derived, so
#: this dict cannot be edited into agreement with a drifted setting.
POSTURE_SETTING = "STAPEL_POSTURE"

E001_POSTURE_VALUE_OVERRIDDEN = declare_security_critical(
    "stapel_core.presets.E001",
    "a security-relevant value of the declared deployment posture (registration"
    " doors, mandate-granting landing mode, mock one-time codes)",
)
E002_BAD_POSTURE_DECLARATION = "stapel_core.presets.E002"
W001_POSTURE_VALUE_DIFFERS = "stapel_core.presets.W001"
W002_RETIRED_ENV_SET = "stapel_core.presets.W002"
W003_PROTOTYPE_STAGE_IDLE = "stapel_core.presets.W003"
E004_PROTOTYPE_FETCH_HOSTS_NOT_PROTOTYPE = declare_security_critical(
    "stapel_core.presets.E004",
    "a plain-http, private-address fetch allowance on a deployment that has"
    " not declared the prototype stage",
)
W004_PROTOTYPE_FETCH_HOSTS = "stapel_core.presets.W004"

#: Admissible values of the ``stage`` option. ``live`` is the default for the
#: same reason ``invite_only`` is: the relaxed one has to be chosen by name.
STAGES = ("live", "prototype")

#: Appended to a finding a library check produced about a stub channel when
#: the declared stage is ``prototype``. One sentence, always the same one, so
#: a log reader learns it once.
PROTOTYPE_STAGE_NOTE = (
    "Declared posture stage is prototype: this is expected until launch. "
    'Flip the posture to stage="live" before the deployment is advertised; '
    "the same finding is then an error."
)

#: ``{env var name: why nothing reads it any more}``. Declared by the project
#: whose settings module stopped reading them.
RETIRED_ENV_SETTING = "STAPEL_RETIRED_ENV"

_ABSENT = object()


@dataclass(frozen=True)
class PresetValue:
    """One posture value, its reason, and whether an override is security news.

    ``security_relevant`` is not "this setting is about security" — it is
    "changing it away from the posture weakens the posture". It decides
    between E001 and W001, i.e. between a finding a deploy gate stops on and
    one it prints.

    ``narrower`` lists the values that move a security-relevant key toward
    safety (a registration door the posture opens, found shut). The deployment
    still differs from the name it declares, so the finding stays — as W001,
    not E001: shutting a door weakens nothing.
    """

    value: Any
    why: str
    security_relevant: bool = False
    narrower: tuple = ()


def _validate_stage(stage: str) -> str:
    if stage not in STAGES:
        raise ValueError(
            f"stage={stage!r} — admissible stages: {', '.join(STAGES)}"
        )
    return stage


# The floor both postures stand on: values that are wrong in every named
# deployment, private or public. One place, so a new preset cannot forget them.
#
# In the prototype stage the mock keys are OMITTED rather than set: a posture
# that pinned them on would be asserting something about a deployment it knows
# nothing about, and one that pinned them off would be the thing this stage
# exists to avoid. Absent means the deployment decides and the coherence check
# has nothing to compare.
def _floor(*, stage: str = "live") -> dict[str, dict[str, PresetValue]]:
    _validate_stage(stage)
    if stage != "live":
        return {"STAPEL_AUTH": {}}
    return {
        "STAPEL_AUTH": {
            "USE_MOCK_SMS_OTP": PresetValue(
                False,
                "a fixed passcode accepted for any address is not a demo "
                "convenience: the attacker does not sign up as himself, he "
                "authenticates as an existing owner's address",
                security_relevant=True,
            ),
            "USE_MOCK_EMAIL_OTP": PresetValue(
                False,
                "same hazard on the channel every account actually uses; "
                "stapel_auth.E001/E004 report exactly this pair",
                security_relevant=True,
            ),
        },
    }


def _registration(**doors: bool) -> dict[str, PresetValue]:
    """The five registration gates, each stated rather than inherited.

    Stating a default is the point: the posture must not change under the
    library's feet when a default does, and a reader of the settings file must
    be able to see which doors this installation opened.
    """
    why_open = "this posture ships registration open — the door is the posture"
    why_shut = (
        "private ships registration closed: entry is the owner's decision, "
        "not the visitor's"
    )
    return {
        f"AUTH_{name}_REGISTRATION": PresetValue(
            open_,
            why_open if open_ else why_shut,
            security_relevant=True,
            # An open door found shut narrows the posture (a deployment that
            # signs in by phone only closes the other doors with it).
            narrower=(False,) if open_ else (),
        )
        for name, open_ in doors.items()
    }


#: Doors :func:`private_space` knows. ``invite_only`` is the default because a
#: private cloud that shipped an open door by default would be one forgotten
#: argument away from being public.
PRIVATE_DOORS = ("invite_only", "requests")


def _private_spec(
    *, door: str = "invite_only", stage: str = "live", methods: Any = None,
) -> dict[str, dict[str, PresetValue]]:
    if door not in PRIVATE_DOORS:
        raise ValueError(
            f"private_space(door={door!r}) — admissible doors: "
            f"{', '.join(PRIVATE_DOORS)}"
        )
    if methods is not None:
        return _space_spec(
            methods=methods,
            door="requests" if door == "requests" else "closed",
            landing="none",
            stage=stage,
        )
    spec = _floor(stage=stage)
    spec["STAPEL_WORKSPACES"] = {
        "STREET_LANDING_MODE": PresetValue(
            "none",
            "the axis private space IS: a street signup mints no mandate, so "
            "an account off the street is harmless rather than forbidden",
            security_relevant=True,
        ),
    }
    # The requests door opens ONE method, explicitly, in the returned values —
    # so "this deployment lets anyone register" is a line in the deployment's
    # settings rather than a default nobody chose.
    spec["STAPEL_AUTH"].update(_registration(
        EMAIL=(door == "requests"),
        PHONE=False,
        OAUTH=False,
        SSO=False,
        PASSWORD=False,
    ))
    return spec


def _public_spec(
    *, stage: str = "live", methods: Any = None,
) -> dict[str, dict[str, PresetValue]]:
    if methods is not None:
        return _space_spec(methods=methods, door="open", landing="personal", stage=stage)
    spec = _floor(stage=stage)
    spec["STAPEL_WORKSPACES"] = {
        "STREET_LANDING_MODE": PresetValue(
            "personal",
            "the open shape: a street signup lands in a workspace of its own",
        ),
    }
    spec["STAPEL_AUTH"].update(_registration(
        EMAIL=True, PHONE=True, OAUTH=True, SSO=True, PASSWORD=False,
    ))
    # Password registration stays shut in BOTH postures: a self-chosen password
    # is not an address anybody verified, and no product in the fleet wants it
    # as the street door. A deployment that does say so below the spread (W001).
    return spec


#: Sign-in methods a deployment may declare. ``anonymous`` is the guest door
#: (``AUTH_ANONYMOUS``); every other name is a ``AUTH_<NAME>_LOGIN`` axis.
METHODS = (
    "email", "phone", "oauth", "sso", "password", "passkey", "magic_link", "qr",
    "anonymous",
)
#: The subset of :data:`METHODS` that also has an ``AUTH_<NAME>_REGISTRATION``.
REGISTERING_METHODS = ("email", "phone", "oauth", "sso", "password")
#: Who may register: nobody (entry by invitation), anybody who then holds no
#: mandate (a request to join), or anybody.
DOORS = ("closed", "requests", "open")
#: Where a street signup lands: nowhere (a guest until invited) or a
#: workspace of its own.
LANDINGS = ("none", "personal")
CREATE_POLICIES = ("closed", "instance_owner", "open")


def _methods(methods: Any) -> tuple[str, ...]:
    if isinstance(methods, str) or not isinstance(methods, (list, tuple, set, frozenset)):
        raise ValueError(f"methods={methods!r} — a list of: {', '.join(METHODS)}")
    unknown = sorted(set(methods) - set(METHODS))
    if unknown:
        raise ValueError(
            f"methods {unknown!r} — admissible methods: {', '.join(METHODS)}"
        )
    return tuple(sorted(set(methods)))


def _space_spec(
    *, methods: Any, door: str, landing: str, create: str | None = None,
    stage: str = "live",
) -> dict[str, dict[str, PresetValue]]:
    """The explicit deployment: methods x door x landing, every axis stated.

    Three independent questions, answered once each: *how* a person signs in
    (``methods``), *who* may register (``door``), *where* a registrant lands
    (``landing``). Everything not in ``methods`` is written ``False`` — a
    posture that stays silent about guests or SSO is one library default away
    from having them.
    """
    chosen = _methods(methods)
    if door not in DOORS:
        raise ValueError(f"door={door!r} — admissible doors: {', '.join(DOORS)}")
    if landing not in LANDINGS:
        raise ValueError(
            f"landing={landing!r} — admissible landings: {', '.join(LANDINGS)}"
        )
    if door == "requests" and landing != "none":
        raise ValueError(
            'door="requests" means an account that may only ask — it needs '
            'landing="none"; with landing="personal" every request is a '
            'workspace of its own, which is door="open"'
        )
    if create is not None and create not in CREATE_POLICIES:
        raise ValueError(
            f"create={create!r} — admissible policies: {', '.join(CREATE_POLICIES)}"
        )
    policy = create or ("open" if landing == "personal" else "closed")
    if landing == "none" and policy == "open":
        raise ValueError(
            'create="open" with landing="none": members could each mint an '
            "org the owner never agreed to (see WORKSPACE_CREATE_POLICY)"
        )

    spec = _floor(stage=stage)
    auth = spec["STAPEL_AUTH"]
    registers = door != "closed"
    for method in METHODS:
        on = method in chosen
        if method == "anonymous":
            auth["AUTH_ANONYMOUS"] = PresetValue(
                on,
                "guests are on this deployment's menu" if on else
                "no guest door: an anonymous session is an account nobody "
                "vouched for, and every endpoint a permission mistake leaves "
                "open is open to it",
                security_relevant=True,
                narrower=(False,) if on else (),
            )
            continue
        key = f"AUTH_{method.upper()}_LOGIN"
        auth[key] = PresetValue(
            on,
            f"{method} sign-in is part of this deployment's methods" if on else
            f"{method} sign-in is not one of this deployment's methods",
            security_relevant=True,
            narrower=(False,) if on else (),
        )
    for method in REGISTERING_METHODS:
        open_ = registers and method in chosen
        auth[f"AUTH_{method.upper()}_REGISTRATION"] = PresetValue(
            open_,
            f"door={door!r}: {method} registration is open" if open_ else
            f"door={door!r}: {method} registration stays shut",
            security_relevant=True,
            narrower=(False,) if open_ else (),
        )
    spec["STAPEL_WORKSPACES"] = {
        "STREET_LANDING_MODE": PresetValue(
            landing,
            "a street signup lands in a workspace of its own" if landing == "personal"
            else "a street signup mints no mandate: an account off the street "
                 "is harmless rather than forbidden",
            security_relevant=True,
        ),
        "WORKSPACE_CREATE_POLICY": PresetValue(
            policy,
            f"who may create a workspace is stated, not derived: {policy}",
            security_relevant=True,
        ),
    }
    return spec


def _flatten(name: str, options: Mapping[str, Any],
             spec: Mapping[str, Mapping[str, PresetValue]]) -> dict[str, dict]:
    values: dict[str, dict] = {
        namespace: {key: item.value for key, item in entries.items()}
        for namespace, entries in spec.items()
    }
    values[POSTURE_SETTING] = {"PRESET": name, "OPTIONS": dict(options)}
    return values


def space(
    *, methods: Any = ("email",), door: str = "closed", landing: str = "none",
    create: str | None = None, stage: str = "live",
) -> dict[str, dict]:
    """A deployment stated as three independent axes.

    ``methods`` — how a person signs in (any of :data:`METHODS`); ``door`` —
    who may register (``closed`` / ``requests`` / ``open``, see :data:`DOORS`);
    ``landing`` — where a registrant lands (``none`` / ``personal``);
    ``create`` — who may create a workspace (defaults from the landing).
    ``requests`` is "register to ask": it needs ``landing="none"``.

    Every axis is written out, so the generated values say what this
    deployment is without reading a library default, and a default that moves
    later moves nothing here. :func:`private_space` and :func:`public_space`
    are the two named shapes of this.
    """
    return _flatten(
        "space",
        {"methods": list(_methods(methods)), "door": door, "landing": landing,
         "create": create, "stage": stage},
        _space_spec(methods=methods, door=door, landing=landing, create=create, stage=stage),
    )


def private_space(
    *, door: str = "invite_only", stage: str = "live", methods: Any = None,
) -> dict[str, dict]:
    """A private cloud: registration closed, and an account that gets in holds
    no mandate until the owner grants one.

    ``door`` selects the one sanctioned way a stranger may still create an
    account: ``"invite_only"`` (none — the default) or ``"requests"``, which
    opens email registration so a visitor can ask, and only ask.

    ``stage`` says whether this deployment is launched: ``"live"`` (the
    default) or ``"prototype"``, which leaves the mock-channel keys out of the
    spread and turns the library findings about them into warnings that say
    so. See the module docstring.

    Returns ``{"STAPEL_POSTURE": ..., "STAPEL_AUTH": {...},
    "STAPEL_WORKSPACES": {...}}`` for the settings module to spread. It
    imports no module and returns no code: a posture is a composition of keys,
    which is why it can live in the core without the core depending on the
    modules that own them.
    """
    options: dict[str, Any] = {"door": door, "stage": stage}
    if methods is not None:
        options["methods"] = list(_methods(methods))
    return _flatten(
        "private_space", options, _private_spec(door=door, stage=stage, methods=methods),
    )


def public_space(*, stage: str = "live", methods: Any = None) -> dict[str, dict]:
    """A public cloud: registration open on every address-verified method, and
    a street signup lands in a personal workspace.

    The sibling of :func:`private_space`, and the reason the private default is
    safe: the two postures differ by KIND, so "open" is something a deployment
    picks by name rather than something it inherits by forgetting. ``stage``
    is the same option it is there.
    """
    options: dict[str, Any] = {"stage": stage}
    if methods is not None:
        options["methods"] = list(_methods(methods))
    return _flatten("public_space", options, _public_spec(stage=stage, methods=methods))


def _space_spec_from_options(
    *, methods: Any = ("email",), door: str = "closed", landing: str = "none",
    create: str | None = None, stage: str = "live",
) -> dict[str, dict[str, PresetValue]]:
    return _space_spec(
        methods=methods, door=door, landing=landing, create=create, stage=stage,
    )


#: Preset name → spec builder. The check re-derives from here, so a preset that
#: is not listed cannot be declared (E002).
PRESETS: dict[str, Callable[..., dict[str, dict[str, PresetValue]]]] = {
    "space": _space_spec_from_options,
    "private_space": _private_spec,
    "public_space": _public_spec,
}


def posture_spec(name: str, **options: Any) -> dict[str, dict[str, PresetValue]]:
    """The annotated spec (values + reasons) of preset *name*.

    The documentation half of the artifact: every key a posture sets, with the
    sentence that justifies it, without going through a settings module.
    """
    try:
        builder = PRESETS[name]
    except KeyError:
        raise ValueError(
            f"unknown preset {name!r} — known: {', '.join(sorted(PRESETS))}"
        ) from None
    return builder(**options)


def declared_posture() -> tuple[str, dict] | None:
    """``(preset name, options)`` this deployment declares, or ``None``.

    ``None`` means no preset is in use, and the check stays quiet: a project
    that never adopted a posture is not thereby incoherent.
    """
    from django.conf import settings

    raw = getattr(settings, POSTURE_SETTING, None)
    if not raw:
        return None
    if not isinstance(raw, dict):
        return ("", {})
    name = raw.get("PRESET")
    options = raw.get("OPTIONS") or {}
    if not isinstance(name, str) or not isinstance(options, dict):
        return ("", {})
    return (name, options)


def stage() -> str | None:
    """The stage this deployment declares, or ``None`` when no posture is.

    ``None`` and ``"live"`` are different answers to different questions —
    "nobody said" versus "somebody said launched" — and a caller that only
    wants to know whether relaxations are sanctioned treats them the same.
    A posture declared without the option reads as ``"live"``: a manifest
    that predates the option cannot thereby claim to be a prototype.
    """
    declared = declared_posture()
    if declared is None:
        return None
    _, options = declared
    value = options.get("stage", "live")
    return value if value in STAGES else "live"


def stage_finding(
    finding: checks.CheckMessage, *, warning_id: str,
) -> checks.CheckMessage:
    """An Error about a stub channel, as this deployment's stage reports it.

    Pass an Error a check has already built about a mock/console/stub
    channel. In the ``live`` stage and with no posture declared it comes back
    unchanged. In the ``prototype`` stage it comes back as a
    :class:`~django.core.checks.Warning` under *warning_id* — same message
    plus :data:`PROTOTYPE_STAGE_NOTE`, same hint, same object.

    The id mapping belongs to the caller: the error id travels on the finding
    and the warning id is named at the call site, so the pair is greppable in
    the module that owns both. This helper only decides which one applies.
    """
    if stage() != "prototype":
        return finding
    return checks.Warning(
        f"{finding.msg} {PROTOTYPE_STAGE_NOTE}",
        hint=finding.hint,
        obj=finding.obj,
        id=warning_id,
    )


def _effective(namespace: str, key: str, expected: Any = None) -> Any:
    """What this process will actually read for ``namespace[key]``.

    The owning module's ``AppSettings`` instance is asked first when it is
    installed here: it applies env layering and defaults, so a posture value an
    environment variable quietly reopened is still caught. The raw settings
    dict is the fallback — a split deployment that only spreads the fragment
    has no instance to ask, and reading the dict is reading this deployment's
    own settings, never importing another module. When the posture value
    (*expected*) is a bool, the dict is read as ``AppSettings`` reads a bool
    key (:func:`stapel_core.conf.strict_bool`), so the finding does not depend
    on whether the owning library is installed in this process; a value that
    is no boolean answer is returned as written (drift).
    """
    from stapel_core.conf import registered_settings, strict_bool

    for instance in registered_settings():
        if getattr(instance, "namespace", None) == namespace:
            try:
                value = getattr(instance, key)
            except Exception:  # pragma: no cover - unknown key on that instance
                break
            rejected = getattr(type(instance), "bool_rejected", None)
            if rejected is not None and rejected(instance, key):
                # Not a boolean answer: what was WRITTEN is the drift to
                # report, not the fallback the instance runs.
                break
            return value

    from django.conf import settings

    raw = getattr(settings, namespace, None)
    if not isinstance(raw, dict):
        return _ABSENT
    value = raw.get(key, _ABSENT)
    if isinstance(expected, bool) and value is not _ABSENT:
        # Read as AppSettings reads a bool key, so the answer does not depend
        # on whether the owning library is installed in this process.
        try:
            return strict_bool(value)
        except ValueError:
            return value
    return value


def _shown(value: Any) -> str:
    return "not set at all" if value is _ABSENT else repr(value)


def _retired_env_findings() -> list:
    """W002 — declared-retired variables that this deployment still sets.

    Only the NAME is reported, never the value: a retired variable can be a
    credential for the mechanism that was retired.
    """
    import os

    from django.conf import settings

    declared = getattr(settings, RETIRED_ENV_SETTING, None) or {}
    if not isinstance(declared, dict):
        return [checks.Error(
            f"{RETIRED_ENV_SETTING} must be a mapping of env var name -> why "
            f"nothing reads it, got {type(declared).__name__}.",
            hint=f"{RETIRED_ENV_SETTING} = {{'AUTH_USE_MOCK_EMAIL_OTP': 'the "
                 f"private posture pins mock OTP off'}}",
            id=E002_BAD_POSTURE_DECLARATION,
        )]
    return [
        checks.Warning(
            f"{name} is set in this deployment's environment and nothing "
            f"reads it: {why}",
            hint="Remove the variable from the deployment's .env. Until then "
                 "it reads as live configuration to everyone who opens that "
                 "file, and its apparent effect is not the running one.",
            id=W002_RETIRED_ENV_SET,
        )
        for name, why in sorted(declared.items())
        if isinstance(name, str) and name in os.environ
    ]


#: Keys whose truth means "a channel here is stubbed". Namespaced, read
#: through :func:`_effective` like every other posture value.
_STUB_CHANNEL_KEYS = (
    ("STAPEL_AUTH", "USE_MOCK_SMS_OTP"),
    ("STAPEL_AUTH", "USE_MOCK_EMAIL_OTP"),
)

#: Substrings of an ``EMAIL_BACKEND`` that delivers nowhere.
_STUB_EMAIL_BACKENDS = ("console", "locmem", "dummy", "filebased")


def _prototype_fetch_hosts() -> list:
    from stapel_core.security.conf import security_settings

    return list(security_settings.SAFE_FETCH_PROTOTYPE_HOSTS or [])


def _anything_is_stubbed() -> bool:
    """Is any channel on this deployment a stub, or any fetch relaxed?"""
    if _prototype_fetch_hosts():
        return True
    for namespace, key in _STUB_CHANNEL_KEYS:
        value = _effective(namespace, key, expected=False)
        if value is not _ABSENT and value:
            return True

    from django.conf import settings

    backend = str(getattr(settings, "EMAIL_BACKEND", "") or "").lower()
    return any(name in backend for name in _STUB_EMAIL_BACKENDS)


def _idle_prototype_findings() -> list:
    """W003 — the prototype stage declared over nothing prototypical.

    A prototype stage that runs on real channels costs the deployment
    nothing today and everything on the day a mock is switched back on: the
    stage is already there to excuse it. It is a Warning because a stand
    between "stubs off" and "stage flipped" is a legitimate half-hour, not a
    defect — the finding exists so the stage does not outlive its reason.

    DEBUG=False and a public ALLOWED_HOSTS are NOT part of this: a prototype
    IS production but unadvertised, and reporting that combination would be
    reporting the whole point of the stage.
    """
    if _anything_is_stubbed():
        return []
    return [checks.Warning(
        'The declared posture stage is "prototype", but nothing prototypical '
        "is on: no mock one-time-code channel is enabled and the email "
        "backend delivers for real. Either flip to live or say what is "
        "stubbed.",
        hint='Set stage="live" in the preset call now that the deployment '
             "runs on real channels — the stage is what turns the library's "
             "findings about stub channels into warnings, and one left "
             "behind will excuse the next mock switched on by accident.",
        id=W003_PROTOTYPE_STAGE_IDLE,
    )]


@checks.register("stapel_presets")
def check_prototype_fetch_hosts(app_configs=None, **kwargs):
    """E004/W004 — the fetch relaxation and the stage agree."""
    hosts = _prototype_fetch_hosts()
    if not hosts:
        return []
    declared = stage()
    if declared == "prototype":
        return [checks.Warning(
            f"STAPEL_SECURITY['SAFE_FETCH_PROTOTYPE_HOSTS'] = {hosts!r}: the "
            "guarded fetcher reaches these hosts over plain http and at "
            f"private addresses. {PROTOTYPE_STAGE_NOTE}",
            hint='Empty the list before flipping the posture to stage="live": '
                 "a live deployment fetches its object store over https.",
            id=W004_PROTOTYPE_FETCH_HOSTS,
        )]
    return [SecurityCriticalError(
        f"STAPEL_SECURITY['SAFE_FETCH_PROTOTYPE_HOSTS'] = {hosts!r}, but the "
        f"declared posture stage is {declared or 'not declared'}, not "
        "prototype. The fetcher ignores the list here, so whatever it was "
        "meant to reach is refused.",
        hint="Remove the list from this deployment's settings (it belongs to "
             "a local stack), or declare the posture with "
             'stage="prototype" if this deployment really is one.',
        id=E004_PROTOTYPE_FETCH_HOSTS_NOT_PROTOTYPE,
    )]


@checks.register("stapel_presets")
def check_posture_coherence(app_configs=None, **kwargs):
    """E001/E002/W001/W003 — declaration and behaviour agree.

    Independent of how a value arrived: the check reads the effective setting,
    so a hand-written line below the spread, a namespace that was never spread
    and an environment variable are the same finding.
    """
    from django.conf import settings

    findings: list = _retired_env_findings()
    declared = declared_posture()
    if declared is None:
        return findings
    name, options = declared
    if not name:
        findings.append(checks.Error(
            f"{POSTURE_SETTING} must be {{'PRESET': <name>, 'OPTIONS': {{...}}}} "
            f"as returned by a preset, got "
            f"{getattr(settings, POSTURE_SETTING, None)!r}.",
            hint="Assign it from the preset itself: "
                 "STAPEL_POSTURE = _preset['STAPEL_POSTURE'] — the manifest is "
                 "the preset's own output, never hand-written.",
            id=E002_BAD_POSTURE_DECLARATION,
        ))
        return findings
    try:
        spec = posture_spec(name, **options)
    except (ValueError, TypeError) as exc:
        findings.append(checks.Error(
            f"{POSTURE_SETTING} declares preset {name!r} with options "
            f"{options!r}, which the preset refuses: {exc}",
            hint="Known presets: " + ", ".join(sorted(PRESETS)) + ". The "
                 "declaration is generated by the preset call — a mismatch "
                 "means it was edited by hand or the preset changed shape.",
            id=E002_BAD_POSTURE_DECLARATION,
        ))
        return findings

    if stage() == "prototype":
        findings.extend(_idle_prototype_findings())

    for namespace, entries in spec.items():
        for key, item in entries.items():
            live = _effective(namespace, key, expected=item.value)
            if live == item.value and type(live) is type(item.value):
                continue
            message = (
                f"{namespace}['{key}'] is {_shown(live)}, but this deployment "
                f"declares the {name} posture, which sets it to "
                f"{item.value!r} — {item.why}."
            )
            narrows = any(
                live == safe and type(live) is type(safe) for safe in item.narrower
            )
            if item.security_relevant and not narrows:
                findings.append(SecurityCriticalError(
                    message,
                    hint=f"Either drop the override (the preset spread is the "
                         f"line that should win) or keep it and say why: "
                         f"STAPEL_SECURITY_CHECK_WAIVERS = "
                         f"{{{E001_POSTURE_VALUE_OVERRIDDEN!r}: 'why this "
                         f"deployment is different'}}. A posture may be "
                         f"departed from; it may not be departed from quietly.",
                    id=E001_POSTURE_VALUE_OVERRIDDEN,
                ))
            else:
                findings.append(checks.Warning(
                    message,
                    hint="Nothing to fix if the override is deliberate — this "
                         "finding exists so the posture's name and the "
                         "deployment's behaviour cannot disagree unnoticed.",
                    id=W001_POSTURE_VALUE_DIFFERS,
                ))
    return findings


__all__ = [
    "E004_PROTOTYPE_FETCH_HOSTS_NOT_PROTOTYPE",
    "W004_PROTOTYPE_FETCH_HOSTS",
    "check_prototype_fetch_hosts",
    "E001_POSTURE_VALUE_OVERRIDDEN",
    "E002_BAD_POSTURE_DECLARATION",
    "W001_POSTURE_VALUE_DIFFERS",
    "W002_RETIRED_ENV_SET",
    "W003_PROTOTYPE_STAGE_IDLE",
    "POSTURE_SETTING",
    "PROTOTYPE_STAGE_NOTE",
    "RETIRED_ENV_SETTING",
    "PRESETS",
    "PRIVATE_DOORS",
    "STAGES",
    "PresetValue",
    "check_posture_coherence",
    "declared_posture",
    "posture_spec",
    "private_space",
    "public_space",
    "space",
    "METHODS",
    "DOORS",
    "LANDINGS",
    "stage",
    "stage_finding",
]
