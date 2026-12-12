"""Config-gated URL surface (tag ``stapel_surface``).

A library's configuration says which doors exist: which sign-in methods, which
admin APIs, whether guests are welcome. Until now the HTTP surface did not
follow it. ``include("stapel_auth.urls")`` mounted every route and left the
"is this enabled" question to the view, so a deployment that turned anonymous
sign-in off still served ``POST /anonymous/`` (a 403 that confirms the route
exists), still listed it in Swagger, and still carried it as one more
endpoint for a permission mistake to expose.

This module is the one mechanism every library uses to make the surface follow
the configuration:

* :func:`gated_urls` returns a block's ``patterns`` when its flags are on and
  ``[]`` when they are off — the route does not exist, so it answers 404 and
  drf-spectacular never sees it;
* every block is recorded in :data:`SURFACE_REGISTRY` whether or not it is
  mounted (the registry describes the full surface, not the current config),
  which is what the capability emitter, the OpenAPI hook and the checks read;
* a block with no flags is **always on**, and says why: the reason is part of
  the declaration, so "unconditional" is a decision somebody wrote down.

The view-level check stays (defence in depth). It is no longer the only layer.

Evaluation time
---------------
Flags are read when the URLconf is imported. A settings change after that does
not move the surface; tests use :func:`reload` to rebuild it.

Checks
------
E001  a ``sensitive`` block is mounted although none of its flags is on
      (``SecurityCriticalError``: waivable per id, never silenceable).
W001  any other block is mounted although none of its flags is on.

Outside the canon
-----------------
``outside_canon="<reason>"`` declares a block whose routes cannot live under
the module's ``api/``/``swagger/``/``admin/``/``schema`` sub-surfaces (a
protocol that fixes its own paths, e.g. an OAuth authorisation server's
``/.well-known/...``). ``stapel_core.mounts.E004`` skips exactly that block's
patterns and lists each one as ``stapel_core.mounts.I001`` with the reason.
"""
from __future__ import annotations

import importlib
from typing import Any, NamedTuple

from django.core import checks

from stapel_core.django.check_guard import (
    SecurityCriticalError,
    declare_security_critical,
)

E001_SENSITIVE_BLOCK_MOUNTED_OFF = declare_security_critical(
    "stapel_core.surface.E001",
    "a sensitive URL block (guest sign-in, service keys, admin API, token "
    "introspection, SSO administration) is mounted while its configuration "
    "says it is off",
)
W001_BLOCK_MOUNTED_OFF = "stapel_core.surface.W001"


class SurfaceBlock(NamedTuple):
    """One gated block of URL patterns.

    ``flags`` compose with OR: the block is mounted while ANY flag is on and
    disappears only when ALL are off. Empty ``flags`` means always on, and
    ``reason`` then says why. A non-empty ``outside_canon`` is the reason the
    block's routes live outside the module's canonical sub-surfaces.
    """

    name: str
    flags: tuple
    patterns: tuple
    settings: Any
    sensitive: bool
    reason: str
    mounted: bool
    outside_canon: str = ""


#: ``{block name: SurfaceBlock}``. Names are ``<module>.<block>``. Populated as
#: the URLconf is built; the last build wins.
SURFACE_REGISTRY: dict[str, SurfaceBlock] = {}


def flags_on(settings: Any, flags: tuple) -> bool:
    """Is the block's configuration on? No flags = always on."""
    if not flags:
        return True
    return any(bool(getattr(settings, flag)) for flag in flags)


