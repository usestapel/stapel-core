"""
Common Django settings for Stapel services.

Usage:
    from stapel_core.django.settings import *

This provides all common settings that can be used directly or overridden.
"""
import os
import logging
from pathlib import Path
from typing import List, Optional

from stapel_core.conf import env_bool
from stapel_core.sites import (
    SiteRegistry,
    SitesConfigError,
    load_sites,
    sites_data_from_env,
)

__all__ = [
    # Database
    "get_default_database",
    # Logging
    "LOGGING",
    # Host configuration
    "STAPEL_HOST",
    "STAPEL_SITES",
    # Django core
    "ALLOWED_HOSTS",
    "CSRF_TRUSTED_ORIGINS",
    # Common apps and middleware
    "COMMON_INSTALLED_APPS",
    "COMMON_MIDDLEWARE",
    "get_common_templates",
    "DEFAULT_CACHE",
    # Auth
    "AUTH_USER_MODEL",
    "AUTHENTICATION_BACKENDS",
    "AUTH_PASSWORD_VALIDATORS",
    "SECRET_KEY",
    # Proxy & SSL
    "SECURE_PROXY_SSL_HEADER",
    "STAPEL_TRUST_PROXY_SSL_HEADER",
    # Session & CSRF
    "SESSION_ENGINE",
    "SESSION_CACHE_ALIAS",
    "SESSION_COOKIE_NAME",
    "SESSION_COOKIE_SAMESITE",
    "SESSION_COOKIE_SECURE",
    "CSRF_USE_SESSIONS",
    "CSRF_COOKIE_SECURE",
    "LOGIN_URL",
    "LOGOUT_REDIRECT_URL",
    # REST Framework
    "REST_FRAMEWORK",
    "SPECTACULAR_SETTINGS",
    "STAPEL_PUBLIC_API_SCHEMA",
    # JWT
    "JWT_ACCESS_TOKEN_LIFETIME",
    "JWT_REFRESH_TOKEN_LIFETIME",
    "JWT_COOKIE_NAME",
    "JWT_REFRESH_COOKIE_NAME",
    "JWT_REFRESH_COOKIE_PATH",
    "JWT_COOKIE_DOMAIN",
    "JWT_COOKIE_SECURE",
    "JWT_COOKIE_HTTPONLY",
    "JWT_COOKIE_SAMESITE",
    "JWT_AUTO_REFRESH_ENABLED",
    "JWT_REFRESH_THRESHOLD",
    "JWT_REFRESH_ALLOWED",
    "JWT_ALGORITHM",
    "JWT_SECRET_KEY",
    "JWT_PRIVATE_KEY",
    "JWT_PUBLIC_KEY",
    "JWT_ISSUER",
    "JWT_AUDIENCE",
    # WebSocket
    "STAPEL_WS_ALLOWED_ORIGINS",
    "STAPEL_WS_ALLOW_QUERY_TOKEN",
    "STAPEL_JWT_COOKIE_CSRF",
    "STAPEL_EXPECTED_ACCOUNT_CHECKED",
    # Service API
    "SERVICE_API_KEY",
    "SERVICE_API_KEYS",
    # Kafka
    "KAFKA_BOOTSTRAP_SERVERS",
    "KAFKA_SECURITY_PROTOCOL",
    # CORS
    "CORS_ALLOW_ALL_ORIGINS",
    "CORS_ALLOWED_ORIGINS",
    "CORS_ALLOW_HEADERS",
    # i18n
    "LANGUAGE_CODE",
    "TIME_ZONE",
    "USE_I18N",
    "USE_TZ",
    # Static files
    "COMMON_STATIC_DIR",
    "get_staticfiles_dirs",
    # Sentry
    "setup_sentry",
]

_log_level = os.getenv('LOG_LEVEL', 'INFO')

_TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN', '')
_TELEGRAM_ALERT_CHAT_ID = os.getenv('TELEGRAM_ALERT_CHAT_ID', '')
_TELEGRAM_ALERT_THREAD_ID = os.getenv('TELEGRAM_ALERT_THREAD_ID', '')
_SERVICE_NAME = os.getenv('SERVICE_NAME', '')

_telegram_configured = bool(_TELEGRAM_BOT_TOKEN and _TELEGRAM_ALERT_CHAT_ID)

