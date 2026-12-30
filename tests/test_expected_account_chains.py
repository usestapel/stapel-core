"""Chains of up to four authentication classes and a request that names an
account: whatever 0.109.5 refused is not served as somebody else, and a chain
without a statement of the host's gets exactly the answer it had.

The answers of 0.109.5 are data, ``expected_account_chains_0_109_5.txt``, made
by ``pin_expected_account_chains.py`` with the code of that release."""
import itertools
from pathlib import Path

import pytest
from django.contrib.auth.middleware import AuthenticationMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from rest_framework.authentication import BaseAuthentication, SessionAuthentication
from rest_framework.exceptions import APIException, AuthenticationFailed
from rest_framework.request import Request

from stapel_core.django.jwt import expected_account as rule
from stapel_core.django.jwt.authentication import JWTCookieAuthentication
from stapel_core.django.jwt.middleware import JWTAuthMiddleware
from tests.test_expected_account import account, expired, tokens
from tests.test_guest_flag_sync import serving

pytestmark = pytest.mark.django_db

PEOPLE = {}


class Reads(BaseAuthentication):
    """Signs in by a header of its own."""

    header = None

    def person(self, request):
        return PEOPLE.get(request.META.get(self.header))

    def authenticate(self, request):
        found = self.person(request)
        return (found, None) if found else None


class Silent(Reads):
    header = "HTTP_X_SILENT"


class Host(Reads):
    header = "HTTP_X_OWN"
    checks_expected_account = True

    def authenticate(self, request):
        found = self.person(request)
        rule.enforce_expected_account(request, found, self)
        return (found, None) if found else None


class Core(JWTCookieAuthentication):
    """A subclass that reads one more credential and keeps ``authenticate``."""

    def _authenticate(self, request):
        found = PEOPLE.get(request.META.get("HTTP_X_CORE"))
        return (found, None) if found else super()._authenticate(request)


class Nobody(BaseAuthentication):
    def authenticate(self, request):
        return None


class Raises(BaseAuthentication):
    def authenticate(self, request):
        raise AuthenticationFailed()


KINDS = [JWTCookieAuthentication, Core, Host, Silent, Nobody, Raises]
#: One letter for a class, and one for an answer, in the pinned file.
LETTERS = dict(zip([*KINDS, SessionAuthentication], "JCHSNRD"))
ANSWERS = {"A": "A", "B": "B", "nobody": "-", 401: "1", 403: "3", 409: "9"}
PINNED = Path(__file__).with_name("expected_account_chains_0_109_5.txt")
#: What the request carries, by the account it is: A is the one it names.
CARRIED = [
    {}, {"HTTP_X_SILENT": "B"}, {"HTTP_X_OWN": "A"}, {"HTTP_X_OWN": "A", "HTTP_X_SILENT": "B"},
    {"HTTP_X_OWN": "B"}, {"HTTP_X_CORE": "A"}, {"HTTP_X_CORE": "B"},
    {"jwt": "A"}, {"jwt": "A", "HTTP_X_SILENT": "B", "HTTP_X_OWN": "B"}, {"jwt": "B"},
    {"expired": "A", "HTTP_X_SILENT": "B"},
    {"session": "A"}, {"session": "B"}, {"session": "B", "HTTP_X_OWN": "A"},
]
LONG = CARRIED[1:4]


@pytest.fixture(autouse=True)
def service():
    with serving(MIDDLEWARE=[]):
        PEOPLE.update(A=account(), B=account())
        yield
    PEOPLE.clear()


def request_with(carried, middleware):
    """``(request, answer of the middleware)``."""
    from django.contrib.auth import login

    carried = dict(carried)
    cookie, session = None, carried.pop("session", None)
    if "jwt" in carried:
        cookie = tokens(PEOPLE[carried.pop("jwt")])[0]
    elif "expired" in carried:
        cookie = expired(PEOPLE[carried.pop("expired")])
    http = RequestFactory().get(
        "/api/x", HTTP_X_STAPEL_EXPECTED_ACCOUNT=str(PEOPLE["A"].pk), **carried)
    if cookie:
        http.COOKIES["stapel_jwt"] = cookie
    SessionMiddleware(lambda r: None).process_request(http)
    AuthenticationMiddleware(lambda r: None).process_request(http)
    if session:
        login(http, PEOPLE[session], backend="django.contrib.auth.backends.ModelBackend")
    answer = JWTAuthMiddleware(lambda r: None).process_request(http) if middleware else None
    return http, answer


