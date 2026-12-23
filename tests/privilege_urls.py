"""Routes for tests/test_token_privileges.py: the usual staff gates."""
from django.contrib.admin.views.decorators import staff_member_required
from django.http import JsonResponse
from django.urls import path
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from stapel_core.access.sources import claim_roles


@staff_member_required(login_url="/login")
def admin(request):
    return JsonResponse({"roles": claim_roles(request.user)})


class Drf(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        return Response({"roles": claim_roles(request.user)})


urlpatterns = [path("admin", admin), path("drf", Drf.as_view())]