def gated_urls(
    name: str,
    flags: tuple | list,
    patterns: list | tuple,
    *,
    settings: Any,
    enabled: bool | None = None,
    sensitive: bool = False,
    reason: str = "",
    outside_canon: str = "",
) -> list:
    """Register a block and return its patterns, or ``[]`` when it is off.

    ``settings`` is the module's settings object (anything ``getattr`` can read
    a flag from — an ``AppSettings`` instance). ``enabled`` overrides the flags
    for a host that assembles its own URLconf: ``True`` mounts, ``False`` does
    not, ``None`` consults the configuration.

    A block with no flags must carry a ``reason`` — an unconditional mount is a
    decision, and the next reader should not have to guess it.

    ``outside_canon`` exempts exactly these patterns from
    ``stapel_core.mounts.E004`` (module surface containment); the value is the
    human reason, it may not be blank, and the check lists it (``I001``).
    Every other pattern of the same module is still checked.
    """
    flags = tuple(flags)
    if not isinstance(outside_canon, str):
        raise TypeError(f"{name}: outside_canon is the reason, a string")
    if outside_canon and not outside_canon.strip():
        raise ValueError(
            f"{name}: outside_canon needs a reason that says why these routes "
            "cannot live under the module's api/swagger/admin/schema paths"
        )
    if not flags and not reason:
        raise ValueError(
            f"{name}: an always-on block has to say why (reason=...); "
            "otherwise give it the flag that turns it off"
        )
    mounted = bool(enabled) if enabled is not None else flags_on(settings, flags)
    SURFACE_REGISTRY[name] = SurfaceBlock(
        name, flags, tuple(patterns), settings, sensitive, reason, mounted,
        outside_canon.strip(),
    )
    return list(patterns) if mounted else []


def reload(urlconf: str | None = None) -> None:
    """Rebuild the surface: clear the registry and reload the URLconf.

    For tests and for a process that changed its settings on purpose. Reloads
    ``urlconf`` (default: ``settings.ROOT_URLCONF``) together with every
    already-imported module that registers blocks.
    """
    from django.conf import settings as django_settings
    from django.urls import clear_url_caches

    SURFACE_REGISTRY.clear()
    root = urlconf or django_settings.ROOT_URLCONF
    import sys

    for module_name in list(sys.modules):
        if module_name == root or (
            module_name.endswith(".urls") or ".urls_" in module_name
        ):
            module = sys.modules.get(module_name)
            if module is not None:
                try:
                    importlib.reload(module)
                except Exception:  # noqa: BLE001 - a module that cannot reload keeps its old patterns
                    pass
    clear_url_caches()


def mounted_names() -> frozenset[str]:
    """Names of the blocks currently mounted."""
    return frozenset(name for name, block in SURFACE_REGISTRY.items() if block.mounted)


def outside_canon_patterns() -> dict[int, SurfaceBlock]:
    """``{id(leaf URLPattern): block}`` for every mounted ``outside_canon`` block.

    Keyed by object identity: ``include()`` and a path prefix wrap a block's
    patterns in resolvers but never copy the leaf ``URLPattern`` objects, so
    the ones the resolver serves are the ones registered here. The registry
    holds a reference to each, so the ids stay valid while it does.
    """
    from stapel_core.django.urlsurvey import iter_url_patterns

    exempt: dict[int, SurfaceBlock] = {}
    for block in SURFACE_REGISTRY.values():
        if block.mounted and block.outside_canon:
            for _, pattern in iter_url_patterns(block.patterns):
                exempt[id(pattern)] = block
    return exempt


@checks.register("stapel_surface")
def check_surface(app_configs=None, **kwargs):
    """E001/W001 — a block is mounted although its configuration says off."""
    # The URLconf registers blocks as it is imported; make sure it was.
    try:
        from django.conf import settings as django_settings
        from django.urls import get_resolver

        if getattr(django_settings, "ROOT_URLCONF", None):
            get_resolver().url_patterns  # noqa: B018 - imports the URLconf
    except Exception:  # noqa: BLE001 - a broken URLconf is another check's finding
        return []
    findings = []
    for block in SURFACE_REGISTRY.values():
        if not block.mounted or not block.flags:
            continue
        if flags_on(block.settings, block.flags):
            continue
        message = (
            f"URL block {block.name!r} is mounted, but none of its flags "
            f"({', '.join(block.flags)}) is on: the routes answer and appear in "
            "the OpenAPI schema although the configuration turned them off."
        )
        hint = (
            "Mount it through gated_urls(...) with enabled=None so the flags "
            "decide, or turn the flag on if the surface is meant to exist."
        )
        if block.sensitive:
            findings.append(SecurityCriticalError(
                message, hint=hint, id=E001_SENSITIVE_BLOCK_MOUNTED_OFF
            ))
        else:
            findings.append(checks.Warning(message, hint=hint, id=W001_BLOCK_MOUNTED_OFF))
    return findings
