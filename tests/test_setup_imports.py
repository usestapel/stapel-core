"""``django.setup()`` with core installed does not import DRF's views: DRF binds
its defaults there, and a later app may still set them in ``ready()``."""
import json
import subprocess
import sys

import pytest

HOST = '''
import json, sys, types
from django.apps import AppConfig
from django.conf import settings

package = types.ModuleType("hostapp")
package.__path__ = []
sys.modules["hostapp"] = package


class HostConfig(AppConfig):
    name = label = "hostapp"
    path = "/"

    def ready(self):
        from rest_framework.settings import api_settings
        settings.REST_FRAMEWORK = {
            "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"]}
        api_settings.reload()


HostConfig.__module__ = "hostapp"
package.HostConfig = HostConfig
from stapel_core.testing import configure_django
configure_django(
    installed_apps=["stapel_core.django.apps.CommonDjangoConfig", *%r],
    extra_settings=%r, rest_framework={})
loaded = sorted(m for m in sys.modules if m.startswith(("rest_framework", "stapel_core.django.jwt")))
from rest_framework.views import APIView
from django.core.management import call_command
import io
call_command("check", tags=["stapel_expected_account"], stdout=io.StringIO(), stderr=io.StringIO())
print(json.dumps([loaded, [c.__name__ for c in APIView.permission_classes]]))
'''

#: What core loads of the two packages while apps start.
LOADED = [
    "rest_framework", "rest_framework.apps", "rest_framework.checks", "rest_framework.settings",
    "stapel_core.django.jwt", "stapel_core.django.jwt.cookie_checks",
    "stapel_core.django.jwt.deactivation", "stapel_core.django.jwt.delegation_checks",
    "stapel_core.django.jwt.expected_account_checks", "stapel_core.django.jwt.privileges",
    "stapel_core.django.jwt.tombstone", "stapel_core.django.jwt.utils",
    "stapel_core.django.jwt.ws_origin",
]
USERS = ["stapel_core.django.users", "stapel_core.django.outbox"]


@pytest.mark.parametrize("apps, extra", [([], {}), (USERS, {"AUTH_USER_MODEL": "users.User"})],
                         ids=["core", "users"])
@pytest.mark.parametrize("host, permission", [([], "AllowAny"), (["hostapp.HostConfig"], "IsAuthenticated")],
                         ids=["alone", "an app after it"])
def test_setup_leaves_the_views_of_drf_alone(apps, extra, host, permission):
    out = subprocess.run([sys.executable, "-c", HOST % ([*apps, *host], extra)],
                         capture_output=True, text=True, cwd="/")
    assert out.returncode == 0, out.stderr[-2000:]
    loaded, permissions = json.loads(out.stdout.splitlines()[-1])
    assert loaded == LOADED
    assert permissions == [permission]
