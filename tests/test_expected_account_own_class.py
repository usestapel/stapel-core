"""``X-Stapel-Expected-Account`` at a host with authentication classes of its
own: the call they make, the capability flag, the system check."""
import inspect
import os
import subprocess
import sys
import textwrap
import uuid
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth.models import AnonymousUser
from django.core.checks import INFO
from django.core.management import call_command
from django.db import models
from django.test import Client, override_settings
from django.test.utils import isolate_apps
from django.urls import include, path
from rest_framework.authentication import BasicAuthentication, SessionAuthentication
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.viewsets import ViewSet

from stapel_core.django.api.errors import (
    ERR_400_EXPECTED_ACCOUNT_INVALID,
    ERR_409_ACCOUNT_MISMATCH,
)
from stapel_core.django.contract_checks import contract_exempt
from stapel_core.django.jwt import expected_account as rule
from stapel_core.django.jwt.authentication import JWTCookieAuthentication
from stapel_core.django.jwt.views import JWTStatusView
from tests import own_authentication as host
from tests.test_expected_account import (
    JWT_MIDDLEWARE,
    STACK,
    WITHOUT_JWT_MIDDLEWARE,
    User,
    account,
    carrying,
    expired,
    rows,
    send,
    tokens,
)
from tests.test_guest_flag_sync import serving

pytestmark = pytest.mark.django_db
RAN = host.RAN
#: Chains where a caller by the host's cookie is compared.
COMPARING = ["own", "own-alone", "own-key", "key-own", "own-session", "own-session-jwt",
             "own-jwt", "jwt-own", "ours-declared"]


@pytest.fixture(autouse=True)
def service():
    RAN.clear()
    with serving(ROOT_URLCONF="tests.own_authentication", MIDDLEWARE=WITHOUT_JWT_MIDDLEWARE):
        yield


def signed_in(user, client=None):
    client = client or Client()
    client.cookies[host.OWN_COOKIE] = host.own_cookie(getattr(user, "pk", user))
    return client


def refused(response, before, status=409, key=ERR_409_ACCOUNT_MISMATCH):
    assert (response.status_code, RAN) == (status, [])
    assert response.json()["localizable_error"] == key
    assert response["Cache-Control"] == "no-store"
    assert rows() == before
    return True


class TestTheCall:
    @pytest.mark.parametrize("chain", COMPARING)
    def test_the_same_account_is_served(self, chain):
        user = account()
        for named in (None, user.pk, str(user.pk).upper()):
            assert send(signed_in(user), f"/api/{chain}", named).json() == {"user": str(user.pk)}

    @pytest.mark.parametrize("method", ["get", "post", "put", "patch", "delete"])
    @pytest.mark.parametrize("chain", COMPARING)
    def test_another_account_is_refused(self, chain, method):
        mine, other = account(), account()
        before = rows()
        assert refused(send(signed_in(other), f"/api/{chain}", mine.pk, method), before)

    @pytest.mark.parametrize("chain", COMPARING)
    def test_nobody_is_refused(self, chain):
        user = account()
        before = rows()
        assert refused(send(Client(), f"/api/{chain}", user.pk), before)
        assert send(Client(), f"/api/{chain}").json() == {"user": None}

    @pytest.mark.parametrize("chain", COMPARING)
    def test_a_value_that_is_no_id(self, chain):
        before = rows()
        assert refused(send(signed_in(account()), f"/api/{chain}", "me"),
                       {**before, "users": rows()["users"]},
                       400, ERR_400_EXPECTED_ACCOUNT_INVALID)

    def test_before_the_row_is_written(self):
        mine, unknown = account(), str(uuid.uuid4())
        before = rows()
        assert refused(send(signed_in(unknown), "/api/own", mine.pk), before)
        assert send(signed_in(unknown), "/api/own", unknown).json() == {"user": unknown}
        assert User.objects.filter(pk=unknown).exists()

    def test_before_permission_and_throttle(self):
        mine, other = account(), account()
        before = rows()
        assert refused(send(signed_in(other), "/api/spied", mine.pk), before)
        assert send(signed_in(other), "/api/spied", other.pk).status_code == 200
        assert RAN == ["permission", "throttle", "view"]

    @pytest.mark.parametrize("value, same", [
        (lambda user: user, True), (lambda user: user.pk, True),
        (lambda user: str(user.pk).upper(), True), (lambda user: user.pk.hex, True), (lambda user: uuid.uuid4(), False),
        (lambda user: "partner", False), (lambda user: host.Partner(), False),
        (lambda user: None, False), (lambda user: AnonymousUser(), False),
        (lambda user: User(pk=None), False),
    ])
    def test_what_it_accepts(self, rf, value, same):
        user = account()
        request = rf.get("/", HTTP_X_STAPEL_EXPECTED_ACCOUNT=str(user.pk))
        if same:
            rule.enforce_expected_account(request, value(user))
        else:
            with pytest.raises(rule.ExpectedAccountRefused) as caught:
                rule.enforce_expected_account(request, value(user))
            assert caught.value.http_status == 409
        rule.enforce_expected_account(rf.get("/"), value(user))