_handlers = {
    'console': {
        'class': 'logging.StreamHandler',
        'formatter': 'verbose',
    },
}
_root_handlers = ['console']

if _telegram_configured:
    _handlers['telegram'] = {
        'class': 'stapel_core.django.monitoring.telegram.TelegramHandler',
        'level': 'ERROR',
        'service': _SERVICE_NAME,
    }
    _root_handlers.append('telegram')

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '[{asctime}] {levelname} {name}: {message}',
            'style': '{',
        },
    },
    'handlers': _handlers,
    'root': {
        'handlers': _root_handlers,
        'level': _log_level,
    },
    'loggers': {
        'django': {
            'level': 'WARNING',
        },
        'django.request': {
            'level': 'WARNING',
        },
    },
}

# drf-spectacular OpenAPI settings for all services
# Services should extend this with their own TITLE and DESCRIPTION
SPECTACULAR_SETTINGS = {
    'TITLE': 'Stapel API',
    'DESCRIPTION': 'Stapel Platform API',
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,

    # OpenAPI 3.0 security schemes
    'SECURITY': [{'bearerAuth': []}],
    'APPEND_COMPONENTS': {
        'securitySchemes': {
            'bearerAuth': {
                'type': 'http',
                'scheme': 'bearer',
                'bearerFormat': 'JWT',
                'description': 'JWT authorization. Example: "Authorization: Bearer {token}"'
            }
        }
    },

    # Schema generation settings
    'COMPONENT_SPLIT_REQUEST': True,
    'SCHEMA_PATH_PREFIX': r'/api/',

    # Tag extraction from URL path (first segment after /api/)
    # e.g., /api/auth/login/ -> "auth", /api/categories/ -> "categories"
    'PREPROCESSING_HOOKS': ['stapel_core.django.openapi.schemas.preprocess_exclude_schema_endpoints'],
    'POSTPROCESSING_HOOKS': [
        'stapel_core.django.openapi.schemas.postprocess_schema_tags',
        'stapel_core.django.openapi.schemas.postprocess_fix_polymorphic_discriminators',
    ],

    # Swagger UI settings
    'SWAGGER_UI_SETTINGS': {
        'deepLinking': True,
        'persistAuthorization': True,
        'displayOperationId': False,
        'tagsSorter': 'alpha',
        'operationsSorter': 'alpha',
    },

    # Who may read the schema, Swagger UI and ReDoc. This used to be
    # AllowAny, which made the whole API surface anonymous reading: every
    # route, every request/response shape, and — because DEFAULT_SCHEMA_CLASS
    # is PermissionAwareAutoSchema — each endpoint's permission classes, which
    # is a map of where to push. Staff-only by default; a genuinely public API
    # says so with STAPEL_PUBLIC_API_SCHEMA=True.
    'SERVE_PERMISSIONS': (
        ['rest_framework.permissions.AllowAny']
        if env_bool('STAPEL_PUBLIC_API_SCHEMA', False)
        else ['stapel_core.django.openapi.swagger.IsStaffUserForSwagger']
    ),
    # HOW the docs views read the caller. The DRF default (JWT cookie only)
    # answered 401 to an admin who signed in with a Django session, so every
    # session-auth project re-declared this list. Both are read here; the
    # permission above still lets staff in and nobody else. The docs views are
    # GET-only, so session authentication brings no CSRF surface with it.
    'SERVE_AUTHENTICATION': [
        'stapel_core.django.jwt.authentication.JWTCookieAuthentication',
        'rest_framework.authentication.SessionAuthentication',
    ],
}

#: Mirrors the SERVE_PERMISSIONS choice above as a plain flag, so a project (or
#: a test) can read the stance without re-deriving it from a dotted path.
STAPEL_PUBLIC_API_SCHEMA = (
    env_bool('STAPEL_PUBLIC_API_SCHEMA', False)
)

