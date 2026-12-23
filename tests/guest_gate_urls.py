"""Routes for tests/test_guest_flag_sync.py: gates that ask ``guest_status``
at each point a request can be refused."""
from django.http import JsonResponse
from django.urls import path
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.throttling import BaseThrottle
from rest_framework.views import APIView

from stapel_core.django.users import guest_status

SEEN = []


def gate_middleware(get_response):
    """A host's gate installed after the JWT middleware."""
    def middleware(request):
        SEEN.append(("middleware", guest_status(request.user)))
        return get_response(request)
    return middleware


def plain(request):
    SEEN.append(("view", guest_status(request.user)))
    return JsonResponse({"user": str(request.user.pk)})


class Permission(BasePermission):
    def has_permission(self, request, view):
        SEEN.append(("permission", guest_status(request.user)))
        return True


class Throttle(BaseThrottle):
    def allow_request(self, request, view):
        SEEN.append(("throttle", guest_status(request.user)))
        return True


class Drf(APIView):
    permission_classes = [Permission]
    throttle_classes = [Throttle]

    def get(self, request):
        SEEN.append(("view", guest_status(request.user)))
        return Response({"user": str(request.user.pk)})


urlpatterns = [path("plain", plain), path("drf", Drf.as_view())]