def test_a_class_without_the_call_answers_as_before():
    mine, other = account(), account()
    assert send(signed_in(other), "/api/silent", mine.pk).json() == {"user": str(other.pk)}


class TestBesideOtherClasses:
    KEY = {"HTTP_X_PARTNER_KEY": "k"}

    @pytest.mark.parametrize("chain", ["own-key", "key-own", "own-silent-key"])
    def test_an_api_key_names_no_account(self, chain):
        user = account()
        before = rows()
        assert send(Client(), f"/api/{chain}", **self.KEY).json() == {"user": "partner"}
        RAN.clear()
        assert refused(send(Client(), f"/api/{chain}", user.pk, **self.KEY), before)

    @pytest.mark.parametrize("chain", ["own", "own-key"])
    def test_a_service_key_names_no_account(self, chain):
        user = account()
        before = rows()
        with override_settings(SERVICE_API_KEY="service-key"):
            assert refused(send(Client(), f"/api/{chain}", user.pk, HTTP_X_API_KEY="service-key"),
                           before)

    @pytest.mark.parametrize("chain", ["own-session", "own-session-jwt"])
    def test_a_django_session(self, chain):
        mine, other = account(), account()
        before = rows()
        assert send(carrying("session", mine)[0], f"/api/{chain}", mine.pk,
                    HTTP_X_CSRFTOKEN="x").json() == {"user": str(mine.pk)}
        RAN.clear()
        assert refused(send(carrying("session", other)[0], f"/api/{chain}", mine.pk),
                       {**before, "users": rows()["users"]})

    @pytest.mark.parametrize("chain", ["own-jwt", "jwt-own", "ours-declared"])
    def test_the_jwt(self, chain):
        mine, other = account(), account()
        before = rows()
        assert send(carrying("cookie", mine)[0], f"/api/{chain}", mine.pk).json() == {
            "user": str(mine.pk)}
        RAN.clear()
        assert refused(send(carrying("cookie", other)[0], f"/api/{chain}", mine.pk), before)

    @pytest.mark.parametrize("chain", ["own", "own-jwt", "jwt-own", "own-key", "ours-declared"])
    def test_an_expired_jwt_of_the_account_is_unauthorized(self, chain):
        """As with core's own class: the client refreshes and repeats."""
        user = account()
        client = Client()
        client.cookies["stapel_jwt"] = expired(user)
        response = send(client, f"/api/{chain}", user.pk)
        assert (response.status_code, RAN) == (401, [])
        assert send(signed_in(user, client), f"/api/{chain}", user.pk).status_code == 200

    def test_an_opaque_bearer_names_nobody(self):
        user = account()
        before = rows()
        assert refused(send(Client(), "/api/own", user.pk, HTTP_AUTHORIZATION="Bearer opaque"),
                       before)