# JWT Configuration for common library - read from environment
JWT_ACCESS_TOKEN_LIFETIME = int(os.getenv('JWT_ACCESS_TOKEN_LIFETIME', '3600'))  # 1 hour default
JWT_REFRESH_TOKEN_LIFETIME = int(os.getenv('JWT_REFRESH_TOKEN_LIFETIME', '604800'))  # 7 days default
JWT_COOKIE_NAME = os.getenv('JWT_COOKIE_NAME', 'stapel_jwt')
JWT_REFRESH_COOKIE_NAME = os.getenv('JWT_REFRESH_COOKIE_NAME', 'stapel_refresh_jwt')
# Path of the refresh cookie. "/" (the default) means the refresh token — the
# days-long credential the whole session hangs on — rides every request the
# browser makes to this origin. Narrow it to the refresh endpoint
# (JWT_REFRESH_COOKIE_PATH=/auth/api/v1/token/refresh/) and the browser sends
# it nowhere else; read stapel_core.django.jwt.utils.jwt_refresh_cookie_path
# first, because narrowing also disables the middleware's proactive refresh on
# other paths and the Channels handshake's cookie refresh.
JWT_REFRESH_COOKIE_PATH = os.getenv('JWT_REFRESH_COOKIE_PATH', '/')
JWT_COOKIE_DOMAIN = os.getenv('JWT_COOKIE_DOMAIN', None)  # None = host-only, set to ".domain.com" for subdomains
# TLS-only by default. This used to default to False, so a deployment that
# never set the variable shipped its session cookie in cleartext on any
# non-HTTPS hop. Local development is not the casualty it looks like: browsers
# treat http://localhost as a trustworthy origin and accept Secure cookies
# there. Set JWT_COOKIE_SECURE=False explicitly for the rare plain-HTTP host.
JWT_COOKIE_SECURE = env_bool('JWT_COOKIE_SECURE', True)
JWT_COOKIE_HTTPONLY = env_bool('JWT_COOKIE_HTTPONLY', True)
JWT_COOKIE_SAMESITE = os.getenv('JWT_COOKIE_SAMESITE', 'Lax')
# WebSocket origin allowlist. A cookie-authenticated handshake is admitted
# only from an origin listed here — a cookie is ambient authority and
# WebSockets are protected by neither the same-origin policy nor CORS, so an
# unguarded socket is cross-site WebSocket hijacking. EMPTY IS NOT A WILDCARD:
# with nothing declared, cookie handshakes are refused (close 4403) and
# `manage.py check` reports stapel_core.jwt.E001. Entries need the port when
# it is not the scheme's default. STAPEL_REALTIME['ALLOWED_ORIGINS'] is read
# as a fallback so a stapel-realtime host declares its origins once.
STAPEL_WS_ALLOWED_ORIGINS = [
    o.strip()
    for o in os.getenv('STAPEL_WS_ALLOWED_ORIGINS', '').split(',')
    if o.strip()
]
# ?token=<jwt> on the WebSocket handshake: a bearer written into a URL, and so
# into nginx's and daphne's access logs. UNSET (the default) is not a value —
# it means "ask the deployment's posture": a service that declares
# STAPEL_POSTURE has the channel off, one that never adopted a posture keeps
# it. Set it to true/false to answer explicitly.
# A blank or unrecognised value keeps the channel off rather than deferring to
# the posture.
STAPEL_WS_ALLOW_QUERY_TOKEN = env_bool(
    'STAPEL_WS_ALLOW_QUERY_TOKEN', None, unanswered=False
)
JWT_AUTO_REFRESH_ENABLED = env_bool('JWT_AUTO_REFRESH_ENABLED', False)
JWT_REFRESH_THRESHOLD = int(os.getenv('JWT_REFRESH_THRESHOLD', '300'))  # 5 minutes default
# Only auth service should be allowed to refresh tokens (set True in auth service settings)
JWT_REFRESH_ALLOWED = env_bool('JWT_REFRESH_ALLOWED', False)
# Make JWTCookieAuthentication refuse a cookie-only mutation that cannot prove
# it is same-origin (X-Requested-With, or an Origin/Referer this deployment
# serves) — the rule CsrfExemptAPIMiddleware describes and can never apply to
# a DRF view, which is csrf_exempt by construction. Off by default: it is a
# change to what every existing client must send. See
# stapel_core.django.jwt.authentication.cookie_csrf_enforced.
STAPEL_JWT_COOKIE_CSRF = env_bool('STAPEL_JWT_COOKIE_CSRF', False)
# A service without JWTAuthMiddleware states here that its authentication
# classes check X-Stapel-Expected-Account; api/version/ then reports
# capabilities.expected_account = true. With the middleware it is true anyway.
STAPEL_EXPECTED_ACCOUNT_CHECKED = env_bool('STAPEL_EXPECTED_ACCOUNT_CHECKED', False)

