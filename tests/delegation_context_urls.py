"""URLconf fixture for the delegation-context and access-record tests.

Every view is a plain DRF view authenticated by the default
``JWTCookieAuthentication``, so a delegated request reaches it only through
``delegation.admit``.
"""
import contextvars
from concurrent.futures import ThreadPoolExecutor

from django.core.signals import request_finished, request_started
from django.http import HttpResponse, StreamingHttpResponse
from django.urls import path
from rest_framework.negotiation import BaseContentNegotiation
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


#: Knobs for the lifetime views: ``token`` for the nested call,
#: ``signal_only`` to send ``request_finished`` without a response.
NESTED: dict = {}

#: What views saw outside the response body, by key.
SEEN: dict = {}


def _lookup(request):
    ws_id = request.query_params.get("ws")
    if not ws_id:
        return None
    found = get_membership(ws_id, request.user.pk, strict=True)
    return found.role if found else None


class InnerCloseView(APIView):
    """Closes a response of its own making mid-view, then looks up membership."""

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        before = _context()
        if NESTED.get("signal_only"):
            request_finished.send(sender=None)
        else:
            HttpResponse("rendered and discarded").close()
        return Response({
            "before": before,
            "after": _context(),
            "member": _lookup(request),
        })


class NestedView(APIView):
    """Makes an in-process request with ``NESTED["token"]`` mid-view."""

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        from django.test import Client

        before = _context()
        inner = Client().get(
            "/api/ctx", HTTP_AUTHORIZATION=f"Bearer {NESTED['token']}"
        )
        after = _context()
        return Response({
            "before": before,
            "inner": {"status": inner.status_code, "body": inner.json()},
            "after": after,
            "member": _lookup(request),
        })


class ThreadsView(APIView):
    """What a thread started by the request sees."""

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        with ThreadPoolExecutor(max_workers=1) as pool:
            plain = pool.submit(_context).result()
            copied = pool.submit(contextvars.copy_context().run, _context).result()
        return Response({
            "request": _context(), "plain_thread": plain, "copied_context": copied,
        })


class ItemView(APIView):
    """An access-record target: ids in the path, anything in the query."""

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        return Response({"ok": True})

    post = get


class LazyStreamView(APIView):
    """DRF's lazy authentication: the user is first read inside the body."""

    permission_classes = []

    def perform_authentication(self, request):
        pass

    def get(self, request, *args, **kwargs):
        def body():
            SEEN["lazy_user"] = str(request.user.pk)  # admission happens here
            SEEN["lazy_ctx"] = _context()
            yield b"chunk"

        return StreamingHttpResponse(body())


class SubDispatchView(APIView):
    """Dispatches a DRF view on a request object of its own, with ``NESTED["token"]``."""

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        from django.test import RequestFactory

        before = _context()
        sub = RequestFactory().get(
            "/api/ctx", HTTP_AUTHORIZATION=f"Bearer {NESTED['token']}"
        )
        inner = ContextView.as_view()(sub)
        inner.render()
        SEEN["sub_request"] = sub  # kept, never closed
        return Response({
            "before": before, "inner": inner.data, "after": _context(),
            "member": _lookup(request),
        })


class NestedStreamView(APIView):
    """An in-process call whose streaming answer is never consumed or closed."""

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        from django.test import Client

        before = _context()
        inner = Client().get(
            "/api/stream?marker=n", HTTP_AUTHORIZATION=f"Bearer {NESTED['token']}"
        )
        SEEN["inner_stream"] = inner
        return Response({
            "before": before, "after": _context(), "member": _lookup(request),
        })


class StartedOnlyView(APIView):
    """Sends a bare request_started mid-view and never a finish."""

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        before = _context()
        request_started.send(sender=None, environ={})
        return Response({
            "before": before, "after": _context(), "member": _lookup(request),
        })


class NestedServerHandlerView(APIView):
    """Calls a real server handler in-process with ``NESTED["token"]``."""

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        from django.core.handlers.wsgi import WSGIHandler
        from django.test import RequestFactory

        before = _context()
        environ = RequestFactory()._base_environ(
            PATH_INFO="/api/ctx", REQUEST_METHOD="GET",
            HTTP_AUTHORIZATION=f"Bearer {NESTED['token']}",
        )
        inner = WSGIHandler()(environ, lambda status, headers, exc_info=None: None)
        try:
            b"".join(inner)
        finally:
            inner.close()
        return Response({
            "before": before, "after": _context(), "member": _lookup(request),
        })


class EarlyClientThenLazyAuthView(APIView):
    """Opens an in-process streaming call, then reads the user (admission),
    then consumes the stream (the test client closes its own response)."""

    permission_classes = []

    def perform_authentication(self, request):
        pass

    def get(self, request, *args, **kwargs):
        from django.test import Client

        inner = Client().get(
            "/api/stream?marker=early", HTTP_AUTHORIZATION=f"Bearer {NESTED['token']}"
        )
        user = request.user  # admission happens here
        mid = _context()
        b"".join(inner.streaming_content)
        found = get_membership(request.query_params["ws"], user.pk, strict=True)
        return Response({
            "mid": mid, "after": _context(), "member": found.role if found else None,
        })


class FirstRenderer(BaseContentNegotiation):
    """DRF's documented "ignore the client" negotiation: reads no query."""

    def select_parser(self, request, parsers):
        return parsers[0]

    def select_renderer(self, request, renderers, format_suffix=None):
        return renderers[0], renderers[0].media_type


class RawItemView(ItemView):
    """An item view whose negotiation never parses the query string."""

    content_negotiation_class = FirstRenderer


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
    path(
        "api/raw-items/<uuid:item_id>/parts/<int:part>/<str:label>",
        RawItemView.as_view(),
        name="raw-item-part",
    ),
    path("api/outside", ItemView.as_view(), name="outside"),
    path("api/inner-close", InnerCloseView.as_view(), name="inner-close"),
    path("api/nested", NestedView.as_view(), name="nested"),
    path("api/threads", ThreadsView.as_view(), name="threads"),
    path("api/lazy-stream", LazyStreamView.as_view(), name="lazy-stream"),
    path("api/subdispatch", SubDispatchView.as_view(), name="subdispatch"),
    path("api/nested-stream", NestedStreamView.as_view(), name="nested-stream"),
    path("api/started-only", StartedOnlyView.as_view(), name="started-only"),
    path("api/nested-server", NestedServerHandlerView.as_view(), name="nested-server"),
    path("api/early-client", EarlyClientThenLazyAuthView.as_view(), name="early-client"),
]