class TestBesideTheMiddleware:
    @pytest.fixture(autouse=True)
    def middleware(self, service):
        with override_settings(MIDDLEWARE=STACK):
            yield

    def both(self, jwt, own):
        return signed_in(own, carrying("cookie", jwt)[0])

    @pytest.mark.parametrize("chain", ["own", "own-alone", "own-jwt", "own-session", "ours-declared"])
    def test_the_class_signs_in_somebody_else(self, chain):
        mine, other = account(), account()
        client = self.both(jwt=mine, own=other)
        assert send(client, f"/api/{chain}").json() == {"user": str(other.pk)}
        RAN.clear()
        before = rows()
        assert refused(send(client, f"/api/{chain}", mine.pk), before)
        assert refused(send(client, f"/api/{chain}", other.pk), before)

    @pytest.mark.parametrize("chain", COMPARING)
    def test_the_same_person_by_both(self, chain):
        user = account()
        response = send(self.both(user, user), f"/api/{chain}", user.pk)
        assert response.json() == {"user": str(user.pk)}

    def test_only_the_jwt_which_the_class_does_not_read(self):
        user = account()
        response = send(carrying("cookie", user)[0], "/api/own", user.pk)
        assert (response.status_code, RAN) == (401, [])

    def test_a_class_without_the_call_answers_as_before(self):
        mine, other = account(), account()
        client = self.both(jwt=mine, own=other)
        assert send(client, "/api/silent", mine.pk).json() == {"user": str(other.pk)}


class TestNoStore:
    @pytest.mark.parametrize("middleware", [STACK, WITHOUT_JWT_MIDDLEWARE])
    def test_both_refusals(self, middleware):
        user = account()
        with override_settings(MIDDLEWARE=middleware):
            for value, status in ((user.pk, 409), ("me", 400)):
                response = send(Client(), "/api/jwt-own", value, "get")
                assert (response.status_code, response["Cache-Control"]) == (status, "no-store")

    def test_no_other_answer_changes(self):
        user = account()
        assert "Cache-Control" not in send(signed_in(user), "/api/own", user.pk)
        assert "Cache-Control" not in send(signed_in(user), "/api/nowhere")


# ---------------------------------------------------------------------------
# The flag and the checks
# ---------------------------------------------------------------------------

def routed(*chains, view=host.View):
    return [path(f"svc/api/{n}", view.as_view(authentication_classes=chain))
            for n, chain in enumerate(chains)]


class Actions(ViewSet):
    authentication_classes = [host.Own]

    def list(self, request):
        return Response()

    @action(detail=False, authentication_classes=[host.Silent])
    def other(self, request):
        return Response()


class ClassesAsProperty(host.View):
    @property
    def authentication_classes(self):
        return [host.Own]


class ClassesUnset(host.View):
    authentication_classes = None


class ClassesInASet(host.View):
    authentication_classes = frozenset({host.Own})


class Unreadable:
    def __getattr__(self, name):
        raise RuntimeError(name)


class ClassUnreadable(host.View):
    authentication_classes = [Unreadable()]


class BuildsTheRequest(host.View):
    authentication_classes = [host.Own]

    def initialize_request(self, request, *args, **kwargs):
        made = super().initialize_request(request, *args, **kwargs)
        made.authenticators = [host.Silent()]
        return made


def deployment(defaults, patterns=(), middleware=WITHOUT_JWT_MIDDLEWARE, **over):
    return override_settings(
        MIDDLEWARE=middleware, ROOT_URLCONF=host.urlconf(*patterns),
        REST_FRAMEWORK={
            "DEFAULT_AUTHENTICATION_CLASSES": [
                f"{c.__module__}.{c.__name__}" if isinstance(c, type) else c for c in defaults],
            "EXCEPTION_HANDLER": "stapel_core.django.api.errors.stapel_exception_handler"},
        **over,
    )


def flag():
    return Client().get("/svc/api/version/").json()["capabilities"]["expected_account"]


def found():
    from stapel_core.django.jwt.expected_account_checks import check_expected_account

    return check_expected_account()


OWN, JWT, SESSION = host.Own, JWTCookieAuthentication, SessionAuthentication
STATED = {"STAPEL_EXPECTED_ACCOUNT_CHECKED": True}