# CORS Configuration for all services
# For production, set CORS_ALLOWED_ORIGINS environment variable with comma-separated origins
# For local development, set CORS_ALLOW_ALL_ORIGINS=true in .env
CORS_ALLOW_ALL_ORIGINS = env_bool('CORS_ALLOW_ALL_ORIGINS', False)
cors_origins = os.getenv('CORS_ALLOWED_ORIGINS', '')
CORS_ALLOWED_ORIGINS = [origin.strip() for origin in cors_origins.split(',') if origin.strip()]
# Cookies cross-origin, but only where an exact origin was named. This used to
# be an unconditional True, which is the audited CDN-01 defect in Python: with
# CORS_ALLOW_ALL_ORIGINS on, django-cors-headers cannot answer "*" for a
# credentialed request, so it reflects the caller's own Origin — any site the
# user visits could then read this service's authenticated responses. Deriving
# it means the dev toggle can no longer arm that combination by itself, and
# stapel_core.django.cors_checks refuses the pair at boot if a project sets it
# back by hand.
from stapel_core.security.cors import derive_allow_credentials

CORS_ALLOW_CREDENTIALS = derive_allow_credentials(
    CORS_ALLOW_ALL_ORIGINS, CORS_ALLOWED_ORIGINS
)

# Request headers a cross-origin client may send. A project that sets its own
# list keeps X-Stapel-Expected-Account in it: browsers do not send a request
# whose header the preflight answer leaves out.
from corsheaders.defaults import default_headers as _cors_default_headers

from stapel_core.security.cors import STAPEL_REQUEST_HEADERS

CORS_ALLOW_HEADERS = (*_cors_default_headers, *STAPEL_REQUEST_HEADERS)

# Common app lists and middleware scaffolding (services can extend/override)
COMMON_INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "drf_spectacular",
    "stapel_core.django.apps.CommonDjangoConfig",
    "stapel_core.django.users",
    "stapel_core.django.outbox",
    "stapel_core.django.taskstore",
    "stapel_core.django.eventstore",
]

