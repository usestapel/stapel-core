"""Routes for tests/test_inactive_identity.py: one view per way a request
learns who its user is."""
from functools import partial

from asgiref.sync import markcoroutinefunction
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


async def banned_meanwhile(request):
    """The user is banned between two reads of one request."""
    from asgiref.sync import sync_to_async

    from stapel_core.django.jwt.authentication import blacklist_user

    seen = [_who(await request.auser())]
    await sync_to_async(blacklist_user)(seen[0])
    seen.append(await sync_to_async(lambda: _who(request.user))())
    seen.append(_who(await request.auser()))
    return JsonResponse({"user": seen})


def cached(request):
    """Django's own accessor, which answers from ``request._cached_user``."""
    from django.contrib.auth.middleware import get_user

    return JsonResponse({"user": [_who(request.user), _who(get_user(request))]})


@markcoroutinefunction
async def _read_early(request, get_response):
    await request.auser()
    return await get_response(request)


def early_reader(get_response):
    """A middleware that reads the user before the JWT middleware runs."""
    return markcoroutinefunction(partial(_read_early, get_response=get_response))


early_reader.async_capable = True
early_reader.sync_capable = False


def untouched(request):
    return JsonResponse({"user": "not asked"})


@api_view(["GET"])
def drf(request):
    return Response({"user": _who(request.user)})


urlpatterns = [
    path("plain", plain),
    path("async", asynchronous),
    path("async-login-required", login_required(asynchronous)),
    path("banned-meanwhile", banned_meanwhile),
    path("cached", cached),
    path("untouched", untouched),
    # A path the JWT middleware does not process.
    path("docs/plain", plain),
    path("drf", drf),
]
