"""A delegated token minted by this tree is refused by a released core.

Services upgrade one at a time, so a delegated token will meet services that
run a core without this feature. They must refuse it. The token is minted
here; a separate interpreter with the released wheel verifies it through its
``validate_token``, its DRF authentication class, its middleware and its
Django backend. A control access token from the same key must pass there, or
the refusal proves nothing.

Opt-in, because it needs a second environment::

    uv venv /tmp/old && VIRTUAL_ENV=/tmp/old uv pip install stapel-core==0.99.5
    STAPEL_CROSS_VERSION_PYTHON=/tmp/old/bin/python pytest tests/test_delegation_cross_version.py -s

Without the variable the test reports NOT ARMED and skips, unless
``STAPEL_CROSS_VERSION_REQUIRED=1`` is set (CI sets both): then a missing
interpreter is a failure, so the CI step cannot go green by skipping.
"""
import json
import os
import subprocess
import tempfile

import pytest
from django.contrib.auth import get_user_model

OLD_PYTHON = os.environ.get("STAPEL_CROSS_VERSION_PYTHON")

_DRIVER = r'''
import json, sys
import importlib.metadata as md
from stapel_core.testing import configure_django
configure_django(installed_apps=[], extra_settings={
    "CACHES": {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
})
from django.test import RequestFactory
from rest_framework.request import Request
from stapel_core.django.jwt.provider import jwt_provider
from stapel_core.django.jwt.authentication import JWTCookieAuthentication
from stapel_core.django.jwt.backends import JWTAuthBackend
from stapel_core.django.jwt.middleware import JWTAuthMiddleware

delegated, access = sys.argv[1], sys.argv[2]
req = RequestFactory().get("/api/items", HTTP_AUTHORIZATION="Bearer " + delegated)
seen = {}
mw =JWTAuthMiddleware(lambda r: None)
mw._login_user = lambda r, d: seen.setdefault("login", d)
mw.process_request(req)
print(json.dumps({
    "version": md.version("stapel-core"),
    "validate_token(delegated)": jwt_provider.validate_token(delegated),
    "drf_class(delegated)": JWTCookieAuthentication().authenticate(Request(req)),
    "backend(delegated)": JWTAuthBackend().authenticate(None, jwt_token=delegated),
    "middleware_login(delegated)": seen.get("login"),
    "control validate_token(access) user_id": (jwt_provider.validate_token(access) or {}).get("user_id"),
}, default=str))
'''


REQUIRED = os.environ.get("STAPEL_CROSS_VERSION_REQUIRED") == "1"


@pytest.mark.django_db
@pytest.mark.skipif(
    not OLD_PYTHON and not REQUIRED, reason="NOT ARMED: set STAPEL_CROSS_VERSION_PYTHON"
)
def test_released_core_refuses_a_delegated_token():
    if not OLD_PYTHON:
        pytest.fail("STAPEL_CROSS_VERSION_REQUIRED=1 but STAPEL_CROSS_VERSION_PYTHON is unset")
    from stapel_core.django.jwt.provider import jwt_provider
    from stapel_core.django.jwt.utils import serialize_user_to_jwt_data

    jwt_provider.reset()
    user = get_user_model().objects.create(username="xv", email="xv@example.com")
    delegated = jwt_provider.create_delegated_token(
        user, scope="items.read", actor="client-1", session_id="sess-1"
    )
    access, _ = jwt_provider.create_tokens_from_data(serialize_user_to_jwt_data(user))

    with tempfile.TemporaryDirectory() as scratch:
        driver = os.path.join(scratch, "driver.py")
        with open(driver, "w") as fh:
            fh.write(_DRIVER)
        out = subprocess.run(
            [OLD_PYTHON, "-I", driver, delegated, access],
            cwd=scratch, capture_output=True, text=True, timeout=120,
        )
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout.strip().splitlines()[-1])
    print(json.dumps(result, indent=2))

    assert result["control validate_token(access) user_id"] == str(user.pk), (
        "the released core does not accept a plain access token from this key: "
        "the refusals below would prove nothing"
    )
    assert result["validate_token(delegated)"] is None
    assert result["drf_class(delegated)"] is None
    assert result["backend(delegated)"] is None
    assert result["middleware_login(delegated)"] is None