COMMON_MIDDLEWARE = [
    # FIRST, and it removes itself. Django runs no system checks under
    # gunicorn, so this is the only place the E-gates reach a production
    # worker; it refuses the worker in __init__ and then raises
    # MiddlewareNotUsed, costing nothing per request. See stapel_core.django.
    # boot for why AppConfig.ready() is the wrong seam for this.
    "stapel_core.django.boot.BootGateMiddleware",
    # Early so its process_response (Django runs these in reverse MIDDLEWARE
    # order) executes LAST, after every other middleware below has finished
    # shaping the response — it needs to see the true final status/content
    # type, not a partway-built one. See stapel_core.django.api.error_pages.
    "stapel_core.django.api.error_pages.ApiErrorPagesMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "stapel_core.django.jwt.middleware.CsrfExemptAPIMiddleware",  # Must be before CsrfViewMiddleware
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "stapel_core.django.jwt.middleware.JWTAuthMiddleware",
    "stapel_core.django.admin.redirect.AdminLoginRedirectMiddleware",
    # A signed-in non-staff user on an admin path: 403 page with sign-out.
    "stapel_core.django.admin.access.AdminAccessMiddleware",
    "stapel_core.django.jwt.middleware.ServiceAPIKeyMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

def get_common_templates(base_dir: Path) -> List[dict]:
    """Return template config with common dirs and context."""
    return [
        {
            "BACKEND": "django.template.backends.django.DjangoTemplates",
            "DIRS": [base_dir / "templates", _CORE_TEMPLATES_DIR],
            "APP_DIRS": True,
            "OPTIONS": {
                "context_processors": [
                    "django.template.context_processors.request",
                    "django.contrib.auth.context_processors.auth",
                    "django.contrib.messages.context_processors.messages",
                    "stapel_core.django.admin.context.stapel_services",
                ],
            },
        },
    ]


# Resolve shared template/static dirs from the installed package location —
# works identically for vendored checkouts (/app/stapel_core) and
# pip-installed wheels (site-packages/stapel_core).
_CORE_TEMPLATES_DIR = str(Path(__file__).resolve().parent / "templates")

# Path to common static files (for STATICFILES_DIRS)
COMMON_STATIC_DIR = str(Path(__file__).resolve().parent.parent / "static")


def get_staticfiles_dirs(base_dir: Path, *, include_embedded: bool = True) -> List[str]:
    """STATICFILES_DIRS: the service's own, then every embedded library's.

    An EMBEDDED library — one that is imported rather than listed in
    ``INSTALLED_APPS`` — is invisible to ``AppDirectoriesFinder``, so the
    admin assets it ships are never collected and the widgets that mount them
    silently do not appear (see :mod:`stapel_core.staticfiles`). Hosts used to
    close that by naming each library's directory by hand; this discovers
    them, so a library added tomorrow needs no settings edit anywhere.

    Order is the precedence order: the service's own ``static/`` comes first
    and wins any name collision with a library's.

    ``include_embedded=False`` opts a host out of the walk entirely — for a
    deployment that pins ``STATICFILES_DIRS`` itself and wants no surprises.
    """
    dirs: List[str] = []
    # Service-specific static dir, first — the host overrides the fleet.
    service_static = Path(base_dir) / "static"
    if service_static.exists():
        dirs.append(str(service_static))
    # Common static dir (skip when absent, e.g. minimal installs —
    # avoids staticfiles.W004 noise). Discovery finds this too; the dedupe
    # below keeps it listed once.
    if Path(COMMON_STATIC_DIR).exists():
        dirs.append(COMMON_STATIC_DIR)
    if include_embedded:
        from stapel_core.staticfiles import embedded_static_dirs

        dirs.extend(embedded_static_dirs())
    deduped: List[str] = []
    seen = set()
    for entry in dirs:
        key = os.path.realpath(entry)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(entry)
    return deduped

def get_default_cache(redis_url: Optional[str] = None) -> dict:
    """Shared redis cache config."""
    redis_url = redis_url or os.getenv("REDIS_URL", "redis://redis:6379/0")
    return {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": redis_url,
        "OPTIONS": {"CLIENT_CLASS": "django_redis.client.DefaultClient"},
    }

DEFAULT_CACHE = get_default_cache()


def get_default_database(
    db_name: str,
    engine: str = 'django.db.backends.postgresql',
) -> dict:
    """Shared database config for use with pgbouncer (transaction mode).

    CONN_MAX_AGE=0: Django opens/closes per request (cheap via pgbouncer).
    DISABLE_SERVER_SIDE_CURSORS: required for pgbouncer transaction mode.
    CONN_HEALTH_CHECK: validates connection before reuse.

    Args:
        db_name: Default database name (overridden by POSTGRES_DB env var).
        engine: Database engine (use 'django.contrib.gis.db.backends.postgis' for geo).
    """
    return {
        'ENGINE': engine,
        'NAME': os.getenv('POSTGRES_DB', db_name),
        'USER': os.getenv('POSTGRES_USER', 'stapel'),
        'PASSWORD': os.getenv('POSTGRES_PASSWORD', 'stapel'),
        'HOST': os.getenv('POSTGRES_HOST', 'db'),
        'PORT': os.getenv('POSTGRES_PORT', '5432'),
        'CONN_MAX_AGE': int(os.getenv('CONN_MAX_AGE', '0')),
        'CONN_HEALTH_CHECK': True,
        'DISABLE_SERVER_SIDE_CURSORS': True,
    }

# X-Forwarded-Proto is a request header: any client can send it. It is
# trustworthy only where a reverse proxy strips the incoming value and writes
# its own, and only the deployment knows whether that is true. This used to be
# set unconditionally, so a service exposed directly — a debug port, a
# misrouted ingress, a pod reachable inside the cluster — let a caller claim
# HTTPS and turn every is_secure() check into a lie. Trust is now a statement
# the deployment makes: STAPEL_TRUST_PROXY_SSL_HEADER=True.
STAPEL_TRUST_PROXY_SSL_HEADER = (
    env_bool('STAPEL_TRUST_PROXY_SSL_HEADER', False)
)
SECURE_PROXY_SSL_HEADER = (
    ("HTTP_X_FORWARDED_PROTO", "https") if STAPEL_TRUST_PROXY_SSL_HEADER else None
)

# Session defaults (services can override domain in prod)
SESSION_ENGINE = "django.contrib.sessions.backends.cache"
SESSION_CACHE_ALIAS = "default"
SESSION_COOKIE_NAME = "stapel_sessionid"
SESSION_COOKIE_SAMESITE = "Lax"
# TLS-only by default, same reasoning as JWT_COOKIE_SECURE above: a session id
# is a bearer credential, and "set True in prod" is a comment, not a mechanism.
SESSION_COOKIE_SECURE = env_bool('SESSION_COOKIE_SECURE', True)

# CSRF cookie-based (default) - works better with microservices
# JS must call syncCsrfToken() after AJAX requests to update form tokens
CSRF_USE_SESSIONS = False
# Django's own default is False. A CSRF token readable on a cleartext hop is
# a CSRF token an on-path attacker can reuse.
CSRF_COOKIE_SECURE = env_bool('CSRF_COOKIE_SECURE', True)
# Note: Each service should override CSRF_COOKIE_NAME in their base.py settings

# Default login URLs (can override per service) — derived lazily from the
# mount registry (stapel_core.django.mounts) instead of a hardcoded
# root-relative path. With default settings (STAPEL_AUTH_SERVICE_PREFIX =
# "auth") this evaluates to the historical "/auth/admin/login/"; a monolith
# with STAPEL_AUTH_SERVICE_PREFIX = "" gets reverse("admin:login"); both
# follow any mount/script prefix the deployment adds.
from stapel_core.django.mounts import lazy_admin_login_url  # noqa: E402
LOGIN_URL = lazy_admin_login_url()
LOGOUT_REDIRECT_URL = lazy_admin_login_url()

# REST Framework sensible defaults (can be overridden)

# REST Framework configuration for all services
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'stapel_core.django.jwt.authentication.JWTCookieAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'stapel_core.django.api.permissions.IsServiceRequest',
        'stapel_core.django.api.permissions.IsSuperUser',
    ],
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
        'rest_framework.renderers.BrowsableAPIRenderer',
    ],
    # Custom AutoSchema that displays permission classes in Swagger
    'DEFAULT_SCHEMA_CLASS': 'stapel_core.django.openapi.schemas.PermissionAwareAutoSchema',
    'EXCEPTION_HANDLER': 'stapel_core.django.api.errors.stapel_exception_handler',
}