#: Nothing to name.
CLEAN = {
    "own": ([OWN], routed([OWN])),
    "no-routes": ([OWN], ()),
    "core's class": ([JWT], routed([JWT])),
    "subclass, untouched": ([host.OursUntouched], ()),
    "subclass, declared": ([host.OursDeclared], ()),
    "own, then session": ([OWN, SESSION], ()),
    "own, session, core's": ([OWN, SESSION, JWT], ()),
    "a key that calls": ([host.Key, OWN], routed([OWN, host.Key])),
    "a view for nobody": ([OWN], routed([])),
    "core's status view": ([OWN], [path("svc/api/status", JWTStatusView.as_view())]),
    "a plain view outside the api": ([OWN], [path("robots.txt", host.plain)]),
}
#: What the check names: the end of each name.
NAMED = {
    "silent": ([host.Silent], (), "Silent"),
    "a path that does not import": (["no.such.Class"], (), "DEFAULT_AUTHENTICATION_CLASSES']"),
    "nobody at all": ([], routed([]), "no authentication class of this service"),
    "django's": ([SESSION, BasicAuthentication], (), "SessionAuthentication"),
    "session first": ([SESSION, OWN], (), "SessionAuthentication"),
    "a silent key after": ([OWN, host.SilentKey], (), "SilentKey"),
    "a silent key before": ([host.SilentKey, OWN], (), "SilentKey"),
    "subclass, overridden": ([host.OursOverridden], (), "OursOverridden"),
    "subclass of own, overridden": ([host.OwnOverridden], (), "OwnOverridden"),
    "withdrawn": ([host.OwnWithdrawn], (), "OwnWithdrawn"),
    "one silent view": ([OWN], routed([OWN], [host.Silent]), "Silent"),
    "one silent view, nested": (
        [OWN], [path("v1/", include(routed([OWN], [host.Silent])))], "Silent"),
    "one silent action": ([OWN], [path("svc/api/other", Actions.as_view(
        {"get": "other"}, **Actions.other.kwargs))], "Silent"),
    "a plain view in the api": ([OWN], [path("svc/api/p", host.plain)], "plain"),
    "a plain view outside the schema": ([OWN], [path(
        "svc/api/p", contract_exempt("a file")(lambda request: None))], "<lambda>"),
}
#: Views whose classes cannot be read off the class.
UNTOLD = {
    "chooses": host.Chooses, "asks late": host.Late, "a property": ClassesAsProperty,
    "None": ClassesUnset, "a set": ClassesInASet, "raises": ClassUnreadable,
    "builds the request": BuildsTheRequest,
}
EVERY = {**CLEAN, **{k: v[:2] for k, v in NAMED.items()},
         **{k: ([OWN], [path("svc/api/u", v.as_view())]) for k, v in UNTOLD.items()}}


class TestTheFlag:
    @pytest.mark.parametrize("name", EVERY)
    def test_a_host_that_changes_nothing_gets_the_answer_it_had(self, name):
        with deployment(*EVERY[name]):
            assert flag() is False
        with deployment(*EVERY[name], middleware=STACK):
            assert flag() is True

    @pytest.mark.parametrize("name", EVERY)
    def test_the_host_states_it(self, name):
        with deployment(*EVERY[name], **STATED):
            assert flag() is True

    @pytest.mark.parametrize("value", [False, None, "", "false", 0])
    def test_only_true_states_it(self, value):
        with deployment([OWN], STAPEL_EXPECTED_ACCOUNT_CHECKED=value):
            assert flag() is False
        with deployment([OWN], middleware=STACK, STAPEL_EXPECTED_ACCOUNT_CHECKED=value):
            assert flag() is True

    def test_no_route_is_read_for_the_answer(self, monkeypatch):
        def unexpected(*args, **kwargs):
            raise AssertionError("the version endpoint walked the routes")

        monkeypatch.setattr("stapel_core.django.urlsurvey.iter_surface", unexpected)
        for over in ({}, STATED, {"middleware": STACK}):
            with deployment([OWN], **over):
                assert flag() is bool(over)

    @pytest.mark.parametrize("env, expected", [(None, False), ("true", True), ("0", False)])
    def test_the_shared_settings_read_the_environment(self, env, expected):
        environ = {k: v for k, v in os.environ.items() if k != "STAPEL_EXPECTED_ACCOUNT_CHECKED"}
        if env is not None:
            environ["STAPEL_EXPECTED_ACCOUNT_CHECKED"] = env
        out = subprocess.run(
            [sys.executable, "-c",
             "import os; os.environ['DJANGO_SETTINGS_MODULE']='stapel_core.django.settings'\n"
             "from django.conf import settings\n"
             "print(settings.STAPEL_EXPECTED_ACCOUNT_CHECKED)"],
            capture_output=True, text=True, check=True, cwd="/", env=environ)
        assert out.stdout.split()[-1] == str(expected)

    @pytest.mark.parametrize("name", ["own", "core's class", "own, then session"])
    def test_where_nothing_is_named_the_view_refuses(self, name):
        defaults, _ = CLEAN[name]
        mine, other = account(), account()
        client = signed_in(other, carrying("cookie", other)[0])
        before = rows()
        with deployment(defaults, routed(defaults)):
            assert refused(send(client, "/svc/api/0", mine.pk), before)


