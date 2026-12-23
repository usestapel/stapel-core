"""Redirect targets are validated as same-site paths.

The validator (``stapel_core.django.redirects``) as a table, then every core
view that takes its destination from the request: a target of this deployment
is followed, anything else falls back to the view's own default.
"""
import itertools
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.http import HttpResponseRedirect
from django.test import RequestFactory, override_settings

from stapel_core.django.jwt import utils as jwt_utils
from stapel_core.django.jwt.login_views import JWTCookieLoginView
from stapel_core.django.redirects import is_safe_redirect_target, safe_redirect_path
from stapel_core.sites import reset_sites_cache

rf = RequestFactory()

# An empty URLconf: redirect() looks its argument up as a URL name first.
_URLCONF = "test_redirect_targets_urlconf"
sys.modules.setdefault(_URLCONF, types.ModuleType(_URLCONF)).urlpatterns = []

DEFAULT = "/default/"

SITES = {"sites": [{"host": "example.org", "aliases": ["www.example.org"]}]}


@pytest.fixture(autouse=True)
def _clean_registry(monkeypatch):
    monkeypatch.delenv("STAPEL_SITES_FILE", raising=False)
    monkeypatch.delenv("STAPEL_SITES_JSON", raising=False)
    reset_sites_cache()
    yield
    reset_sites_cache()


@pytest.fixture
def sites():
    with override_settings(STAPEL_SITES=SITES):
        reset_sites_cache()
        yield
    reset_sites_cache()


# ---------------------------------------------------------------------------
# The validator
# ---------------------------------------------------------------------------

SAME_SITE = [
    "/",
    "/svc/admin/",
    "/svc/admin/?q=a%20b&next=%2Fx%2F#top",
    "/search/?q=two words",
    "/search/?q=line%0Abreak%5C&ref=https://other.example/",
    "/a//b/",
    "/files/a%2Fb/",
    "/files/a%20b%20/",
    "/sale/50%25-off/",
    "/@user/;v=1/a:b",
    "/каталог/товар/",
    "/%D0%BA%D0%B0%D1%82%D0%B0%D0%BB%D0%BE%D0%B3/",
    "/.well-known/x",
    "/a...b/",
    "/" + "a" * 2047,
    "http://testserver/svc/",
    "https://testserver/svc/?a=1",
    "https://testserver",
]

NOT_SAME_SITE = [
    # not a usable value
    None, "", " ", 1, True, b"/svc/", ["/svc/"], object(),
    # not a path from the root, not a full URL
    "svc/", "admin:index", "?a=1", "#top", "%2Fsvc%2F", "./svc/", "../svc/",
    "https:", "https:/svc/", "https:svc", "https:///svc/", ":///svc/",
    # another host
    "https://other.example/", "http://other.example/",
    "https://testserver.other.example/", "https://other.example/testserver",
    "https://testserver:8443/", "https://[::1/", "https://test%73erver/",
    "//other.example/", "///other.example/", "////other.example/", "//testserver/",
    # userinfo
    "https://testserver@other.example/", "https://user@testserver/",
    "https://user:pw@testserver/", "https://other.example\\@testserver/",
    # other schemes
    "javascript:alert(1)", "JavaScript:alert(1)", "data:text/html,x",
    "vbscript:x", "file:///etc/hosts", "ftp://testserver/", "mailto:a@b.example",
    "javascript://testserver/%0Ax",
    # whitespace and control characters
    " /svc/", "/svc/ ", "\t/svc/", "/svc/\n", "\u00a0/svc/", "/\t/other.example/",
    "/\n/other.example/", "/svc/\r\nX: y", "/svc/\x00", "\x01/svc/", "/svc/\x7f",
    "java\tscript:alert(1)", "ht\ntps://testserver/", "/svc/\x85x", "/svc/\ud800",
    # backslashes
    "\\", "/\\other.example/", "\\\\other.example/", "\\/other.example/",
    "/svc\\x", "https:\\\\other.example/", "/svc/?q=a\\b",
    # the same, percent-encoded in the path
    "/%2Fother.example/", "/%2f%2fother.example/", "%2F%2Fother.example/",
    "/%5Cother.example/", "/%5c%5cother.example/", "/%09/other.example/",
    "/svc/%0D%0AX", "/svc/%00", "https%3A%2F%2Fother.example/",
    "https://testserver/%2Fother.example/", "https://testserver//other.example/",
    # encoded more than once, or not UTF-8
    "/%252Fother.example/", "/%25252Fother.example/", "/%255Cother.example/",
    "/svc/%ff/", "/%c0%af/",
    # dot segments
    "/.", "/..", "/.//other.example/", "/svc/..//other.example/", "/%2e%2e/svc/",
    # too long, as text or once encoded
    "/" + "a" * 2048, "/" + "\U0001f600" * 1000,
]