# Password validation
# https://docs.djangoproject.com/en/5.2/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# Internationalization
# https://docs.djangoproject.com/en/5.2/topics/i18n/

LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'UTC'

USE_I18N = True

USE_TZ = True

# Custom User Model
AUTH_USER_MODEL = 'users.User'

# SECURITY WARNING: keep the secret key used in production secret!
# Resolved through the secret-provider seam (stapel_core.secrets). With the
# default env provider this is identical to os.getenv('SECRET_KEY', default) —
# local dev and the minimal preset are unchanged. In production, setting
# STAPEL_SECRETS_PROVIDER=stapel_vault.VaultSecretProvider (plus the vault's
# own VAULT_* env) moves this read into Vault with no change here. The provider
# is selected from the bootstrap env var because this line runs before
# django.setup() (see stapel_core.secrets).
# The literal below is for development: it stands in only for the environment
# provider; any other provider must have the key.
from stapel_core.secrets import SecretUnavailable, get_signing_secret  # noqa: E402
SECRET_KEY = get_signing_secret('SECRET_KEY', 'django-insecure-auth-service-change-this-in-production')

# =============================================================================
# HOST CONFIGURATION
# =============================================================================
# STAPEL_HOST is the primary host variable (e.g., "stg.example.com").
STAPEL_HOST = os.getenv('STAPEL_HOST', 'localhost')

# Prefix of the service that owns login/admin-login (AdminLoginRedirect
# middleware, JWKS discovery). Empty = no dedicated auth service.
STAPEL_AUTH_SERVICE_PREFIX = os.getenv('STAPEL_AUTH_SERVICE_PREFIX', 'auth')

# Allowed hosts - can be overridden via ALLOWED_HOSTS env, otherwise derived from STAPEL_HOST
_allowed_hosts = os.getenv('ALLOWED_HOSTS', '')
if _allowed_hosts:
    ALLOWED_HOSTS = [h.strip() for h in _allowed_hosts.split(',') if h.strip()]
else:
    # Auto-generate from STAPEL_HOST
    ALLOWED_HOSTS = [STAPEL_HOST, 'localhost', '127.0.0.1']