class TestTheCheck:
    def one(self, id):
        (finding,) = found()
        assert (finding.id, finding.level) == (f"stapel_core.jwt.{id}", INFO)
        return finding

    @pytest.mark.parametrize("name", CLEAN)
    def test_nothing_to_name(self, name):
        with deployment(*CLEAN[name], **STATED):
            assert found() == []
        with deployment(*CLEAN[name], middleware=STACK):
            assert found() == []
        with deployment(*CLEAN[name]):
            finding = self.one("I006")
            assert "STAPEL_EXPECTED_ACCOUNT_CHECKED = True" in finding.hint
            assert "without comparing" not in finding.msg

    @pytest.mark.parametrize("over", [{}, STATED], ids=["off", "stated"])
    @pytest.mark.parametrize("name", NAMED)
    def test_it_names_what_does_not_compare(self, name, over):
        *host_, ending = NAMED[name]
        with deployment(*host_, **over):
            assert f"{ending}." in self.one("I006").msg

    @pytest.mark.parametrize("over", [{}, STATED, {"middleware": STACK}],
                             ids=["off", "stated", "middleware"])
    @pytest.mark.parametrize("name", UNTOLD)
    def test_what_it_cannot_read_it_says_so(self, name, over):
        with deployment(*EVERY[name], **over):
            finding = self.one("I007" if "middleware" in over else "I006")
        assert finding.msg.endswith(f"Not possible to tell: {UNTOLD[name].__module__}."
                                    f"{UNTOLD[name].__qualname__}.")

    @pytest.mark.parametrize("middleware", [STACK, WITHOUT_JWT_MIDDLEWARE])
    @pytest.mark.parametrize("name", EVERY)
    def test_the_commands_pass(self, name, middleware):
        with deployment(*EVERY[name], middleware=middleware):
            call_command("check", tags=["stapel_expected_account"], fail_level="WARNING",
                         stdout=StringIO(), stderr=StringIO())

    def test_routes_that_cannot_be_walked(self, monkeypatch):
        def broken():
            yield from ()
            raise RuntimeError("no routes")

        monkeypatch.setattr("stapel_core.django.urlsurvey.iter_surface", broken)
        with deployment([OWN], **STATED):
            assert "Not possible to tell: the URLconf." in self.one("I006").msg

    def test_what_to_do(self):
        with deployment([OWN], routed([host.Silent])):
            finding = self.one("I006")
        assert "capabilities.expected_account = false" in finding.msg
        for text in (JWT_MIDDLEWARE, "enforce_expected_account(request, user, self)",
                     "checks_expected_account = True", "STAPEL_EXPECTED_ACCOUNT_CHECKED = True"):
            assert text in finding.hint
        with deployment([OWN], routed([host.Silent]), **STATED):
            assert "STAPEL_EXPECTED_ACCOUNT_CHECKED is on" in self.one("I006").msg

    def test_a_long_list_is_cut(self):
        patterns = [
            path(f"svc/api/{n}", type(f"V{n}", (host.Chooses,), {}).as_view()) for n in range(9)]
        with deployment([OWN], patterns):
            message = self.one("I006").msg
        assert "V4" in message and "V5" not in message and "4 more" in message

    @pytest.mark.parametrize("defaults, patterns, named", [
        ([host.Silent, JWT], (), ["Silent"]),
        ([JWT, SESSION], (), []),
        ([JWT, OWN, host.OursUntouched], routed([OWN], []), []),
        ([JWT], routed([host.SilentKey], [host.OursOverridden]), ["OursOverridden", "SilentKey"]),
        ([JWT], [path("svc/api/p", host.plain)], []),
    ])
    def test_beside_the_middleware_it_names_the_classes(self, defaults, patterns, named):
        with deployment(defaults, patterns, middleware=STACK):
            findings = found()
        assert [(f.id, f.level) for f in findings] == [("stapel_core.jwt.I007", INFO)] * bool(named)
        for name in named:
            assert f"tests.own_authentication.{name}" in findings[0].msg


