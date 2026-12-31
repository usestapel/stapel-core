"""The view of :mod:`stapel_core.django.api.errors`, apart from it: importing the
error module must not import the views of DRF, which import a host's default
authentication, permission, throttle, renderer and parser classes.

Import the name from ``stapel_core.django.api.errors``.
"""
from rest_framework.response import Response
from rest_framework.views import APIView

from .errors import _GLOBAL_REGISTRY
from .permissions import IsServiceRequest, IsStaffUser


class ErrorKeysView(APIView):
    """
    GET /{prefix}/api/error-keys/

    Returns the full dict of error keys and their English templates.
    Services subclass this and override get_service_errors() to add custom keys.
    """

    #: The public path, also for pickling.
    __module__ = "stapel_core.django.api.errors"

    permission_classes = [IsServiceRequest | IsStaffUser]

    def get_service_errors(self):
        return {}

    schema = None  # Exclude from OpenAPI schema

    def get(self, request):
        return Response(_GLOBAL_REGISTRY)