@pytest.mark.parametrize("value", SAME_SITE, ids=lambda v: ascii(v)[:50])
def test_same_site_target_is_returned_unchanged(value):
    request = rf.get("/")
    assert is_safe_redirect_target(value, request=request) is True
    assert safe_redirect_path(value, default=DEFAULT, request=request) == value


@pytest.mark.parametrize("value", NOT_SAME_SITE, ids=lambda v: ascii(v)[:50])
def test_any_other_target_becomes_the_default(value):
    request = rf.get("/")
    assert is_safe_redirect_target(value, request=request) is False
    assert safe_redirect_path(value, default=DEFAULT, request=request) == DEFAULT


def test_every_accepted_combination_stays_on_the_host():
    """Whatever is accepted resolves to the request's own origin and builds a
    response, over every short combination of the characters that matter."""
    parts = ["/", "\\", "\t", " ", "%2F", "%5C", "%25", ".", ":", "@", "?", "https:", "o.example"]
    accepted = 0
    for size in range(1, 6):
        for combo in itertools.product(parts, repeat=size):
            value = "".join(combo)
            if not is_safe_redirect_target(value):
                continue
            accepted += 1
            location = HttpResponseRedirect(value).url
            assert location[0] == "/" and location[1:2] not in ("/", "\\"), value
            assert not urlsplit(location).netloc, value
    assert accepted > 1000


def test_a_full_url_needs_a_known_host():
    assert not is_safe_redirect_target("https://testserver/")
    assert is_safe_redirect_target("https://app.example/", allowed_hosts="app.example")
    assert is_safe_redirect_target("https://app.example/", allowed_hosts=["app.example"])
    assert not is_safe_redirect_target("https://app.example/", allowed_hosts=["*"])
    assert not is_safe_redirect_target("https://a.app.example/", allowed_hosts=[".app.example"])


def test_https_follows_the_request():
    allowed = {"allowed_hosts": ["app.example"]}
    assert is_safe_redirect_target("http://app.example/", request=rf.get("/"), **allowed)
    secure = rf.get("/", secure=True)
    assert not is_safe_redirect_target("http://app.example/", request=secure, **allowed)
    assert is_safe_redirect_target("https://app.example/", request=secure, **allowed)
    assert not is_safe_redirect_target("http://app.example/", **allowed)


def test_an_unusable_host_header_leaves_paths_only():
    request = rf.get("/", HTTP_HOST="not-served.example")
    with override_settings(ALLOWED_HOSTS=["testserver"]):
        assert not is_safe_redirect_target("https://not-served.example/", request=request)
        assert is_safe_redirect_target("/svc/", request=request)


def test_registered_sites_are_accepted_over_https(sites):
    request = rf.get("/")
    assert is_safe_redirect_target("https://example.org/x/", request=request)
    assert is_safe_redirect_target("https://www.example.org/x/")
    assert not is_safe_redirect_target("http://example.org/x/", request=request)
    assert not is_safe_redirect_target("https://example.org:8443/", request=request)
    assert not is_safe_redirect_target("https://example.org//x/", request=request)
    assert not is_safe_redirect_target("https://a.example.org/", request=request)


def test_a_registry_that_does_not_parse_adds_no_host():
    with override_settings(STAPEL_SITES={"sites": [{"host": "https://example.org"}]}):
        reset_sites_cache()
        assert not is_safe_redirect_target("https://example.org/", request=rf.get("/"))


# ---------------------------------------------------------------------------
# The views
# ---------------------------------------------------------------------------

ELSEWHERE = ["https://other.example/", "//other.example/", "/%2Fother.example/", "admin", " /svc/"]