# ---------------------------------------------------------------------------
# The documented example
# ---------------------------------------------------------------------------

REPO = Path(rule.__file__).resolve().parents[2]


def printed(where):
    if where == "docstring":
        # Compiled docstrings keep their indentation before Python 3.13 only.
        text = inspect.cleandoc(rule.enforce_expected_account.__doc__)
    else:
        text = (REPO / where).read_text()
    lines = text.splitlines()
    first = next(n for n, line in enumerate(lines) if "class HostAuthentication(" in line)
    margin = len(lines[first]) - len(lines[first].lstrip())
    body = [lines[first]]
    for line in lines[first + 1:]:
        if line.strip() and not line.startswith(" " * (margin + 4)):
            break
        body.append(line)
    return textwrap.dedent("\n".join(body))


@pytest.mark.parametrize("where", ["MODULE.md", "CHANGELOG.md", "docstring"])
def test_the_printed_example(where):
    from django.contrib.auth import get_user_model

    names = {
        "BaseAuthentication": host.BaseAuthentication, "get_user_model": get_user_model,
        "enforce_expected_account": rule.enforce_expected_account,
        "read_credential": host._own_id,
    }
    exec(printed(where), names)
    example = names["HostAuthentication"]
    mine, unknown = account(), str(uuid.uuid4())
    with deployment([OWN], [path("svc/api/e", host.View.as_view(
            authentication_classes=[example]))], **STATED):
        before = rows()
        assert found() == []
        assert refused(send(signed_in(unknown), "/svc/api/e", mine.pk), before)
        assert refused(send(Client(), "/svc/api/e", mine.pk), before)
        assert send(Client(), "/svc/api/e").json() == {"user": None}
        for named in (unknown, None):
            assert send(signed_in(unknown), "/svc/api/e", named).json() == {"user": unknown}


# ---------------------------------------------------------------------------
# Whose id it is
# ---------------------------------------------------------------------------

class TestAnotherModelsRow:
    """Integer keys: the same number exists in more than one table."""

    @pytest.fixture(autouse=True)
    def integer_ids(self, service):
        with override_settings(AUTH_USER_MODEL="auth.User"):
            yield

    def ask(self, rf, account_, named=7):
        rule.enforce_expected_account(
            rf.get("/", HTTP_X_STAPEL_EXPECTED_ACCOUNT=str(named)), account_)

    def passing(self):
        from django.contrib.auth.models import User as Row
        from django.utils.functional import SimpleLazyObject

        with isolate_apps():
            class Proxy(Row):
                class Meta:
                    proxy = True
                    app_label = "auth"

        return [Row(pk=7), Proxy(pk=7), SimpleLazyObject(lambda: Row(pk=7)), 7, "7"]

    def test_the_accounts_own(self, rf):
        for given in self.passing():
            self.ask(rf, given)
            with pytest.raises(rule.ExpectedAccountRefused):
                self.ask(rf, given, named=8)

    def test_where_the_user_model_is_a_proxy(self, rf):
        row, proxy = self.passing()[:2]
        with patch("django.contrib.auth.get_user_model", return_value=type(proxy)):
            self.ask(rf, row)
            self.ask(rf, proxy)

    def test_anothers(self, rf):
        from django.contrib.auth.models import Group

        partner = host.Partner()
        partner.pk = 7
        spelt = type("Principal", (), {"id": 7, "__str__": lambda self: "7"})()
        for given in (partner, Group(pk=7), type("Pk", (), {"pk": 7})(), {"pk": 7}, True, spelt,
                      7.0, b"7", (7,)):
            with pytest.raises(rule.ExpectedAccountRefused) as caught:
                self.ask(rf, given)
            assert caught.value.http_status == 409


