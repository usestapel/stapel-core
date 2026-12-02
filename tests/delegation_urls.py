"""URLconf fixture for the delegated-token tests.

Every route answers every method with 200 once authenticated, so a refusal in
a test can only come from authentication, never from the view.
"""
from django.urls import path, re_path
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from stapel_core.django.jwt.delegation import is_read_only, request_delegation
from stapel_core.django.jwt.views import JWTLogoutView, JWTRefreshView


class EchoView(APIView):
    permission_classes = [IsAuthenticated]

    def _answer(self, request, *args, **kwargs):
        delegation = request_delegation(request)
        return Response({
            "user_id": str(request.user.pk),
            "read_only": is_read_only(request),
            "read_only_http": is_read_only(request._request),
            "scopes": list(delegation.scopes) if delegation else None,
            "actor": delegation.actor if delegation else None,
        })

    get = post = put = patch = delete = _answer


echo = EchoView.as_view()


class ClaimAttrView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        from stapel_core.access.sources import CLAIM_ATTR

        return Response({"claim_attr": getattr(request.user, CLAIM_ATTR, None)})


class SessionToo(EchoView):
    """A deployment that lists SessionAuthentication after the JWT class."""

    from rest_framework.authentication import SessionAuthentication

    from stapel_core.django.jwt.authentication import JWTCookieAuthentication

    authentication_classes = [JWTCookieAuthentication, SessionAuthentication]


def plain_whoami(request):
    """A plain Django view: what the middleware alone made of the request."""
    from django.http import JsonResponse

    return JsonResponse({"authenticated": request.user.is_authenticated})

urlpatterns = [
    path("api/items/claimattr", ClaimAttrView.as_view()),
    path("api/items/session", SessionToo.as_view()),
    path("plain/whoami", plain_whoami),
    path("auth/refresh", JWTRefreshView.as_view()),
    path("auth/logout", JWTLogoutView.as_view()),
    path("api/items", echo),
    path("api/items/", echo),
    re_path(r"^api/items/(?P<pk>[^/]+)$", echo),
    re_path(r"^api/items/(?P<pk>[^/]+)/more$", echo),
    re_path(r"^api/docs/(?P<rest>.*)$", echo),
    path("api/secret", echo),
    path("api/other", echo),
]
