"""A host that authenticates by classes of its own, for
tests/test_expected_account_own_class.py: a signed cookie instead of the JWT,
API keys beside it, and views that record that they ran."""
import types

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core import signing
from django.http import JsonResponse
from django.urls import path
from django.views.decorators.csrf import csrf_exempt
from rest_framework.authentication import BaseAuthentication, SessionAuthentication
from rest_framework.permissions import AllowAny, BasePermission
from rest_framework.response import Response
from rest_framework.throttling import BaseThrottle
from rest_framework.views import APIView

from stapel_core.django.jwt import expected_account as rule
from stapel_core.django.jwt.authentication import JWTCookieAuthentication
from stapel_core.django.monitoring.version import get_version_urls

OWN_COOKIE = "own_session"
#: What ran, in order.
RAN = []


def own_cookie(user_id):
    return signing.dumps(str(user_id))


def _own_id(request):
    value = request.COOKIES.get(OWN_COOKIE)
    return signing.loads(value) if value else None


def _user(uid):
    """The row of *uid*, made at first contact."""
    return get_user_model().objects.get_or_create(
        pk=uid, defaults={"username": f"n{uid[:12]}", "email": f"{uid[:8]}@example.com"})[0]


class Silent(BaseAuthentication):
    """Does not know about the header."""

    def authenticate(self, request):
        uid = _own_id(request)
        return None if uid is None else (_user(uid), None)

    def authenticate_header(self, request):
        return "Own"


class Own(Silent):
    checks_expected_account = True

    def authenticate(self, request):
        uid = _own_id(request)
        rule.enforce_expected_account(request, uid, self)
        return None if uid is None else (_user(uid), None)


class OwnAlone(Silent):
    """The call without ``self``, on a user object."""

    checks_expected_account = True

    def authenticate(self, request):
        uid = _own_id(request)
        user = AnonymousUser() if uid is None else _user(uid)
        rule.enforce_expected_account(request, user)
        return None if uid is None else (user, None)


class Partner:
    """The principal of an API key: it is no row of the user model."""

    pk = "partner"
    is_authenticated = is_active = True


class SilentKey(BaseAuthentication):
    def authenticate(self, request):
        return (Partner(), None) if request.headers.get("X-Partner-Key") else None


class Key(SilentKey):
    checks_expected_account = True

    def authenticate(self, request):
        found = super().authenticate(request)
        rule.enforce_expected_account(request, found and found[0], self)
        return found


class OursUntouched(JWTCookieAuthentication):
    www_authenticate_realm = "host"


class OursOverridden(JWTCookieAuthentication):
    def authenticate(self, request):
        return Silent().authenticate(request) or super().authenticate(request)


class OursDeclared(OursOverridden):
    checks_expected_account = True

    def authenticate(self, request):
        found = Silent().authenticate(request)
        if found is None:
            return JWTCookieAuthentication.authenticate(self, request)
        rule.enforce_expected_account(request, found[0], self)
        return found


class OwnOverridden(Own):
    def authenticate(self, request):
        return Silent.authenticate(self, request)


class OwnWithdrawn(Own):
    checks_expected_account = False


class SpyPermission(BasePermission):
    def has_permission(self, request, view):
        RAN.append("permission")
        return True


class SpyThrottle(BaseThrottle):
    def allow_request(self, request, view):
        RAN.append("throttle")
        return True


class View(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        RAN.append("view")
        return Response({"user": str(request.user.pk) if request.user.is_authenticated else None})

    post = put = patch = delete = get


class Spied(View):
    permission_classes = [SpyPermission]
    throttle_classes = [SpyThrottle]


class Chooses(View):
    authentication_classes = [Own]

    def get_authenticators(self):
        return [Silent()]


class Late(View):
    authentication_classes = [Own]

    def perform_authentication(self, request):
        pass


@csrf_exempt
def plain(request):
    RAN.append("view")
    return JsonResponse({"user": None})


CHAINS = {
    "own": [Own],
    "own-alone": [OwnAlone],
    "silent": [Silent],
    "own-key": [Own, Key],
    "key-own": [Key, Own],
    "own-silent-key": [Own, SilentKey],
    "own-session": [Own, SessionAuthentication],
    "own-session-jwt": [Own, SessionAuthentication, JWTCookieAuthentication],
    "own-jwt": [Own, JWTCookieAuthentication],
    "jwt-own": [JWTCookieAuthentication, Own],
    "ours-declared": [OursDeclared],
}


def urlconf(*patterns):
    """A URLconf of *patterns* and the version endpoint."""
    module = types.ModuleType("own_authentication_routes")
    module.urlpatterns = [*patterns, *get_version_urls("svc/")]
    return module


urlpatterns = [
    *(path(f"api/{name}", View.as_view(authentication_classes=chain))
      for name, chain in CHAINS.items()),
    path("api/spied", Spied.as_view(authentication_classes=[Own])),
    *get_version_urls("svc/"),
]
