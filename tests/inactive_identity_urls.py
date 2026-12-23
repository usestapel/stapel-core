"""Routes for tests/test_inactive_identity.py: one view per way a request
learns who its user is."""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.urls import path
from rest_framework.decorators import api_view
from rest_framework.response import Response


def _who(user):
    return str(user.pk) if user.is_authenticated else None


def plain(request):
    return JsonResponse({"user": _who(request.user)})


async def asynchronous(request):
    return JsonResponse({"user": _who(await request.auser())})


def untouched(request):
    return JsonResponse({"user": "not asked"})


@api_view(["GET"])
def drf(request):
    return Response({"user": _who(request.user)})


urlpatterns = [
    path("plain", plain),
    path("async", asynchronous),
    path("async-login-required", login_required(asynchronous)),
    path("untouched", untouched),
    # A path the JWT middleware does not process.
    path("docs/plain", plain),
    path("drf", drf),
]