# CSRF trusted origins - required for Django 4+ with HTTPS
# Can be set via CSRF_TRUSTED_ORIGINS env var (comma-separated)
# Or auto-generated from STAPEL_HOST
_csrf_origins = os.getenv('CSRF_TRUSTED_ORIGINS', '')
if _csrf_origins:
    CSRF_TRUSTED_ORIGINS = [o.strip() for o in _csrf_origins.split(',') if o.strip()]
else:
    CSRF_TRUSTED_ORIGINS = [f'https://{STAPEL_HOST}'] if STAPEL_HOST != 'localhost' else []

# -----------------------------------------------------------------------------
# SITE REGISTRY — one build, N hosts (stapel_core.sites)
# -----------------------------------------------------------------------------
# A deployment that serves two brands from one image declares its hosts ONCE,
# here, and everything host-shaped derives from that declaration instead of
# from its own environment variable: ALLOWED_HOSTS, CSRF_TRUSTED_ORIGINS, the
# WebSocket origin allowlist (django/jwt/ws_origin.py), the return_to allowlist
# in stapel-auth, and the storefront's runtime brand bootstrap
# (GET /<auth>/api/v1/site/). Lists that can disagree are how one host silently
# stops being able to log in.
#
# Read from STAPEL_SITES_FILE (a path — the fleet ships /etc/stapel/sites.json,
# which nginx and certbot read too) or inline STAPEL_SITES_JSON. A project may
# also assign STAPEL_SITES directly after the star-import. Empty is the normal
# single-host case: nothing below changes, STAPEL_HOST keeps deciding.
#
# A broken registry never crashes the import. A settings module that raises
# takes `manage.py check` down with it, and a traceback from inside a settings
# module is the one place a check cannot speak — so the failure is carried to
# stapel_core.sites.E001/E002 (django/sites/checks.py), which name the file and
# the rule. The deployment boots single-host, which is the honest degradation.
try:
    STAPEL_SITES = sites_data_from_env()
except SitesConfigError:
    STAPEL_SITES = {}  # the env still names the broken source; E001 re-reads it
try:
    _site_registry = load_sites(STAPEL_SITES)
except SitesConfigError:
    _site_registry = SiteRegistry()

if _site_registry:
    # Extend, never replace: whatever the operator already listed stays (the
    # health-check hostname, the container name, an internal alias), and the
    # registry adds the names it knows. Order-preserving dedup so the resulting
    # settings read as a list a human wrote.
    ALLOWED_HOSTS = list(dict.fromkeys([*ALLOWED_HOSTS, *_site_registry.hosts()]))
    CSRF_TRUSTED_ORIGINS = list(
        dict.fromkeys([*CSRF_TRUSTED_ORIGINS, *_site_registry.origins()])
    )

# JWT Configuration
# Supports both symmetric (HS256) and asymmetric (RS256) algorithms
# For RS256, set JWT_PRIVATE_KEY and/or JWT_PUBLIC_KEY (base64 encoded PEM)
# Auth service needs private key for signing; other services only need public key for verification
import base64
_jwt_private_key_b64 = os.getenv('JWT_PRIVATE_KEY', '')
_jwt_public_key_b64 = os.getenv('JWT_PUBLIC_KEY', '')

# Auto-detect algorithm: RS256 if any RSA key is present, otherwise HS256
_has_rsa_keys = bool(_jwt_private_key_b64 or _jwt_public_key_b64)
JWT_ALGORITHM = os.getenv('JWT_ALGORITHM', 'RS256' if _has_rsa_keys else 'HS256')
# Same secret-provider seam as SECRET_KEY (default env provider = os.getenv);
# defaults to SECRET_KEY when the environment supplies none. Another provider
# must have it, unless JWTs are signed with RSA keys: only the final
# JWT_ALGORITHM tells, so the core app refuses an empty key at startup
# (prodguard.verify_signing_keys).
try:
    JWT_SECRET_KEY = get_signing_secret('JWT_SECRET_KEY', SECRET_KEY)
except SecretUnavailable:
    JWT_SECRET_KEY = ''

