"""Who may be in the admin — and what a signed-in resident is told.

``AdminAccessMiddleware`` answers the one case no layer answered: a person who
is signed in, whose account is not staff, opens the admin. Django shows its
login form, the form accepts the password, and the next request lands back on
the resident — a loop with no sentence in it. This renders the sentence: a 403
page that says the account has no access and offers to sign out.

The check is the same in both admin modes (fleet JWT, and Django session —
``STAPEL_ADMIN["SESSION_AUTH"]``); only where the identity came from differs.
"""
from __future__ import annotations

from django.http import HttpResponse
from django.shortcuts import render
from django.utils import translation

from stapel_core.django.jwt.login_views import has_admin_access

_TEXTS = {
    "en": {
        "title": "No access to administration",
        "text": "This account has no access to the administration. You are signed in as",
        "logout": "Sign out and use another account",
        "home": "Back to the site",
    },
    "ru": {
        "title": "Нет доступа в администрирование",
        "text": "У этой учётной записи нет доступа в администрирование. Вы вошли как",
        "logout": "Выйти и войти другим пользователем",
        "home": "Вернуться на сайт",
    },
}


def admin_index_path() -> str | None:
    """The locally mounted admin index, or ``None`` when there is none."""
    from stapel_core.django.mounts import mount_reverse

    return mount_reverse("admin", "index")


def is_admin_path(path: str) -> bool:
    """Is *path* inside this process's admin?

    Uses the mount registry's reverse when the admin is mounted here, and
    falls back to a ``/admin/`` segment otherwise (the heuristic the redirect
    middleware has always used).
    """
    index = admin_index_path()
    if index:
        return path.startswith(index)
    return "/admin/" in path


def _admin_url(name: str) -> str | None:
    from stapel_core.django.mounts import mount_reverse

    return mount_reverse("admin", name)


def _lang() -> str:
    code = (translation.get_language() or "en").split("-")[0].lower()
    return code if code in _TEXTS else "en"


def _who(user) -> str:
    getter = getattr(user, "get_username", None)
    return str(getter() if callable(getter) else getattr(user, "username", "") or "")


class AdminAccessMiddleware:
    """403 + sign-out offer for a signed-in non-staff user on an admin path.

    Place it after authentication (and after the JWT middleware), next to
    ``AdminLoginRedirectMiddleware``. Unauthenticated requests pass through —
    the redirect / Django's login handles them. The admin's own login and
    logout paths pass through, otherwise the page could not offer to leave.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        refused = self._refuse(request)
        return refused if refused is not None else self.get_response(request)

    def _refuse(self, request) -> HttpResponse | None:
        if not is_admin_path(request.path):
            return None
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or has_admin_access(user):
            return None
        login_url = _admin_url("login")
        logout_url = _admin_url("logout")
        if request.path in (login_url, logout_url):
            return None
        texts = _TEXTS[_lang()]
        index = admin_index_path() or "/"
        return render(
            request,
            "stapel/admin/no_access.html",
            {
                "lang": _lang(),
                "title": texts["title"],
                "text": texts["text"],
                "who": _who(user),
                "logout_label": texts["logout"],
                "home_label": texts["home"],
                "logout_url": logout_url or f"{index}logout/",
                "login_url": login_url or f"{index}login/",
                "home_url": "/",
            },
            status=403,
        )
