"""URLconf fixture for the delegation-context and access-record tests.

Every view is a plain DRF view authenticated by the default
``JWTCookieAuthentication``, so a delegated request reaches it only through
``delegation.admit``.
"""
from django.http import StreamingHttpResponse
from django.urls import path
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from stapel_core.django.jwt.delegation import current_delegation, is_delegated
from stapel_core.django.workspaces import (
    WorkspaceLookupUnavailable,
    get_membership,
    require_capability,
    require_role,
)

#: What streaming bodies saw while they were iterated, by marker.
STREAM_SEEN: dict = {}


def _context():
    found = current_delegation()
    return {
        "delegated": is_delegated(),
        "jti": found.jti if found else None,
        "user_id": found.user_id if found else None,
    }


class ContextView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        return Response({**_context(), "principal": str(request.user.pk)})


class BoomView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        raise RuntimeError("view failed mid-request")


class StreamView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        marker = request.query_params.get("marker", "")

        def body():
            STREAM_SEEN[marker] = _context()
            yield b"chunk"

        return StreamingHttpResponse(body())


class MembershipView(APIView):
    """403 for "not a member", 503 for "no verdict"."""

    permission_classes = [IsAuthenticated]

    def get(self, request, ws_id, *args, **kwargs):
        how = request.query_params.get("how", "membership")
        strict = request.query_params.get("strict", "1") == "1"
        try:
            if how == "role":
                found = require_role(ws_id, request.user.pk, "viewer", strict=strict)
            elif how == "capability":
                found = require_capability(
                    ws_id, request.user.pk, "workspace.view", strict=strict
                )
            else:
                found = get_membership(ws_id, request.user.pk, strict=strict)
        except WorkspaceLookupUnavailable as exc:
            return Response({"reason": exc.reason, **_context()}, status=503)
        if found is None:
            return Response({"member": None, **_context()}, status=403)
        return Response({"member": found.role, **_context()})


class ItemView(APIView):
    """An access-record target: ids in the path, anything in the query."""

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        return Response({"ok": True})

    post = get


urlpatterns = [
    path("api/ctx", ContextView.as_view(), name="ctx"),
    path("api/boom", BoomView.as_view(), name="boom"),
    path("api/stream", StreamView.as_view(), name="stream"),
    path("api/ws/<uuid:ws_id>", MembershipView.as_view(), name="ws-membership"),
    path(
        "api/items/<uuid:item_id>/parts/<int:part>/<str:label>",
        ItemView.as_view(),
        name="item-part",
    ),
    path("api/outside", ItemView.as_view(), name="outside"),
]
