"""URLconf fixture for the delegated-token tests.

Every route answers every method with 200 once authenticated, so a refusal in
a test can only come from authentication, never from the view.
"""
from django.urls import path, re_path
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from stapel_core.django.jwt.delegation import is_read_only, request_delegation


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

urlpatterns = [
    path("api/items", echo),
    path("api/items/", echo),
    re_path(r"^api/items/(?P<pk>[^/]+)$", echo),
    re_path(r"^api/items/(?P<pk>[^/]+)/more$", echo),
    re_path(r"^api/docs/(?P<rest>.*)$", echo),
    path("api/secret", echo),
    path("api/other", echo),
]
