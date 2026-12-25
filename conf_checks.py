"""System checks over the AppSettings namespaces: env vars that lie.

W001 — an environment variable that is set and silently ignored.
E002 — an environment variable supplying a container-shaped setting.
E003 — an environment variable outside its key's declared vocabulary.
W002 — an environment variable that does not parse as its key's int/float type.
E004 — an environment variable for a boolean that is not a boolean word.
E005 — a settings-module value for a boolean that is not a boolean answer.


A key in ``import_strings`` names the class the process imports and runs, so
``AppSettings`` stopped consulting the environment for it. That is the safe
behaviour, and it is a SILENT one: a deployment that used to select an
implementation with a bare env var now runs the settings value or the default,
with no error and no log line — the operator's belief about which code is on
the privileged path is simply wrong, and nothing says so.

The upgrade note could only offer "grep your manifests". This is the same
obligation as a mechanism: ``manage.py check`` names the variable.

W001 is a Warning, not an Error: the process is running the safe
implementation; what is broken is the operator's intent, and blocking a deploy
over a stray env var would punish the safe state. The others are Errors because
the process is NOT running what the operator wrote (see each check).
"""
from __future__ import annotations

from django.core import checks

W001_ENV_VAR_IGNORED = "stapel_core.conf.W001"
E002_STRUCTURED_ENV_VAR = "stapel_core.conf.E002"
E003_ENV_ENUM_REJECTED = "stapel_core.conf.E003"
W002_SCALAR_ENV_VAR = "stapel_core.conf.W002"
E004_BOOL_ENV_VAR = "stapel_core.conf.E004"
E005_BOOL_SETTING = "stapel_core.conf.E005"


#: Why the key is closed, in the two vocabularies the rule actually has.
#: The warning must not over-claim: a policy key does not name a class, and
#: telling an operator it does sends them looking for a dotted path that was
#: never there.
_CAUSE = {
    "class": (
        "names the class the process loads, so it is never read from the "
        "environment"
    ),
    "policy": (
        "is declared no_env — its name is generic enough that a stray "
        "same-named variable could silently change a trust or security "
        "decision, so the environment step is closed for it"
    ),
}


def _hint(namespace: str, key: str, family: str) -> str:
    reopen = (
        f"add {key!r} to env_overridable= in that namespace's AppSettings "
        f"declaration (and remove it from no_env= if listed there)"
        if family == "class"
        else f"remove {key!r} from no_env= in that namespace's AppSettings "
             f"declaration"
    )
    return (
        f"Move the value into the {namespace} dict in your settings module "
        f"(recommended), or — if this deployment really must take this key "
        f"from the environment — {reopen}. Unsetting the variable also "
        f"clears this warning."
    )


@checks.register("stapel_conf")
def check_ignored_env_vars(app_configs=None, **kwargs):
    from .conf import registered_settings

    warnings = []
    seen: set[tuple[str, str]] = set()
    for app_settings in registered_settings():
        for key, env_name, family in app_settings.ignored_env_vars():
            # A namespace can be constructed more than once in a process
            # (reloads, test doubles); the operator needs the finding once.
            if (app_settings.namespace, env_name) in seen:
                continue
            seen.add((app_settings.namespace, env_name))
            warnings.append(checks.Warning(
                f"Environment variable {env_name} is set but ignored: "
                f"{app_settings.namespace}[{key!r}] {_CAUSE[family]}. This "
                "service is running the settings value or the default instead "
                "of what that variable says.",
                hint=_hint(app_settings.namespace, key, family),
                id=W001_ENV_VAR_IGNORED,
            ))
    return warnings


