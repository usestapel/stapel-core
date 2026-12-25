"""System check for cookie-carried JWT sessions (tag ``stapel_jwt_cookie``)."""
from __future__ import annotations

from django.core import checks

W005_COOKIE_CSRF_OFF = "stapel_core.jwt.W005"


def _names_subclass(entries, base) -> bool:
    """Does one of *entries*, classes or dotted paths, resolve to *base* or a
    subclass? One that cannot be imported is reported elsewhere."""
    from django.utils.module_loading import import_string

    for entry in entries or ():
        try:
            found = import_string(entry) if isinstance(entry, str) else entry
        except Exception:
            continue
        if isinstance(found, type) and issubclass(found, base):
            return True
    return False


def _reads_jwt_cookies() -> bool:
    from django.conf import settings

    from .authentication import JWTCookieAuthentication
    from .middleware import JWTAuthMiddleware
    from .utils import jwt_cookie_names

    access, refresh = jwt_cookie_names()
    if not (access or (refresh and getattr(settings, "JWT_REFRESH_ALLOWED", False))):
        return False
    rest = getattr(settings, "REST_FRAMEWORK", None) or {}
    return _names_subclass(
        getattr(settings, "MIDDLEWARE", None), JWTAuthMiddleware
    ) or _names_subclass(
        rest.get("DEFAULT_AUTHENTICATION_CLASSES"), JWTCookieAuthentication
    )


@checks.register("stapel_jwt_cookie")
def check_cookie_csrf(app_configs=None, **kwargs):
    """W005 — JWT sessions travel in cookies and the origin check is off.

    "In cookies": a cookie that can authenticate has a name, and
    ``MIDDLEWARE`` or DRF's default authentication classes contain core's JWT
    class or a subclass of it. A class set on a single view is not seen.
    """
    from .authentication import COOKIE_CSRF_SETTING, cookie_csrf_enforced

    if cookie_csrf_enforced() or not _reads_jwt_cookies():
        return []
    return [checks.Warning(
        f"This service accepts JWT sessions from cookies and "
        f"{COOKIE_CSRF_SETTING} is off: the origin of a request authenticated "
        "by a cookie is not checked.",
        hint=(
            f"Set {COOKIE_CSRF_SETTING} = True. A cookie-authenticated request "
            "with an unsafe method then needs X-Requested-With: XMLHttpRequest, "
            "or an Origin (or Referer) of this host or of CSRF_TRUSTED_ORIGINS. "
            f"To keep it off on purpose, add '{W005_COOKIE_CSRF_OFF}' to "
            "SILENCED_SYSTEM_CHECKS with the reason written next to it. "
            "stapel_core.check_guard.W001 then lists the silenced id; a build "
            "that runs check --fail-level WARNING silences that id as well."
        ),
        id=W005_COOKIE_CSRF_OFF,
    )]


__all__ = ["W005_COOKIE_CSRF_OFF", "check_cookie_csrf"]