def outcome(http, chain):
    """The status of a refusal, or who the view would run as."""
    before = http.user
    try:
        user = Request(http, authenticators=[kind() for kind in chain]).user
        return "nobody" if not user.is_authenticated else (
            "A" if user.pk == PEOPLE["A"].pk else "B")
    except APIException as refused:
        return refused.status_code
    finally:
        http.user = before


def name(chain):
    return "".join(LETTERS[kind] for kind in chain)


def up_to_three():
    for length in (1, 2, 3):
        yield from itertools.product([*KINDS, SessionAuthentication], repeat=length)


def of_four():
    return itertools.product(KINDS, repeat=4)


def pinned():
    """``{chain: its answers, one letter for a request}``."""
    answers, found = None, {}
    for line in PINNED.read_text().splitlines():
        if line.startswith("="):
            answers = line[1:].strip()
        elif not line.startswith("#"):
            found.update(dict.fromkeys(line.split(), answers))
    return found


OLD = pinned() if PINNED.exists() else {}


def compare(http, chain, column):
    old = {letter: answer for answer, letter in ANSWERS.items()}[OLD[name(chain)][column]]
    new = outcome(http, chain)
    if isinstance(old, int):
        assert new == "A" or isinstance(new, int), (chain, old, new)
    if Host not in chain:
        assert new == old, chain
    if new in ("B", "nobody"):
        assert new == old, chain
        assert not all(rule._class_compares(kind) for kind in chain), chain


def test_every_chain_is_pinned():
    assert set(OLD) == {name(chain) for chain in [*up_to_three(), *of_four()]}


@pytest.mark.parametrize("middleware", [False, True])
@pytest.mark.parametrize("carried", CARRIED, ids=str)
def test_up_to_three(carried, middleware):
    http, answer = request_with(carried, middleware)
    if answer is not None:
        assert answer.status_code == 409
        return
    column = CARRIED.index(carried) + len(CARRIED) * middleware
    for chain in up_to_three():
        compare(http, chain, column)


@pytest.mark.parametrize("carried", LONG, ids=str)
def test_four(carried):
    """With the middleware these requests are 409 before any chain."""
    http, _ = request_with(carried, False)
    assert request_with(carried, True)[1].status_code == 409
    for chain in of_four():
        compare(http, chain, LONG.index(carried))


@pytest.mark.parametrize("chain, carried, expected", [
    ([JWTCookieAuthentication, Silent, JWTCookieAuthentication], {"HTTP_X_SILENT": "B"}, 409),
    ([JWTCookieAuthentication, Host], {"HTTP_X_OWN": "A"}, "A"),
    ([JWTCookieAuthentication, Host, Silent], {"HTTP_X_OWN": "A"}, 409),
    ([JWTCookieAuthentication, Host, SessionAuthentication], {"HTTP_X_OWN": "A"}, "A"),
    ([JWTCookieAuthentication, Host, SessionAuthentication],
     {"session": "B", "HTTP_X_OWN": "A"}, "A"),
    ([JWTCookieAuthentication, Silent, SessionAuthentication], {"session": "A"}, "A"),
    ([Host, JWTCookieAuthentication], {"jwt": "A"}, "A"),
    ([Host, Host], {}, 409),
    ([Host, SessionAuthentication], {"session": "A"}, "A"),
    ([Host, Silent, SessionAuthentication], {"session": "A", "HTTP_X_SILENT": "B"}, 401),
    ([Host, SessionAuthentication, Silent], {"session": "A", "HTTP_X_SILENT": "B"}, 401),
])
def test_who_is_left_to_decide(chain, carried, expected):
    assert outcome(request_with(carried, False)[0], chain) == expected