@checks.register("stapel_conf")
def check_structured_env_vars(app_configs=None, **kwargs):
    """E002 — a container-shaped setting is being supplied as a bare string.

    ``AppSettings._raw`` refuses such a value the moment the key is read, but
    "the moment the key is read" can be days into a deployment, or never for a
    code path nobody exercises. The whole incident class this repo is closing
    is a misconfiguration that stayed silent because nothing asked at boot, so
    the walk happens at ``manage.py check`` time too.

    An empty or whitespace-only value is not a value: ``_raw`` skips it, and it
    is not reported.

    Error, not warning: unlike W001 the process is NOT running a safe value.
    It is running whatever ``"auth,profiles"`` iterates to — twelve owners
    named after single characters — and every downstream type check passes.
    """
    from .conf import registered_settings

    errors = []
    seen: set[tuple[str, str]] = set()
    for app_settings in registered_settings():
        for key, env_name in app_settings.structured_env_vars():
            if (app_settings.namespace, env_name) in seen:
                continue
            seen.add((app_settings.namespace, env_name))
            shape = type(app_settings.defaults[key]).__name__
            errors.append(checks.Error(
                f"Environment variable {env_name} is set, but "
                f"{app_settings.namespace}[{key!r}] is declared as a {shape}. "
                "A bare environment string is not one: iterating it yields its "
                "CHARACTERS, and since every character is a str the value "
                "passes downstream type checks as a list of nonsense.",
                hint=(
                    f"Move the value into the {app_settings.namespace} dict in "
                    f"your settings module, or unset {env_name}. This key is "
                    "deliberately not parsed from the environment: any format "
                    "chosen here would be wrong for the container values these "
                    "keys legally hold (a list whose entries may be dicts)."
                ),
                id=E002_STRUCTURED_ENV_VAR,
            ))
    return errors


@checks.register("stapel_conf")
def check_env_enum_values(app_configs=None, **kwargs):
    """E003 — an env var set to a value its key's vocabulary does not contain.

    ``env_enum`` keys are the ones where the environment IS allowed to choose,
    among the short names the library ships. That makes a wrong value a
    different animal from W001's stray variable: the operator was told this
    one works, so silence here would be the documented-surface-that-lies
    defect all over again, one layer in.

    Error, not warning, and for the reason W001 is not: the process will NOT
    quietly run a safe value. ``_raw`` raises the moment the key is read — but
    on a notifications service that moment is the first passcode after a
    green-looking deploy, which is exactly the "found in production" shape
    these checks exist to move to boot time.
    """
    from .conf import registered_settings

    errors = []
    seen: set[tuple[str, str]] = set()
    for app_settings in registered_settings():
        for key, env_name, raw, vocabulary in app_settings.rejected_env_enum_vars():
            if (app_settings.namespace, env_name) in seen:
                continue
            seen.add((app_settings.namespace, env_name))
            dotted = "." in raw
            errors.append(checks.Error(
                f"Environment variable {env_name}={raw!r} is not an accepted "
                f"value for {app_settings.namespace}[{key!r}]. "
                + (
                    "A dotted import path may only be set in the settings "
                    "module: naming new code to import is a trust decision, "
                    "and anything able to set a variable in this process's "
                    "environment would otherwise choose the class on the "
                    "privileged path."
                    if dotted else
                    f"Accepted names: {', '.join(sorted(vocabulary))}."
                ),
                hint=(
                    f"Set {env_name} to one of "
                    f"{', '.join(sorted(vocabulary))}, or put the value in the "
                    f"{app_settings.namespace} dict in your settings module "
                    f"(the only place a dotted path is accepted), or unset "
                    f"{env_name}."
                ),
                id=E003_ENV_ENUM_REJECTED,
            ))
    return errors