class TestATextKey:
    @pytest.fixture(autouse=True)
    def text_ids(self, service):
        with isolate_apps():
            class Named(models.Model):
                login = models.CharField(primary_key=True, max_length=20)
                is_authenticated = True

                class Meta:
                    app_label = "named"
        self.model = Named
        with patch("django.contrib.auth.get_user_model", return_value=Named):
            yield

    @pytest.mark.parametrize("named, given, same", [
        ("Al", "Al", True), ("Al", "al", False), ("Al", " Al", False), ("Al", "Al ", False),
        ("None", None, False), ("None", "None", True), ("True", True, False),
    ])
    def test_the_id_as_it_is(self, rf, named, given, same):
        request = rf.get("/", HTTP_X_STAPEL_EXPECTED_ACCOUNT=named)
        given_forms = [self.model(login=given)] + ([given] if given is not None else [])
        for form in given_forms:
            if same:
                rule.enforce_expected_account(request, form)
            else:
                with pytest.raises(rule.ExpectedAccountRefused):
                    rule.enforce_expected_account(request, form)


class Code:
    """A key type of a host's own: no str, int or UUID."""

    def __init__(self, text):
        self.text = text

    def __str__(self):
        return self.text


class CodeField(models.CharField):
    def to_python(self, value):
        return value if isinstance(value, Code) else Code(str(value))


class TestAKeyOfAnotherType:
    @pytest.mark.parametrize("field, key", [
        (models.DecimalField(primary_key=True, max_digits=9, decimal_places=0), Decimal),
        (CodeField(primary_key=True, max_length=20), Code),
    ], ids=["decimal", "own"])
    def test_the_row_and_the_id(self, rf, field, key):
        with isolate_apps():
            keyed = type("Keyed", (models.Model,), {
                "__module__": __name__, "number": field, "is_authenticated": True,
                "Meta": type("Meta", (), {"app_label": "keyed"})})
        request = rf.get("/", HTTP_X_STAPEL_EXPECTED_ACCOUNT="7")
        with patch("django.contrib.auth.get_user_model", return_value=keyed):
            for given in (key("7"), keyed(number=key("7"))):
                rule.enforce_expected_account(request, given)
            for given in (key("8"), keyed(number=key("8"))):
                with pytest.raises(rule.ExpectedAccountRefused) as caught:
                    rule.enforce_expected_account(request, given)
                assert caught.value.http_status == 409


# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------

class OwnSocketMiddleware:
    """A host's own: it reads its cookie, calls the function and closes."""

    def __init__(self, inner, calls=True):
        self.inner, self.calls = inner, calls

    async def __call__(self, scope, receive, send_):
        uid = scope["own_user_id"]
        if self.calls:
            try:
                rule.enforce_expected_account(scope, uid)
            except rule.ExpectedAccountRefused as refused_:
                await send_({"type": "websocket.close", "code": refused_.close_code})
                return
        await self.inner(scope, receive, send_)


def handshake(uid, named=None, form="query", calls=True):
    scope = {"type": "websocket", "own_user_id": uid, "headers": [], "query_string": b""}
    if named is not None and form == "query":
        scope["query_string"] = f"expected_account={named}".encode()
    elif named is not None:
        scope["headers"] = [(b"x-stapel-expected-account", str(named).encode())]
    seen = []

    async def inner(scope, receive, send_):
        seen.append("open")

    async def send_(message):
        seen.append(message["code"])

    async_to_sync(OwnSocketMiddleware(inner, calls))(scope, None, send_)
    return seen


@pytest.mark.parametrize("form", ["query", "header"])
def test_a_socket_middleware_of_the_hosts_own(form):
    mine, other = str(uuid.uuid4()), str(uuid.uuid4())
    assert handshake(mine) == handshake(None) == ["open"]
    assert handshake(mine, mine.upper(), form) == ["open"]
    assert handshake(other, mine, form) == [4409]
    assert handshake(None, mine, form) == [4409]
    assert handshake(mine, "me", form) == [4400]
    assert handshake(other, mine, form, calls=False) == ["open"]


def test_both_tokens_are_in_use_here():
    """The harness signs in by the JWT and by the host's cookie independently."""
    user = account()
    assert tokens(user)[0] and send(signed_in(user), "/api/jwt-own").json() == {
        "user": str(user.pk)}
