"""System checks: what does not compare ``X-Stapel-Expected-Account`` (tag
``stapel_expected_account``). Info only: they fail no gate, decide nothing and
never raise.

They read the default authentication classes and the class of every routed
view. Not judged: a view that chooses its authenticators itself, a plain Django
view that identifies the caller itself, a URLconf set per request, sockets.
"""
from __future__ import annotations

from typing import NamedTuple

from django.core import checks

# Imported while apps start: `.expected_account` and DRF only inside functions,
# because DRF binds its defaults when its views are imported.

I006_NOT_CHECKED = "stapel_core.jwt.I006"
I007_CLASS_BESIDE_MIDDLEWARE = "stapel_core.jwt.I007"

_LISTED = 5
_CALL = (
    "In an authentication class of your own call "
    "stapel_core.django.jwt.expected_account."
    "enforce_expected_account(request, user, self) in authenticate(), before "
    "anything is written and on every path (the user or the id; None when it "
    "recognises nobody), and set checks_expected_account = True on the class."
)
_DEFAULTS = "REST_FRAMEWORK['DEFAULT_AUTHENTICATION_CLASSES']"


class Survey(NamedTuple):
    """Dotted names, sorted."""

    #: Classes of a chain that signs in without comparing.
    silent: list
    #: The same without those that read the Django session, which the
    #: middleware has compared.
    beside_middleware: list
    #: Plain Django views under ``api``.
    plain: list
    #: What could not be read.
    unknown: list


def _name(found) -> str:
    found = found if isinstance(getattr(found, "__qualname__", None), str) else type(found)
    return f"{found.__module__}.{found.__qualname__}"


def _chain_compares(classes) -> bool:
    """Is every user that *classes* admit compared? The Django session may
    follow a class that compares: that one has judged the session's user."""
    from .expected_account import _class_compares, _reads_the_session

    compared = False
    for entry in classes:
        if _class_compares(entry):
            compared = True
        elif not (compared and _reads_the_session(entry)):
            return False
    return True


def _overrides(view, method) -> bool:
    module = getattr(getattr(view, method), "__module__", None) or ""
    return module.split(".")[0] != "rest_framework"


def _chain_of(entry):
    """The authentication classes of a routed DRF view, ``None`` when they are
    not to be read off its class."""
    view = entry.view
    initkwargs = getattr(entry.pattern.callback, "initkwargs", None) or {}
    chain = initkwargs.get("authentication_classes", view.authentication_classes)
    if (
        not isinstance(chain, (list, tuple))
        or _overrides(view, "get_authenticators")
        or _overrides(view, "initialize_request")
        # Without a class nobody is signed in, whenever that is asked.
        or (chain and _overrides(view, "perform_authentication"))
    ):
        return None
    return chain


def survey() -> Survey:
    from rest_framework.settings import api_settings

    from stapel_core.django import urlsurvey
    from stapel_core.django.contract_checks import API_SEGMENT, is_drf_view

    from .expected_account import _class_compares, _reads_the_session

    silent, beside, plain, unknown = set(), set(), set(), set()
    comparing = False

    def judge(chain):
        nonlocal comparing
        quiet = [entry for entry in chain if not _class_compares(entry)]
        comparing = comparing or len(quiet) < len(chain)
        beside.update(_name(entry) for entry in quiet if not _reads_the_session(entry))
        if not _chain_compares(chain):
            silent.update(_name(entry) for entry in quiet)

    try:
        judge(tuple(api_settings.DEFAULT_AUTHENTICATION_CLASSES))
    except Exception:
        # A path that does not import is stapel_core.drf_settings.E002.
        unknown.add(_DEFAULTS)
    try:
        for entry in urlsurvey.iter_surface():
            try:
                if is_drf_view(entry.view):
                    chain = _chain_of(entry)
                    if chain is None:
                        unknown.add(_name(entry.view))
                    else:
                        judge(chain)
                elif API_SEGMENT in urlsurvey.path_segments(
                    entry.full_path
                ) and not _name(entry.view).startswith("stapel_core."):
                    plain.add(_name(entry.view))
            except Exception:
                unknown.add(_name(entry.view))
    except Exception:
        unknown.add("the URLconf")
    if not (comparing or silent or plain or unknown):
        silent.add("no authentication class of this service")
    return Survey(sorted(silent), sorted(beside), sorted(plain), sorted(unknown))


def _listed(label, names) -> str:
    if not names:
        return ""
    more = f" and {len(names) - _LISTED} more" if len(names) > _LISTED else ""
    return f" {label}: {', '.join(names[:_LISTED])}{more}."


@checks.register("stapel_expected_account")
def check_expected_account(app_configs=None, **kwargs):
    """I006 - without ``JWTAuthMiddleware``: the service does not state that it
    checks the header, or states it and something does not compare. I007 -
    beside the middleware, an authentication class does not compare.
    """
    from django.conf import settings

    from .expected_account import STATED_SETTING, middleware_installed

    found = survey()
    unknown = _listed("Not possible to tell", found.unknown)
    if middleware_installed():
        if not (found.beside_middleware or unknown):
            return []
        return [checks.Info(
            "X-Stapel-Expected-Account is compared with the account that "
            "JWTAuthMiddleware resolves, not with a user whom an "
            "authentication class signs in by itself."
            + _listed("Classes without comparing", found.beside_middleware) + unknown,
            hint=(
                f"{_CALL} Nothing to do for a class that reads the same JWT or "
                "Django session as the middleware."
            ),
            id=I007_CLASS_BESIDE_MIDDLEWARE,
        )]

    named = (
        _listed("Classes without comparing", found.silent)
        + _listed("Plain Django views without comparing", found.plain)
        + unknown
    )
    stated = getattr(settings, STATED_SETTING, False) is True
    if stated and not named:
        return []
    return [checks.Info(
        (
            f"{STATED_SETTING} is on, and part of this service does not check "
            "X-Stapel-Expected-Account."
            if stated else
            "This service does not state that it checks "
            "X-Stapel-Expected-Account: api/version/ reports "
            "capabilities.expected_account = false."
        ) + named,
        hint=(
            "Either add stapel_core.django.jwt.middleware.JWTAuthMiddleware to "
            "MIDDLEWARE, after AuthenticationMiddleware: it covers plain "
            f"Django views too. Or: {_CALL} Then state it: {STATED_SETTING} = True."
        ),
        id=I006_NOT_CHECKED,
    )]


__all__ = [
    "I006_NOT_CHECKED",
    "I007_CLASS_BESIDE_MIDDLEWARE",
    "check_expected_account",
]
