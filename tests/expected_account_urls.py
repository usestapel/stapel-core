"""Routes for tests/test_expected_account.py: every view records that it ran
and writes one row."""
import uuid

from django.contrib.auth.models import Group
from django.http import JsonResponse
from django.urls import path
from django.views.decorators.csrf import csrf_exempt
from rest_framework.authentication import BaseAuthentication, SessionAuthentication
from rest_framework.permissions import AllowAny, BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import BaseThrottle
from rest_framework.views import APIView

from stapel_core.django.jwt.authentication import JWTCookieAuthentication
from stapel_core.django.monitoring.version import get_version_urls

#: What ran, in order.
RAN = []


def _act(name, user):
    RAN.append(name)
    Group.objects.create(name=uuid.uuid4().hex)
    return {"user": str(user.pk) if user.is_authenticated else None}


class SpyPermission(BasePermission):
    def has_permission(self, request, view):
        RAN.append("permission")
        return True


class SpyThrottle(BaseThrottle):
    def allow_request(self, request, view):
        RAN.append("throttle")
        return True


class Write(APIView):
    authentication_classes = [JWTCookieAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(_act("view", request.user))

    post = put = patch = delete = get


class Open(Write):
    permission_classes = [AllowAny]


class Spied(Write):
    permission_classes = [SpyPermission]
    throttle_classes = [SpyThrottle]


class NoAuthentication(Write):
    authentication_classes = []
    permission_classes = [AllowAny]


class WithSession(Write):
    authentication_classes = [JWTCookieAuthentication, SessionAuthentication]


class OpenWithSession(WithSession):
    permission_classes = [AllowAny]


class SessionFirst(Open):
    authentication_classes = [SessionAuthentication, JWTCookieAuthentication]


class AuthenticatesLate(Open):
    """Runs without having asked who the user is."""

    def perform_authentication(self, request):
        pass


class ChoosesAuthenticators(Open):
    def get_authenticators(self):
        return []


class Lenient(JWTCookieAuthentication):
    def authenticate(self, request):
        return None


class OpenLenient(Open):
    authentication_classes = [Lenient]


class HostAuthentication(BaseAuthentication):
    def authenticate(self, request):
        return None


class HostFirst(Open):
    authentication_classes = [HostAuthentication, JWTCookieAuthentication]


@csrf_exempt
def plain(request):
    return JsonResponse(_act("view", request.user))


urlpatterns = [
    path("api/write", Write.as_view()),
    path("api/open", Open.as_view()),
    path("api/spied", Spied.as_view()),
    path("api/no-authentication", NoAuthentication.as_view()),
    path("api/with-session", WithSession.as_view()),
    path("api/open-with-session", OpenWithSession.as_view()),
    path("api/session-first", SessionFirst.as_view()),
    path("api/late", AuthenticatesLate.as_view()),
    path("api/chooses", ChoosesAuthenticators.as_view()),
    path("api/lenient", OpenLenient.as_view()),
    path("api/host-first", HostFirst.as_view()),
    path("api/set-in-the-route", Open.as_view(authentication_classes=[])),
    path("api/plain", plain),
    path("admin/plain", plain),
    # Paths the JWT middleware leaves to the view.
    path("docs/plain", plain),
    path("docs/write", Write.as_view()),
    path("docs/open", Open.as_view()),
    *get_version_urls("svc/"),
]