@checks.register("stapel_conf")
def check_scalar_env_vars(app_configs=None, **kwargs):
    """W002 / E004 — an env var for a scalar key that does not parse as one.

    ``AppSettings._raw`` reads such a variable in the default's type.

    W002 (int/float): the value reaches the library as a bare string, where a
    comparison raises. Warning, not error: keys a library parses itself are
    declared ``env_raw`` and never reported, and an undeclared word may still
    be one the library understands.

    E004 (bool): the process runs the declared default, so a word meant as
    "off" for a gate that defaults to on keeps it on, and a word meant as "on"
    for a hatch that defaults to off keeps it shut. Error, because the
    operator's intent is not what runs, and only a recognised word can say
    what they meant. The same rule covers variables read with
    :func:`stapel_core.conf.env_bool` outside any namespace. A blank value is
    "unset" and is never reported.
    """
    from .conf import registered_settings, rejected_env_bools, rejected_env_numbers

    found = []
    seen: set[tuple[str, str]] = set()
    for app_settings in registered_settings():
        for key, env_name, raw, kind in app_settings.rejected_scalar_env_vars():
            if (app_settings.namespace, env_name) in seen:
                continue
            seen.add((app_settings.namespace, env_name))
            target = f"{app_settings.namespace}[{key!r}]"
            if kind == "bool":
                found.append(_bool_error(
                    env_name, raw, target, app_settings.defaults[key],
                    f"put the value in the {app_settings.namespace} dict in "
                    f"your settings module, or unset {env_name}",
                ))
                continue
            found.append(checks.Warning(
                f"Environment variable {env_name}={raw!r} does not parse as a "
                f"{kind}, the declared type of {target}; "
                f"the library receives the bare string.",
                hint=(
                    f"Set {env_name} to a {kind} value, put the value in the "
                    f"{app_settings.namespace} dict in your settings module, "
                    f"or unset {env_name}."
                ),
                id=W002_SCALAR_ENV_VAR,
            ))
    for env_name, raw, default in rejected_env_numbers():
        found.append(checks.Warning(
            f"Environment variable {env_name}={raw!r} does not parse as a "
            f"{type(default).__name__}; the setting it sets runs its default "
            f"({default!r}) instead.",
            hint=f"Set {env_name} to a number, or unset it. A blank value means unset.",
            id=W002_SCALAR_ENV_VAR,
        ))
    for env_name, raw, fallback in rejected_env_bools():
        found.append(_bool_error(
            env_name, raw, "the Django setting", fallback,
            f"or unset {env_name}",
        ))
    return found


@checks.register("stapel_conf")
def check_settings_bools(app_configs=None, **kwargs):
    """E005 — a bool key set in the settings module to a non-boolean.

    ``AppSettings`` reads the ``STAPEL_<MOD>`` dict and flat settings of a
    bool-declared key with :func:`stapel_core.conf.strict_bool`: ``"false"``
    is False, ``None``/blank are False. A value that is no boolean answer
    runs the declared default (``False`` on a surface axis), which is not
    what the operator wrote, so it is an Error. The value is shown only when
    it is a small number or a short word (:func:`stapel_core.conf.describe_value`).
    """
    from .conf import describe_value, registered_settings

    found = []
    seen: set[tuple[str, str]] = set()
    for app_settings in registered_settings():
        for key, where, value in app_settings.rejected_settings_bools():
            if (app_settings.namespace, key) in seen:
                continue
            seen.add((app_settings.namespace, key))
            if key in app_settings.fail_closed:
                effect = "It reads as False: a URL surface it gates stays closed."
            else:
                effect = f"It runs its declared default ({app_settings.defaults[key]!r})."
            if key in app_settings.literal_bools:
                hint = (
                    f"{key} takes only a real True or False (no words): it opens "
                    "a trust hatch only on a literal True."
                )
            else:
                hint = (
                    "Set True/False, or one of 1/true/yes/on, 0/false/no/off. "
                    "Parse an environment value in the settings module with "
                    "stapel_core.conf.env_bool."
                )
            found.append(checks.Error(
                f"{app_settings.namespace}.{key} is set ({where}) to "
                f"{describe_value(value)}, which is not a boolean. {effect}",
                hint=hint,
                id=E005_BOOL_SETTING,
            ))
    return found


def _bool_error(env_name, raw, target, fallback, alternative):
    return checks.Error(
        f"Environment variable {env_name}={raw!r} is not a boolean word, so "
        f"{target} it sets runs its default ({fallback!r}) instead.",
        hint=(
            f"Set {env_name} to true/false, 1/0, yes/no or on/off, "
            f"{alternative}. A blank value means unset."
        ),
        id=E004_BOOL_ENV_VAR,
    )


__all__ = [
    "E002_STRUCTURED_ENV_VAR",
    "E003_ENV_ENUM_REJECTED",
    "E004_BOOL_ENV_VAR",
    "E005_BOOL_SETTING",
    "W001_ENV_VAR_IGNORED",
    "W002_SCALAR_ENV_VAR",
    "check_env_enum_values",
    "check_ignored_env_vars",
    "check_scalar_env_vars",
    "check_settings_bools",
    "check_structured_env_vars",
]
