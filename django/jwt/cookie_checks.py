"""System check for cookie-carried JWT sessions (tag ``stapel_jwt_cookie``)."""
from __future__ import annotations

from django.core import checks

W005_COOKIE_CSRF_OFF = "stapel_core.jwt.W005"


@checks.register("stapel_jwt_cookie")
def check_cookie_csrf(app_configs=None, **kwargs):
    """W005 — JWT sessions travel in cookies and the origin check is off.

    "In cookies" is the condition of the WebSocket origin check
    (``stapel_core.jwt.E001``): the JWT middleware or a JWT cookie
    authentication class is configured, or this service issues the cookies
    (``JWT_REFRESH_ALLOWED``).
    """
    from .authentication import COOKIE_CSRF_SETTING, cookie_csrf_enforced
    from .ws_origin import _uses_cookie_credentials

    if cookie_csrf_enforced() or not _uses_cookie_credentials():
        return []
    return [checks.Warning(
        f"This service accepts JWT sessions from cookies and "
        f"{COOKIE_CSRF_SETTING} is off: the origin of a request authenticated "
        "by a cookie is not checked.",
        hint=(
            f"Set {COOKIE_CSRF_SETTING} = True. A cookie-authenticated request "
            "with an unsafe method then needs X-Requested-With: XMLHttpRequest, "
            "or an Origin (or Referer) of this host or of CSRF_TRUSTED_ORIGINS. "
            "To keep it off on purpose, add "
            f"'{W005_COOKIE_CSRF_OFF}' to SILENCED_SYSTEM_CHECKS."
        ),
        id=W005_COOKIE_CSRF_OFF,
    )]


__all__ = ["W005_COOKIE_CSRF_OFF", "check_cookie_csrf"]
