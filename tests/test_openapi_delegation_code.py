"""``error.403.delegation_scope`` is in a schema only where a service can answer it.

A delegated token reaches ``DelegationScopeDenied`` only on a service with
``STAPEL_DELEGATION["ACCEPT"] = True``; elsewhere it is a 401. The schema is
annotated accordingly. Under ACCEPT the code is attached to every method of a
JWT-authenticated operation: a write is refused by the same
``DelegationScopeDenied`` (the method rule), so it is the same 403 code.
"""
import pytest
from drf_spectacular.generators import SchemaGenerator
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, serializers
from rest_framework.views import APIView

from stapel_core.django.api import errors as core_errors
from stapel_core.django.api.errors import ERR_403_DELEGATION_SCOPE, StapelResponse
from stapel_core.django.jwt.authentication import JWTCookieAuthentication
from stapel_core.django.openapi.contract import contract_profile, raises
from stapel_core.django.openapi.schemas import PermissionAwareAutoSchema
from stapel_core.django.openapi.swagger import _register_jwt_auth_extension

_register_jwt_auth_extension()


class Out(serializers.Serializer):
    ok = serializers.BooleanField()


class In(serializers.Serializer):
    name = serializers.CharField()


class Items(APIView):
    schema = PermissionAwareAutoSchema()
    authentication_classes = [JWTCookieAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(responses={200: Out})
    def get(self, request):
        return StapelResponse({"ok": True})

    @extend_schema(request=In, responses={200: Out})
    def post(self, request):
        return StapelResponse({"ok": True})


class Declares(Items):
    @raises(ERR_403_DELEGATION_SCOPE)
    @extend_schema(responses={200: Out})
    def get(self, request):
        return StapelResponse({"ok": True})


def _ops(view):
    from django.urls import path

    generator = SchemaGenerator(patterns=[path("items/", view.as_view())])
    with contract_profile(2):
        schema = generator.get_schema(request=None, public=True)
    (item,) = schema["paths"].values()
    return {m.upper(): o for m, o in item.items() if isinstance(o, dict)}


def _codes(op):
    return {c for r in op["responses"].values() for c in r.get("x-stapel-errors", [])}


def test_default_settings_never_annotate(settings):
    if hasattr(settings, "STAPEL_DELEGATION"):
        del settings.STAPEL_DELEGATION
    for method, op in _ops(Items).items():
        assert ERR_403_DELEGATION_SCOPE not in _codes(op), method
        assert "403" not in op["responses"], method


def test_accept_false_never_annotates(settings):
    settings.STAPEL_DELEGATION = {"ACCEPT": False, "SCOPES": {"x": {"paths": [r"/items/"]}}}
    for op in _ops(Items).values():
        assert ERR_403_DELEGATION_SCOPE not in _codes(op)


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_accept_annotates_every_method(settings, method):
    settings.STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": {"x": {"paths": [r"/items/"]}}}
    op = _ops(Items)[method]
    assert op["responses"]["403"]["x-stapel-errors"] == [ERR_403_DELEGATION_SCOPE]


def test_explicit_declaration_survives_accept_off(settings):
    if hasattr(settings, "STAPEL_DELEGATION"):
        del settings.STAPEL_DELEGATION
    assert ERR_403_DELEGATION_SCOPE in _codes(_ops(Declares)["GET"])


def test_the_code_stays_in_the_catalogue(settings):
    if hasattr(settings, "STAPEL_DELEGATION"):
        del settings.STAPEL_DELEGATION
    assert ERR_403_DELEGATION_SCOPE in core_errors._GLOBAL_REGISTRY
