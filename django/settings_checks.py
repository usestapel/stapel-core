"""Settings-module checks (tag ``stapel_settings``).

Registered by importing any part of ``stapel_core.django``, not by the core
app: both findings are about processes in which that app is absent.

Checks
------
W001  ``stapel_core.settings.W001`` — the settings module used core's settings
      helpers (``stapel_core.django.settings``, or ``openapi.swagger``, which
      reads it) and the core app is not installed. The settings are used, while
      everything ``CommonDjangoConfig.ready()`` does (start-up refusals,
      re-applying ``REST_FRAMEWORK``, the other checks) is silently missing.
      Warning, because running without the core app is a documented layout.
E002  ``stapel_core.settings.E002`` — the settings module failed to import and
      Django runs on its defaults. It happens when something the module
      imported used ``django.conf.settings`` before the module finished:
      Django keeps the settings object built at that moment, and management
      commands go on with no installed apps. The finding carries the original
      error.

What this does not catch
------------------------
* E002 is registered by importing this package. A settings module that fails
  before it imports anything from ``stapel_core.django`` registers nothing.
* W001 is silent when the package of the settings module imports a layer in
  its own ``__init__.py``: the settings module does not exist yet then.
* Commands that run no system checks (``shell``, ``diffsettings``).
"""
from __future__ import annotations

import os
import sys
from importlib import import_module

from django.core import checks

W001_CORE_APP_MISSING = "stapel_core.settings.W001"
E002_SETTINGS_MODULE_FAILED = "stapel_core.settings.E002"

CORE_APP = "stapel_core.django"
CORE_APP_CONFIG = "stapel_core.django.apps.CommonDjangoConfig"

_imported_by_settings_module = False


def note_settings_import() -> None:
    """Called by ``stapel_core.django.settings`` while it is being imported."""
    global _imported_by_settings_module

    from stapel_core.settings_loading import loading_layers

    if loading_layers() is not None:
        _imported_by_settings_module = True


@checks.register("stapel_settings")
def check_core_app_installed(app_configs=None, **kwargs):
    """W001 — core's settings are in use and core's app is not installed."""
    from django.apps import apps

    if not _imported_by_settings_module or apps.is_installed(CORE_APP):
        return []
    return [checks.Warning(
        "The settings module uses stapel-core's settings helpers, but the "
        "stapel-core app is not in INSTALLED_APPS: its start-up refusals and "
        "the system checks it registers do not run.",
        hint=f'Add "{CORE_APP_CONFIG}" to INSTALLED_APPS, or build the list '
             "from COMMON_INSTALLED_APPS.",
        id=W001_CORE_APP_MISSING,
    )]


@checks.register("stapel_settings")
def check_settings_module_loaded(app_configs=None, **kwargs):
    """E002 — Django's settings name a module whose import failed."""
    from django.conf import settings

    # SETTINGS_MODULE is None under settings.configure(), and a replacement
    # settings object may name something else there.
    name = os.environ.get("DJANGO_SETTINGS_MODULE")
    if not name or getattr(settings, "SETTINGS_MODULE", None) != name:
        return []
    # A module that raised while it was imported is not in sys.modules; one
    # that finished is.
    if name in sys.modules:
        return []
    try:
        module = import_module(name)
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
    else:
        # Something dropped the module from sys.modules: no finding as long as
        # Django has what the module defines.
        if all(settings.is_overridden(key) for key in vars(module) if key.isupper()):
            return []
        reason = "The import succeeds now, after Django had built its settings."
    return [checks.Error(
        f"The settings module {name} failed to import, and Django is running "
        f"on its default settings. {reason}",
        hint="Fix that error. Also move whatever uses django.conf.settings "
             "during the import (Django REST Framework, for one) out of the "
             "settings module.",
        id=E002_SETTINGS_MODULE_FAILED,
    )]