def _login_request(method, query=None, data=None, user=None):
    path = "/auth/admin/login/"
    if query:
        path = f"{path}?{urlencode(query)}"
    request = getattr(rf, method)(path, data or {})
    request.session = MagicMock()
    request.user = user or SimpleNamespace(is_authenticated=False)
    return request


STAFF = SimpleNamespace(is_authenticated=True, is_staff=True, is_superuser=False)


@pytest.mark.urls(_URLCONF)
class TestSignedInStaffOnTheLoginPage:
    @pytest.mark.parametrize("target", ELSEWHERE)
    def test_goes_to_the_admin_index_instead(self, target):
        response = JWTCookieLoginView.as_view()(
            _login_request("get", {"next": target}, user=STAFF)
        )
        assert (response.status_code, response.url) == (302, "/auth/admin/")

    @pytest.mark.parametrize("target", ["/svc/admin/?a=1", "http://testserver/svc/"])
    def test_follows_a_same_site_target(self, target):
        response = JWTCookieLoginView.as_view()(
            _login_request("get", {"next": target}, user=STAFF)
        )
        assert (response.status_code, response.url) == (302, target)

    def test_follows_a_registered_site(self, sites):
        response = JWTCookieLoginView.as_view()(
            _login_request("get", {"next": "https://example.org/x/"}, user=STAFF)
        )
        assert response.url == "https://example.org/x/"

    def test_follows_a_host_the_view_lists(self):
        view = JWTCookieLoginView.as_view(success_url_allowed_hosts={"app.example"})
        response = view(
            _login_request("get", {"next": "https://app.example/x/"}, user=STAFF)
        )
        assert response.url == "https://app.example/x/"


@pytest.mark.urls(_URLCONF)
class TestAfterTheLoginForm:
    @pytest.fixture(autouse=True)
    def _landing(self, settings):
        settings.LOGIN_REDIRECT_URL = "/landing/"

    def _submit(self, request):
        view = JWTCookieLoginView()
        view.setup(request)
        form = MagicMock()
        form.get_user.return_value = STAFF
        with (
            patch("stapel_core.django.jwt.login_views.login"),
            patch("django.contrib.auth.views.auth_login"),
            patch("stapel_core.django.jwt.login_views.jwt_provider") as provider,
        ):
            provider.create_tokens.return_value = ("acc.tok", "ref.tok")
            return view.form_valid(form)

    @pytest.mark.parametrize("where", ["query", "data"])
    @pytest.mark.parametrize("target", ELSEWHERE)
    def test_goes_to_the_default_page_instead(self, target, where):
        response = self._submit(_login_request("post", **{where: {"next": target}}))
        assert (response.status_code, response.url) == (302, "/landing/")
        assert response.cookies["stapel_jwt"].value == "acc.tok"

    @pytest.mark.parametrize("where", ["query", "data"])
    def test_follows_a_same_site_target(self, where):
        response = self._submit(_login_request("post", **{where: {"next": "/svc/"}}))
        assert response.url == "/svc/"

    def test_the_form_carries_only_a_validated_target(self):
        for target, expected in (("/%2Fother.example/", ""), ("/svc/", "/svc/")):
            request = _login_request("get", {"next": target})
            assert JWTCookieLoginView().get_redirect_url(request) == expected


@pytest.mark.urls(_URLCONF)
class TestCentralizedAdminLogin:
    def _next(self, query):
        site = MagicMock()
        with override_settings(URL_PREFIX="svc/"):
            jwt_utils.setup_centralized_admin_login(site)
        response = site.login(rf.get("/svc/admin/login/", query))
        assert response.status_code == 302
        parts = urlsplit(response.url)
        assert parts.path == "/auth/admin/login/"
        return parse_qs(parts.query).get("next")

    @pytest.mark.parametrize("target", ELSEWHERE)
    def test_passes_on_the_service_admin_instead(self, target):
        assert self._next({"next": target}) == ["/svc/admin/"]

    def test_passes_on_a_same_site_target(self):
        assert self._next({"next": "/svc/admin/x/"}) == ["/svc/admin/x/"]
        assert self._next({}) == ["/svc/admin/"]

    def test_the_login_page_itself_is_not_passed_on(self):
        assert self._next({"next": "/auth/admin/login/"}) is None
