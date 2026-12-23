"""Settings reads made while the host's settings modules are still executing.

A host settings module may call library code (a beat-schedule helper, say) that
reads configuration. ``django.conf.settings`` cannot answer such a read. Asked
then, Django builds its settings object from the module named by
``DJANGO_SETTINGS_MODULE`` as it is at that moment, and in a layered layout
(``stand.py`` starts with ``from .base import *``) that module is still empty
while ``base.py`` runs, whatever ``base.py`` has already defined.

``AppSettings`` therefore treats an early read as unreliable. It is answered
from the globals of the settings layers executing now, never cached, warned
about once per call site, and recorded. :func:`verify_early_reads` compares
every record with the final settings when the core app becomes ready.
"""
from __future__ import annotations

import logging
import os
import sys
import warnings
from typing import Any, NamedTuple

MISSING = object()

logger = logging.getLogger(__name__)

#: ``STAPEL_CORE[ESCAPE_KEY] = "warn"`` turns the startup errors into log lines.
ESCAPE_KEY = "EARLY_SETTINGS_READ"


class EarlySettingsReadWarning(RuntimeWarning):
    """A library setting was read before the host settings finished loading."""


class Layer(NamedTuple):
    """A settings module that is executing on this thread's stack."""

    names: dict
    filename: str
    lineno: int


class EarlyRead(NamedTuple):
    owner: Any
    key: str
    value: Any
    snapshot: Any
    site: str
    reader: str


_reads: list[EarlyRead] = []
_warned: set[tuple[str, str]] = set()


def _settings_module():
    return sys.modules.get(os.environ.get("DJANGO_SETTINGS_MODULE") or "")


def _top_package(names: dict) -> str:
    return (names.get("__package__") or "").partition(".")[0]


def loading_layers() -> list[Layer] | None:
    """The settings layers executing now, innermost first; ``None`` when the
    settings module is not executing on this thread.

    A layer is a module body between the read and the settings module's own
    body that belongs to the same top-level package. Library modules imported
    from a layer are left out: their constants are not the host's settings.
    """
    module = _settings_module()
    if module is None:
        return None
    root = vars(module)
    package = _top_package(root)
    layers = []
    frame = sys._getframe(1)
    while frame is not None:
        if frame.f_code.co_name == "<module>":
            names = frame.f_globals
            if names is root or _top_package(names) == package:
                layers.append(Layer(names, frame.f_code.co_filename, frame.f_lineno))
            if names is root:
                return layers
        frame = frame.f_back
    return None


def host_setting(name: str, default: Any = MISSING) -> Any:
    """Setting *name* as the host has it now, without making Django build its
    settings object from a module that is still executing."""
    layers = loading_layers()
    if layers is None:
        from django.conf import settings

        return getattr(settings, name, default)
    if not name.isupper():
        return default
    for layer in layers:
        if name in layer.names:
            return layer.names[name]
    from django.conf import global_settings

    return getattr(global_settings, name, default)


