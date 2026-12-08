"""Urlconf for the admin session-mode tests."""
from django.contrib import admin
from django.http import JsonResponse
from django.urls import path


def whoami(request):
    user = request.user
    return JsonResponse({
        "user": user.get_username() if user.is_authenticated else None,
        "session_user": request.session.get("_auth_user_id"),
    })


urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/whoami/", whoami),
]
