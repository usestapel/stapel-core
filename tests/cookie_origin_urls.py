"""Routes for tests/test_cookie_origin_rule.py: every view answers with the
user it ran for and records that it ran."""
from django.http import JsonResponse
from django.urls import path
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from stapel_core.django.jwt.authentication import JWTCookieAuthentication
from stapel_core.django.jwt.utils import get_admin_logout_urlpattern
from stapel_core.django.jwt.views import JWTLogoutView, JWTRefreshView

#: The users the views ran for, in order.
RAN = []


def _act(user):
    RAN.append(str(user.pk) if user.is_authenticated else None)
    return {"user": RAN[-1]}


class WithSession(APIView):
    authentication_classes = [JWTCookieAuthentication, SessionAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(_act(request.user))

    post = put = patch = delete = get


class SessionFirst(WithSession):
    authentication_classes = [SessionAuthentication, JWTCookieAuthentication]


class SessionOnly(WithSession):
    authentication_classes = [SessionAuthentication]


class TokenOnly(WithSession):
    authentication_classes = [JWTCookieAuthentication]


class OpenToken(TokenOnly):
    permission_classes = [AllowAny]


class ChangesOnGet(TokenOnly):
    def get(self, request):
        from stapel_core.django.jwt.authentication import enforce_cookie_origin

        enforce_cookie_origin(request)
        return Response(_act(request.user))


class ReadsOnGet(TokenOnly):
    def get(self, request):
        from stapel_core.django.jwt.authentication import enforce_cookie_csrf

        enforce_cookie_csrf(request)
        return Response(_act(request.user))


def plain(request):
    return JsonResponse(_act(request.user))


urlpatterns = [
    path("api/with-session", WithSession.as_view()),
    path("api/session-first", SessionFirst.as_view()),
    path("api/session-only", SessionOnly.as_view()),
    path("api/token", TokenOnly.as_view()),
    path("api/open", OpenToken.as_view()),
    path("api/changes-on-get", ChangesOnGet.as_view()),
    path("api/reads-on-get", ReadsOnGet.as_view()),
    path("api/plain", plain),
    get_admin_logout_urlpattern(),
    path("api/refresh/", JWTRefreshView.as_view()),
    path("page/refresh/", JWTRefreshView.as_view()),
    path("api/logout/", JWTLogoutView.as_view()),
    path("page/end-session/", JWTLogoutView.as_view()),
    path("page/with-session", WithSession.as_view()),
]