def _snapshot(value: Any) -> Any:
    """*value* with its containers copied, so a later in-place edit shows."""
    if isinstance(value, dict):
        return {k: _snapshot(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_snapshot(v) for v in value]
    if isinstance(value, set):
        return set(value)
    return value


def _reader() -> str:
    """``file:line`` of the code that read the attribute."""
    frame = sys._getframe(1)
    while frame is not None:
        inside = frame.f_globals.get("__name__") in (__name__, "stapel_core.conf")
        if not inside and frame.f_code.co_name not in ("__getattr__", "_raw"):
            return f"{frame.f_code.co_filename}:{frame.f_lineno}"
        frame = frame.f_back
    return "unknown"


class SettingsCache(dict):
    """An ``AppSettings`` value cache that drops writes made during loading.

    Subclasses store resolved values themselves, so the rule sits on the write
    and not in ``AppSettings.__getattr__``. The record keeps the unresolved
    value: an import string or a value turned into objects is compared as the
    host wrote it.
    """

    def __init__(self, owner_ref):
        super().__init__()
        self._owner_ref = owner_ref

    def __setitem__(self, key: str, value: Any) -> None:
        layers = loading_layers()
        if layers is None:
            super().__setitem__(key, value)
            return
        owner = self._owner_ref()
        site = f"{layers[0].filename}:{layers[0].lineno}"
        if any(r.owner is owner and r.key == key and r.site == site for r in _reads):
            return
        reader = _reader()
        raw = owner._raw(key)
        _reads.append(EarlyRead(owner, key, raw, _snapshot(raw), site, reader))
        if (owner.namespace, site) in _warned:
            return
        _warned.add((owner.namespace, site))
        warnings.warn_explicit(
            f"{owner.namespace}[{key!r}] was read (by {reader}) while the "
            "settings were still loading; the value may not be the final one. "
            "Pass the value explicitly, or make the call at the end of the "
            "module DJANGO_SETTINGS_MODULE names.",
            EarlySettingsReadWarning,
            layers[0].filename,
            layers[0].lineno,
        )


def _changed(read: EarlyRead) -> bool:
    """Is the final value another one than the caller got?

    A container edited in place is the caller's own object, so it is not
    another value; whether the caller derived something from its earlier
    content cannot be known, hence a log line and no refusal.
    """
    try:
        final = read.owner._raw(read.key)
        if final == read.snapshot:
            return False
    except Exception:
        return True
    if final is not read.value:
        return True
    logger.warning(
        "%s[%r] was read at %s (by %s) before the settings finished loading "
        "and edited in place afterwards; anything computed from it there "
        "uses the earlier content.",
        read.owner.namespace, read.key, read.site, read.reader,
    )
    return False


def _names_django_lacks() -> list[str]:
    """Settings the settings module defines and ``django.conf.settings`` never
    copied: Django read the module before it had finished."""
    from django.conf import settings

    module = _settings_module()
    if module is None or settings.SETTINGS_MODULE != module.__name__:
        return []
    return sorted(
        name for name in vars(module)
        if name.isupper() and not settings.is_overridden(name)
    )


def _escape_hatch_open() -> bool:
    # The module first: a partial django.conf.settings may lack STAPEL_CORE.
    core = getattr(_settings_module(), "STAPEL_CORE", None)
    if core is None:
        core = host_setting("STAPEL_CORE", None)
    return isinstance(core, dict) and core.get(ESCAPE_KEY) == "warn"


def verify_early_reads() -> None:
    """Refuse to start when code acted on settings that were not final.

    Raises ``ImproperlyConfigured`` when an early read differs from the final
    value, or when ``django.conf.settings`` lacks names its module defines.
    Messages name keys and locations, never values.
    """
    from django.core.exceptions import ImproperlyConfigured

    reads, _reads[:] = list(_reads), []
    problems = [
        f"{r.owner.namespace}[{r.key!r}] was read at {r.site} (by {r.reader}) "
        "before the settings finished loading, and its final value is "
        "different: the caller acted on a value this deployment does not have. "
        "Pass the value explicitly, or make that call at the end of the module "
        "DJANGO_SETTINGS_MODULE names."
        for r in reads if _changed(r)
    ]
    lacking = _names_django_lacks()
    if lacking:
        problems.append(
            f"django.conf.settings lacks {', '.join(lacking)}, which "
            f"{os.environ['DJANGO_SETTINGS_MODULE']} defines: the module was "
            "imported directly and something it imports used "
            "django.conf.settings before it finished. Import "
            "django.conf.settings instead of the settings module, or remove "
            "the early use."
        )
    if not problems:
        return
    if _escape_hatch_open():
        for problem in problems:
            logger.error("%s", problem)
        return
    raise ImproperlyConfigured(
        "\n".join(problems)
        + f'\nSTAPEL_CORE = {{"{ESCAPE_KEY}": "warn"}} logs this instead of '
        "refusing to start."
    )
