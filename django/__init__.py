"""
Django-specific wrappers for JWT authentication.

This module provides Django middleware, authentication backends, and views
that use the framework-agnostic core logic.

NOTE: To avoid circular imports, import views and auth_views directly:
    from stapel_core.django.jwt.login_views import JWTCookieLoginView
    from stapel_core.django.jwt.views import JWTLogoutView, JWTRefreshView, JWTStatusView

For OpenAPI/Swagger utilities:
    from stapel_core.django.openapi.schemas import (
        extend_schema, get_error_responses, StapelErrorSerializer, ...
    )

The names below are exported lazily (PEP 562): importing this package, or a
submodule a settings module needs (``settings``, ``presets``, ``prodguard``,
``openapi.swagger``), imports neither Django REST Framework nor reads
``django.conf.settings``, which cannot be built while the settings module is
still executing. A submodule is loaded by importing it, not by importing this
package.
"""

from importlib import import_module

# These register system checks for every process that uses any part of this
# package, with or without the core app. They need no settings and no DRF.
from .contract_checks import check_api_routes_are_drf_views as _  # noqa: F401
from .settings_checks import check_core_app_installed as _  # noqa: F401,F811

# Exported name -> the submodule that defines it.
_LAZY_EXPORTS = {
    "JWTAuthMiddleware": ".jwt.middleware",
    "load_user_by_uid": ".jwt.utils",
    "setup_centralized_admin_login": ".jwt.utils",
    "get_admin_logout_urlpattern": ".jwt.utils",
    "build_mcp_schema_view": ".openapi.mcp",
    "convert_openapi_to_openrpc": ".openapi.mcp",
    "convert_openapi_to_tools_schema": ".openapi.mcp",
    "get_health_urls": ".monitoring.health",
    "register_metrics_exporter": ".monitoring.health",
    # "which build is this?" — monitoring/version.py
    "get_version_urls": ".monitoring.version",
    "installed_libraries": ".monitoring.version",
    "build_info": ".monitoring.version",
    "CdnImageField": ".cdn.fields",
    "CdnImageListField": ".cdn.fields",
    "CdnRefField": ".cdn.fields",
    "CdnRefListField": ".cdn.fields",
    "CdnClaim": ".cdn.claims",
    "UntrackedCdnRefWrite": ".cdn.claims",
    # Copy-seam field partition
    "FieldSpec": ".fieldspec",
    "FieldSpecError": ".fieldspec",
    # Pagination
    "AnchorPagination": ".api.pagination",
    "AnchorPaginationSerializer": ".api.pagination",
    "CreatedAtAnchorPagination": ".api.pagination",
    "UpdatedAtAnchorPagination": ".api.pagination",
    "IDAnchorPagination": ".api.pagination",
}

__all__ = list(_LAZY_EXPORTS)


def __getattr__(name):
    try:
        module_path = _LAZY_EXPORTS[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    value = getattr(import_module(module_path, __name__), name)
    globals()[name] = value  # cache so __getattr__ runs once per name
    return value


def __dir__():
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