# RSA keys for RS256 (base64 encoded PEM format)
JWT_PRIVATE_KEY = base64.b64decode(_jwt_private_key_b64).decode('utf-8') if _jwt_private_key_b64 else ''
JWT_PUBLIC_KEY = base64.b64decode(_jwt_public_key_b64).decode('utf-8') if _jwt_public_key_b64 else ''

# JWT issuer and audience - derived from STAPEL_HOST if not explicitly set
JWT_ISSUER = os.getenv('JWT_ISSUER', f'https://{STAPEL_HOST}')
JWT_AUDIENCE = os.getenv('JWT_AUDIENCE', 'stapel')

# Message bus backend
# Options:
#   stapel_core.bus.backends.memory.MemoryBus — default: synchronous
#                                                in-process delivery, correct
#                                                for a dev box or a monolith
#                                                with no broker
#   stapel_core.bus.backends.kafka.KafkaBus   — cross-process, explicit opt-in
#   stapel_core.bus.backends.nats.NatsJetStreamBus — cross-process, explicit opt-in
#
# Before 0.11.0 this defaulted to Kafka: a deployment that never set this env
# var and never installed confluent-kafka got a ModuleNotFoundError on every
# publish() — silently swallowed by fail-soft callers (see
# notifications.request_notification). A deployment that needs Kafka/NATS
# must now set STAPEL_BUS_BACKEND explicitly (unaffected if it already does).
STAPEL_BUS_BACKEND = os.getenv(
    'STAPEL_BUS_BACKEND',
    'stapel_core.bus.backends.memory.MemoryBus',
)

# Kafka Configuration (used when STAPEL_BUS_BACKEND = KafkaBus)
KAFKA_BOOTSTRAP_SERVERS = os.getenv('KAFKA_BOOTSTRAP_SERVERS', 'kafka:9092')
KAFKA_SECURITY_PROTOCOL = os.getenv('KAFKA_SECURITY_PROTOCOL', 'PLAINTEXT')
KAFKA_SASL_MECHANISM = os.getenv('KAFKA_SASL_MECHANISM', '')
KAFKA_SASL_USERNAME = os.getenv('KAFKA_CLIENT_USER', '')
KAFKA_SASL_PASSWORD = os.getenv('KAFKA_CLIENT_PASSWORD', '')

# Shared service-to-service API key (preferred)
SERVICE_API_KEY = os.getenv('SERVICE_API_KEY')
# Optional per-service map (backward compatible)
SERVICE_API_KEYS = {
}

# Authentication backends
# Note: JWTAuthBackend is not needed because JWTAuthMiddleware handles
# user creation automatically. We only need the default ModelBackend.
AUTHENTICATION_BACKENDS = [
    'django.contrib.auth.backends.ModelBackend',  # Default Django auth
]


# =============================================================================
# SENTRY
# =============================================================================

def setup_sentry(service_name: str) -> None:
    """
    Initialize Sentry SDK for a Django service.

    Call from the service's base settings after importing common settings:
        setup_sentry("catalog")

    Required env vars:
        SENTRY_DSN - DSN from Sentry project settings (skip init if empty)
    Optional env vars:
        SENTRY_ENVIRONMENT          - dev / stg / prod (default: "dev")
        SENTRY_TRACES_SAMPLE_RATE   - 0.0-1.0 (default: 1.0 for dev, 0.1 for others)
        SENTRY_PROFILES_SAMPLE_RATE - 0.0-1.0 (default: 1.0 for dev, 0.1 for others)
        SENTRY_SEND_DEFAULT_PII     - true/false (default: false)
    """
    dsn = os.getenv("SENTRY_DSN", "")
    if not dsn:
        return

    try:
        import sentry_sdk
    except ImportError:
        logging.getLogger(__name__).warning("SENTRY_DSN is set but sentry-sdk is not installed")
        return

    environment = os.getenv("SENTRY_ENVIRONMENT", "dev")
    default_sample_rate = "1.0" if environment == "dev" else "0.1"

    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        traces_sample_rate=float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", default_sample_rate)),
        profiles_sample_rate=float(os.getenv("SENTRY_PROFILES_SAMPLE_RATE", default_sample_rate)),
        send_default_pii=env_bool("SENTRY_SEND_DEFAULT_PII", False),
        server_name=service_name,
    )


# stapel_core.settings.W001 needs to know that a settings module imported this.
from stapel_core.django.settings_checks import note_settings_import  # noqa: E402

note_settings_import()
