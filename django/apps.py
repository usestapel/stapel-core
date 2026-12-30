"""
Django app configuration for common.django.

This app provides:
- Management commands for Staff group management
- Common utilities for JWT authentication
"""

from django.apps import AppConfig


class CommonDjangoConfig(AppConfig):
    """App config for common.django utilities."""

    name = 'stapel_core.django'
    label = 'common_django'
    verbose_name = 'Common Django Utilities'

    def ready(self):
        """
        Called when the app is ready.

        - Ensures DRF uses correct DEFAULT_SCHEMA_CLASS from settings
        - Can auto-load Staff group fixtures at startup
        """
        from django.conf import settings

        # Refuse to start when library settings were read, and acted on, before
        # the host settings had their final values. Raised here and not as a
        # system check: gunicorn and other WSGI/ASGI servers never run checks.
        from stapel_core.conf import registered_settings
        from stapel_core.settings_loading import verify_early_reads

        verify_early_reads()
        for app_settings in registered_settings():
            app_settings.reload()
        from stapel_core import secrets as _secrets

        _secrets._reset_state()
        from stapel_core.django.prodguard import verify_signing_keys

        verify_signing_keys()

        # System checks (registered on import; W-level, never block deploys).
        from stapel_core.netintel import checks as _netintel_checks  # noqa: F401
        # Security-namespace checks (stapel_core.security.checks): W-level
        # when the trusted client-IP header is still configured under its
        # legacy STAPEL_NETINTEL key, or when both keys disagree.
        from stapel_core.security import checks as _security_checks  # noqa: F401
        # Ignored-env-var check (stapel_core.conf_checks): W-level when an env
        # var is set whose name an AppSettings namespace lists in
        # import_strings without env_overridable. Such a var is silently not
        # read since the implicit-no_env rule, so the operator believes one
        # implementation is loaded while another runs; this says so at
        # `manage.py check` time instead of leaving it to a manifest grep.
        from stapel_core import conf_checks as _conf_checks  # noqa: F401
        # Staff-mandate checks (stapel_core.access): E-level for malformed
        # ROLES/MODELS/STEP_UP policy and an unenforceable STRICT mode,
        # W-level hints (incl. step-up degradation).
        from stapel_core.access import checks as _access_checks  # noqa: F401
        # Access audit forwarding (AS-6): subscribe dac_escalation /
        # step_up_denied → eventstore audit stream (+ optional NOTIFY shim).
        # Idempotent (dispatch_uid), best-effort (never breaks has_perm).
        from stapel_core.access.audit import connect_access_audit
        connect_access_audit()
        # The identity MIRROR (stapel_core.gdpr.identity). A service that
        # consumes an external identity keeps a local users.User row per
        # person it has seen — email, username — created by this very
        # library. No module claimed it, so an account erasure collected a
        # complete receipt set while the address survived in every mirror
        # (measured on a live fleet 2026-09-16: nine owners done, a live
        # email in the store). Registration is keyed to the setting that
        # CREATES the rows, so a service inherits the obligation by mirroring
        # users rather than by remembering to declare an owner. A no-op where
        # JWT_CREATE_USERS_FROM_TOKEN is off — i.e. in the identity owner,
        # where stapel-gdpr already erases the primary row.
        from stapel_core.gdpr.identity import register_identity_mirror_owner
        register_identity_mirror_owner()
        # Share-link tokens in request paths and referers: the access log and
        # Django's "Not Found" warning are written by this process, so the
        # redaction an edge proxy does never reaches them.
        from stapel_core.observability import url_secrets
        url_secrets.install()
        # A library that registers a GDPRProvider has already said what it
        # owns. gdpr_registry is the MONOLITH path — the orchestrator walks it
        # in its own process — so in a split fleet a provider in a peer is
        # reachable only over gdpr.erasure.requested, which used to need a
        # second, separate registration each library had to remember. Three
        # did not, and on a live fleet four declared owners had never been able
        # to receipt. Core answers for them now; a library that wires itself
        # explicitly still wins. Subscribed here, resolved at dispatch — see
        # provider_bridge for why the order of ready() cannot be relied on.
        from stapel_core.gdpr.provider_bridge import (
            check_bridge_yields_to_hand_handlers,
            check_owners_are_answerable,
            register_provider_bridge,
        )
        register_provider_bridge()
        # E010: a package may not ship an emits schema for a fact another
        # package emits. Whichever copy a service loads becomes that service's
        # contract, so a stale one refuses the owner's payload — and a refusal
        # inside an erasure's own transaction rolls the erasure back while
        # every receipt still reports success. Registered here so it runs at
        # `manage.py check` in every service.
        from django.core.checks import register as _register_check

        # Core owns the facts it emits (gdpr.section.erased, gdpr.owner.alive,
        # notification.requested): declared here so emit() validates them in
        # every process, not only where a consumer happened to ship a copy.
        from stapel_core.comm.schemas import register_core_emit_schemas
        register_core_emit_schemas()

        from stapel_core.comm.schema_ownership import (
            check_emit_schema_conflicts,
            check_schema_ownership,
        )
        _register_check(check_schema_ownership)
        # stapel_core.comm.E011: two packages declare one fact's emit schema.
        _register_check(check_emit_schema_conflicts)
        # E011: a section this process owns must be reachable over comm. The
        # gap it closes was found by running an erasure — the worst way to
        # find it, since the first person to learn would otherwise be a
        # subject exercising their right to erasure.
        _register_check(check_owners_are_answerable)
        # W012: a library that registers a provider AND hand-writes the
        # protocol. The bridge yields to it, so the receipts stay one per
        # part; the warning names the copy to delete. W-level — nothing
        # refuses to boot over a duplicated wiring that behaves correctly.
        _register_check(check_bridge_yields_to_hand_handlers)
        # The admin's cross-service picker, installed rather than configured.
        # It renders from admin/base_site.html, which django.contrib.admin
        # also ships and — being listed earlier in INSTALLED_APPS — always
        # wins under APP_DIRS. So the picker only ever appeared because some
        # service's TEMPLATES["DIRS"] happened to name core's template
        # directory, and it vanished silently every time that hand-written
        # line rotted (a client fleet's auth service froze the bind-mount path
        # /app/stapel_core/django/templates and lost the picker the day the
        # library became a wheel). This appends core's directory and the nav
        # context processor to every Django engine at boot, so a service gets
        # the picker by installing stapel-core and nothing else. See
        # stapel_core.django.admin.install for the full history.
        from stapel_core.django.admin.install import connect_admin_nav_installer
        connect_admin_nav_installer()
        # Secret-provider seam checks (stapel_core.secrets): W-level — the env
        # default always works; a broken custom provider surfaces here.
        from stapel_core.secrets import checks as _secrets_checks  # noqa: F401
        # URL-mounting checks (stapel_core.django.checks): E-level for
        # LOGIN_URL/redirect settings pointing at an unresolvable path —
        # otherwise every login_required ends in a user-facing 404.
        from stapel_core.django import checks as _mounts_checks  # noqa: F401
        # AUTHENTICATION_BACKENDS checks (auth_backend_checks): E-level when
        # a backend overrides authenticate() without declaring that it
        # verifies a credential — the shape that turned a whole product's
        # password login into "any nonempty string" (audit AUTH-01).
        from stapel_core.django import (  # noqa: F401
            auth_backend_checks as _auth_backend_checks,
        )
        # CORS pair checks (stapel_core.django.cors_checks): E-level when
        # allow-all is combined with credentials — django-cors-headers then
        # reflects the caller's Origin, which is audit CDN-01 reproduced in
        # Python for every service, with no nginx involved.
        from stapel_core.django import cors_checks as _cors_checks  # noqa: F401
        # WebSocket origin-allowlist checks (django.jwt.ws_origin): E-level
        # when this deployment serves sockets and authenticates browsers by
        # cookie while declaring no allowlist. A cookie is ambient authority
        # and WebSockets are protected by neither the same-origin policy nor
        # CORS, so the socket middleware refuses those handshakes (fails
        # closed) — which means the deployment's browser sockets do not work
        # and nothing but this check says why. Imports no `channels`.
        from stapel_core.django.jwt import ws_origin as _ws_origin_checks  # noqa: F401
        # Cookie-carried JWT sessions with STAPEL_JWT_COOKIE_CSRF off: W-level.
        from stapel_core.django.jwt import cookie_checks as _cookie_checks  # noqa: F401
        # X-Stapel-Expected-Account not checked by every authentication class: I-level.
        from stapel_core.django.jwt import (  # noqa: F401
            expected_account_checks as _expected_account_checks,
        )
        # Revocation escape-hatch check (stapel_core.django.blacklist_checks):
        # W-level when STAPEL_BLACKLIST_FAIL_OPEN is on — both blacklists fail
        # closed by default, and the one setting that reopens them is
        # otherwise invisible in a running system.
        from stapel_core.django import (  # noqa: F401
            blacklist_checks as _blacklist_checks,
        )
        # Verification-grant namespace checks (stapel_core.verification.checks):
        # the same finding as the revocation namespace, one layer up. Grants
        # are fleet-shared state (0.45.0); a per-service GRANT_NAMESPACE means
        # a step-up completed in the auth service is invisible to the peer
        # whose admin gate demands it — E-level when the named alias does not
        # exist (grants written nowhere = step-up permanently refused).
        from stapel_core.verification import checks as _verification_checks  # noqa: F401
        # Admin-visibility checks (stapel_core.django.admin.checks): E-level
        # for a malformed STAPEL_ADMIN["MODELS"] registry, W-level for
        # cross-service labels and secret-category downgrades.
        from stapel_core.django.admin import checks as _admin_checks  # noqa: F401
        # Navigation-registry checks (stapel_core.django.nav_checks): E-level
        # for a malformed STAPEL_SERVICES env-JSON or STAPEL_ADMIN["NAV_LINKS"]
        # overlay — otherwise the nav block silently renders empty.
        from stapel_core.django import nav_checks as _nav_checks  # noqa: F401
        # Site-registry checks (stapel_core.django.sites.checks): E-level for a
        # malformed STAPEL_SITES (E001) or a registry with no single primary
        # (E002) — both degrade silently to "single host", i.e. the second
        # brand is down and nothing says so — and E003 (security-critical) for
        # a JWT_COOKIE_DOMAIN spanning two registrable domains, which is
        # cookie-tossing. W001 when FRONTEND_URL names an unregistered host.
        from stapel_core.django.sites import checks as _sites_checks  # noqa: F401
        # Captcha checks (stapel_core.django.captcha_checks): E-level when a
        # backend is named but cannot be built (no secret, bad dotted path) —
        # the shape that used to silently degrade to "pass every token" and
        # take the brute-force floor under OTP/reset/magic-link with it.
        from stapel_core.django import (  # noqa: F401
            captcha_checks as _captcha_checks,
        )
        # Contract checks (stapel_core.django.contract_checks): W-level when a
        # route under the API prefix is not a DRF view and does not say it is
        # a plain one on purpose. drf-spectacular emits nothing for such a
        # route, so the service serves it while its docs/schema.json — and
        # every client generated from that document — has never heard of it,
        # and the contract gate passes over a surface it cannot see.
        from stapel_core.django import contract_checks as _contract_checks  # noqa: F401
        # Adoption checks (stapel_core.django.adoption_checks): E-level when
        # the AUTH_ANONYMOUS axis is on and a view gates on a bare
        # IsAuthenticated without saying whether guests are meant to pass —
        # the finding is "declare a stance", never "close the view".
        from stapel_core.django import adoption_checks as _adoption_checks  # noqa: F401
        # Template-strictness check (stapel_core.templates):
        # W-level under DEBUG when an engine renders a missing variable as the
        # empty string — the default that turns a renamed context variable
        # into an email with a hole in it instead of an error.
        from stapel_core import templates as _template_strictness  # noqa: F401
        # Bus-backend checks (stapel_core.bus.checks): E-level when the
        # configured STAPEL_BUS_BACKEND names a transport (kafka/nats) whose
        # client library is not installed — catches the "publish() raises
        # ModuleNotFoundError forever" misconfiguration at boot-smoke time
        # instead of the first (silently swallowed) publish in production.
        from stapel_core.bus import checks as _bus_checks  # noqa: F401
        # Comm payload-validation checks (stapel_core.comm.checks): E-level
        # when schema validation is on (the default) but jsonschema cannot be
        # imported — otherwise every cross-service Function call carrying a
        # schema fails at request time; W-level when validation is off, so an
        # opt-out stays a stated choice.
        from stapel_core.comm import checks as _comm_checks  # noqa: F401
        # Lifecycle-pair checks (stapel_core.comm.lifecycle_checks): E-level
        # when an app subscribes to one half of an account life cycle and not
        # the other — user.deleted without user.merged strands the merged
        # user's rows silently. An explicit no-op handler is a green answer.
        from stapel_core.comm import (  # noqa: F401
            lifecycle_checks as _lifecycle_checks,
        )
        # Config-manifest checks (stapel_core.config.checks): E-level when a
        # CONFIG.MD-declared (or call-site-declared) required key has no
        # value and no default — "required" was previously only enforced the
        # first time some code path called get_config(key); this is the
        # boot-smoke gate instead.
        from stapel_core.config import checks as _config_checks  # noqa: F401
        # CDN-field checks (stapel_core.django.cdn.checks): E-level when a
        # declared CdnImageField/CdnImageListField's image_type is missing
        # from STAPEL_CDN["ASSET_TYPES"], or when any such field exists but
        # no cdn.* comm route is wired at all — the "half the stack is
        # modular, half isn't" design gap (cdn-modularity.md §0.1/§0.5).
        from stapel_core.django.cdn import checks as _cdn_checks  # noqa: F401
        # Celery queue-ownership check (stapel_core.django.celery_checks):
        # E-level when this service's default queue names a different app than
        # its Celery app does. Fleets share one broker and isolate work by
        # queue; a copied settings file breaks that silently — the neighbour's
        # worker refuses tasks it has no code for, and runs the ones it DOES
        # share against its own database.
        from stapel_core.django import celery_checks as _celery_checks  # noqa: F401
        # Check-silencing guard (stapel_core.django.check_guard): E-level when
        # a blanket SILENCED_SYSTEM_CHECKS line mutes a check a library
        # declares security-critical, W-level listing everything else it
        # mutes. Nothing in the fleet read that setting before this.
        from stapel_core.django import check_guard as _check_guard  # noqa: F401
        # Deployment-posture coherence (stapel_core.django.presets): E-level
        # when a security-relevant value of the declared preset is not what
        # this deployment runs. The preset is the convenience; this check is
        # the contract — a posture nobody re-derives goes stale the first time
        # a settings module overrides one line.
        from stapel_core.django import presets as _presets  # noqa: F401
        # Config-gated URL surface (stapel_core.django.surface): a block is
        # mounted while the configuration that owns it says it is off.
        from stapel_core.django import surface as _surface  # noqa: F401
        # Production secret guards as checks (stapel_core.django.prodguard):
        # E-level for a placeholder/short SECRET_KEY or the shipped database
        # password. The guards existed for years as functions a settings
        # module had to call; registering them here is what makes adoption
        # stop being something each product must remember.
        from stapel_core.django.prodguard import (
            register_checks as _register_prodguard_checks,
        )
        _register_prodguard_checks()
        # Storage-root writability (stapel_core.django.storage_checks):
        # E-level when MEDIA_ROOT / STATIC_ROOT / a file log handler's
        # directory cannot be written by the uid this process runs as. A
        # shared docker volume keeps the ownership of whoever created it, so
        # a service that moved onto the unprivileged base images inherits a
        # tree it can only read — every upload fails at runtime, the API
        # still answers 2xx, and the only trace is a DEGRADED line in a boot
        # summary. That ran for weeks in a client fleet before anyone looked.
        from stapel_core.django import storage_checks as _storage_checks  # noqa: F401
        # Mandate seam (stapel_core.django.mandate): E-level when a view gates
        # on HasWorkspaceMandate and this deployment can ask nobody whether a
        # user holds one — such a view answers 503 for every request, and the
        # deploy gate is a better place to find that out than production.
        from stapel_core.django.mandate import (
            register_checks as _register_mandate_checks,
            subscribe_mandate_invalidation,
        )
        _register_mandate_checks()
        # Revocation must reach the mandate cache: the workspaces Actions that
        # take a mandate away drop the cached answer as they arrive, so the
        # TTL bounds a bus failure rather than the normal path.
        subscribe_mandate_invalidation()
        # Boot-gate checks (stapel_core.django.boot): W-level when the gate is
        # not enforcing, and W-level when a hand-rolled MIDDLEWARE never
        # picked up BootGateMiddleware — the second one is the only way a
        # non-conforming project learns its E-gates never run under gunicorn.
        from stapel_core.django import boot as _boot_checks  # noqa: F401
        # Schema-drift probe on /api/health/ + /api/metrics/
        # (stapel_core.django.monitoring.schema_health). A stand ran twelve
        # hours on an unmigrated schema while reporting healthy because
        # nothing in the process ever asked. Registering here is what makes
        # the answer exist without every product remembering to wire it;
        # nothing queries the database until the first scrape.
        from stapel_core.django.monitoring.schema_health import register_schema_check

        register_schema_check()

        # Observability seams (stapel_core.observability.checks): W-level,
        # and gated on evidence that this deployment adopted the facade — a
        # metrics backend that silently discards every measurement looks
        # exactly like one that works, from inside the process.
        from stapel_core.observability import checks as _obs_checks  # noqa: F401
        # Embedded-library static checks (stapel_core.django.static_checks):
        # W-level when a stapel_* library that is NOT an installed app ships
        # static files the finders cannot reach. That library's admin widgets
        # then render, save and publish with the widget silently missing —
        # nothing raises, nothing logs, and the page looks complete.
        from stapel_core.django import static_checks as _static_checks  # noqa: F401
        # API error-page check (stapel_core.django.error_pages_checks):
        # W-level when a project mounts API urls but never installed
        # ApiErrorPagesMiddleware — the shape that leaves an unknown API path
        # or wrong verb answering Django's HTML error page instead of the
        # fleet's JSON envelope.
        from stapel_core.django import (  # noqa: F401
            error_pages_checks as _error_pages_checks,
        )
        # Error-envelope check (stapel_core.django.exception_handler_checks):
        # the other half of the same symptom — W-level when the deployment's
        # EFFECTIVE REST_FRAMEWORK['EXCEPTION_HANDLER'] is not core's and does
        # not reach it, so every refusal no view code raises (401/403/404/405/
        # 429) answers DRF's bare detail instead of the fleet envelope;
        # E-level when the configured path cannot be resolved to a callable at
        # all, which turns each of those refusals into a 500.
        from stapel_core.django import (  # noqa: F401
            exception_handler_checks as _exception_handler_checks,
        )
        # Facade metrics onto the /api/metrics/ endpoint this service already
        # serves. Registering here is what makes a module's counter appear on
        # the scrape URL without every product wiring an exporter; nothing is
        # collected until the first scrape.
        from stapel_core.observability.exporter import (
            register_prometheus_exporter,
        )

        register_prometheus_exporter()

        # The same thing for a process with no /api/metrics/ to register
        # onto: a Celery worker records comm-Task and product counters in a
        # task body and serves no HTTP, so until 0.60.7 setting EXPORTER_PORT
        # on that container opened nothing at all. Connecting the startup
        # signal here — Celery's Django fixup runs django.setup() before
        # celeryd_init fires — is what makes `celery -A config worker` serve
        # the port with no per-service line anywhere. No-op (and no celery
        # import) in a process that is not running under Celery.
        from stapel_core.observability.celery import (
            install as install_celery_exporter,
        )

        install_celery_exporter()

        # Worker-side queue guard (django/celery_consumer_guard.py): a worker
        # started with -Q that does not name its own task_default_queue
        # refuses to boot. `-Q` REPLACES the consumed set, so the default
        # queue — every beat entry, every unrouted task, this library's own
        # taskstore sweep — is consumed by nobody, and nothing is red: 27,234
        # messages piled up on a client stand while held retries were never
        # woken. celery_checks.E001 cannot see this by construction (a system
        # check has no worker and no command line). Installed here so no
        # service opts in.
        from stapel_core.django.celery_consumer_guard import (
            install as install_celery_consumer_guard,
        )

        install_celery_consumer_guard()

        # Verification factors declared by the host in
        # STAPEL_VERIFICATION["EXTRA_FACTORS"] (#145). MODULE.md documents the
        # setting as THE way a host substitutes or adds a factor, but until
        # 0.16.1 nothing in the framework applied it — declaring it did
        # nothing, silently, and a product had to call the loader from its own
        # app layer to make a security fix real. Registered pinned, so the
        # host's id wins over the library factor stapel-auth registers later,
        # whatever the INSTALLED_APPS order is.
        from stapel_core.verification.factors import load_configured_factors

        load_configured_factors()

        # Deletion tombstones (stapel_core.django.jwt.tombstone): a
        # post_delete receiver on AUTH_USER_MODEL publishes "this uid is
        # gone" into the fleet-wide revocation namespace. Connected here and
        # not left to a caller: a consumer-mode verifier cannot tell a
        # deleted uid from one it has never seen, so a deletion that forgets
        # its tombstone is a deletion a bearer token can undo.
        from stapel_core.django.jwt.tombstone import connect_deletion_tombstone

        connect_deletion_tombstone()

        # Deactivation broadcast (stapel_core.django.jwt.deactivation): a
        # post_save receiver on AUTH_USER_MODEL publishes "this uid is
        # deactivated" — and lifts it on reactivation — into the same
        # fleet-wide namespace. Connected here for the same reason as the
        # tombstone: a consumer-mode verifier learns lifecycle only from
        # claims, and a token minted while the account was live asserts
        # is_active=true until it expires. The alternative was an operator
        # procedure ("deactivate AND ban"), which is the shape this pair
        # already rejected once.
        from stapel_core.django.jwt.deactivation import (
            connect_deactivation_broadcast,
        )

        connect_deactivation_broadcast()

        # What the account's privileges are now, for the services that would
        # otherwise believe a token issued before they were lowered.
        from stapel_core.django.jwt.privileges import connect_privileges_broadcast

        connect_privileges_broadcast()

        # Admin visibility (admin-suite AS-3): re-register contrib service
        # tables (auth.Group, sessions.Session) under declaration-aware admins
        # and apply STAPEL_ADMIN["MODELS"] overrides (None = unregister,
        # admin_class = swap). No-op without django.contrib.admin; list this
        # app after it (standard layout) so autodiscover has already run.
        from django.apps import apps as django_apps

        if django_apps.is_installed('django.contrib.admin'):
            from stapel_core.django.admin.registration import setup_admin_visibility

            setup_admin_visibility()

        # DRF binds settings onto class attributes in its class bodies, once,
        # at import time — and a settings module that imports DRF
        # before it defines REST_FRAMEWORK makes every one of those binds read
        # DRF's defaults. rebind_api_settings() reloads api_settings and writes
        # the deployment's values back onto every such attribute of every DRF
        # module already imported; the set is DERIVED from the installed DRF's
        # source, so a DRF upgrade that adds one is covered without a release
        # here. Two attributes used to be repaired by hand and the other
        # twenty-one were silently inert.
        from stapel_core.django.drf_rebind import rebind_api_settings

        try:
            rebind_api_settings()
        except Exception:  # never let a repair take the boot down
            import logging
            logging.getLogger(__name__).exception(
                "rebind_api_settings() failed; REST_FRAMEWORK keys may be "
                "inert — check stapel_core.drf_settings.E001."
            )
        # The loud half (stapel_core.django.drf_rebind_checks): E-level when a
        # DRF class attribute still disagrees with the REST_FRAMEWORK value
        # this deployment configured, whatever the reason. Checks the outcome,
        # so it cannot be satisfied by the repair above merely running.
        from stapel_core.django import (  # noqa: F401
            drf_rebind_checks as _drf_rebind_checks,
        )

        # Auto-load Staff group fixture if enabled
        auto_load = getattr(settings, 'STAFF_GROUP_AUTO_LOAD', False)
        fixture_path = getattr(settings, 'STAFF_GROUP_FIXTURE_PATH', None)

        if auto_load and fixture_path:
            try:
                from .groups import load_staff_group_if_empty
                load_staff_group_if_empty(fixture_path)
            except Exception as e:
                import logging
                logger = logging.getLogger(__name__)
                logger.warning(f"Could not auto-load Staff group fixture: {e}")

        # Framework-level fix: unpoison the drf-spectacular settings singleton
        # if it was built before this project's SPECTACULAR_SETTINGS assignment
        # (import-order bug — see _unpoison_spectacular_settings docstring).
        _unpoison_spectacular_settings()


def _unpoison_spectacular_settings() -> dict:
    """Patch drf-spectacular's ``spectacular_settings`` singleton if it was
    built before the project's ``SPECTACULAR_SETTINGS`` assignment.

    Root cause: a settings module that imports drf-spectacular, itself or
    through a library, above its ``SPECTACULAR_SETTINGS``. (Core's own settings
    helpers do not import it.)

    Importing ``drf_spectacular.settings`` constructs the
    module-level ``spectacular_settings`` *singleton* by snapshotting
    ``django.conf.settings.SPECTACULAR_SETTINGS`` right then — i.e. *before*
    the project's settings module reaches its own ``SPECTACULAR_SETTINGS =
    get_spectacular_settings(...)`` assignment further down. drf-spectacular
    never re-reads the setting afterwards (no ``setting_changed`` receiver
    for it), so the singleton stays pinned to the empty defaults
    (``TITLE=''``, ``VERSION='0.0.0'``) for the rest of the process — i.e.
    every schema this process emits (live ``/schema/``, Swagger UI, and the
    offline ``spectacular`` management command) reports a blank title and
    ``0.0.0`` version, regardless of what the project actually configured.

    ``AppConfig.ready()`` runs from ``apps.populate()``, which Django calls
    only *after* settings are fully resolved — so patching the
    already-constructed singleton here, in place, via the
    apply_patches/clear_patches seam drf-spectacular ships for exactly this
    kind of override, reaches every module that already did ``from
    drf_spectacular.settings import spectacular_settings`` (same object, not
    a fresh one). ``spectacular_settings.reload()`` would *not* work:
    ``SpectacularSettings`` inherits ``APISettings.user_settings`` as-is,
    which is hardwired to the ``REST_FRAMEWORK`` key, not
    ``SPECTACULAR_SETTINGS``.

    Idempotent: if the import order was correct (singleton built after
    ``SPECTACULAR_SETTINGS`` was assigned, or ``SPECTACULAR_SETTINGS`` isn't
    set at all), the values already match and no patch is applied — zero
    effect. Safe if drf-spectacular isn't installed (ImportError -> no-op).

    Every key the project declared in ``SPECTACULAR_SETTINGS`` is restored,
    not only title/version/description; keys the singleton does not know are
    skipped. ``PREPROCESSING_HOOKS`` / ``POSTPROCESSING_HOOKS`` are merged,
    not replaced: the host's hooks in their own order, then core's required
    hooks (the base-settings list, plus the flows/verification post-processing
    hook) that the host did not list, with no duplicates. A hook key the host
    leaves out is left alone.

    Returns the dict of patches actually applied (empty if none were
    needed) — used by tests to assert on the fix without duplicating the
    patch-detection logic.
    """
    try:
        from drf_spectacular.settings import spectacular_settings
    except ImportError:
        return {}

    from django.conf import settings as django_settings

    real = getattr(django_settings, 'SPECTACULAR_SETTINGS', None) or {}
    patches = {}
    direct = {}
    for key, declared in real.items():
        if key == 'SERVE_PERMISSIONS' or not hasattr(spectacular_settings, key):
            continue
        if key in _SPECTACULAR_HOOK_KEYS:
            declared = _merge_core_hooks(key, declared)
        if _spectacular_differs(spectacular_settings, key, declared):
            patches[key] = declared
            if key.startswith('SERVE_') or key == 'DEFAULT_GENERATOR_CLASS':
                direct[key] = declared

    # apply_patches() refuses SERVE_* and DEFAULT_GENERATOR_CLASS by name.
    # Those are written straight onto the singleton.
    for key, declared in direct.items():
        spectacular_settings._original_settings.setdefault(
            key, getattr(spectacular_settings, key)
        )
        setattr(spectacular_settings, key, _spectacular_import(spectacular_settings, key, declared))
    allowed = {k: v for k, v in patches.items() if k not in direct}
    if allowed:
        spectacular_settings.apply_patches(allowed)
        if 'ENUM_NAME_OVERRIDES' in allowed:
            # drf-spectacular memoises the resolved overrides per language.
            from drf_spectacular import plumbing

            plumbing._load_enum_name_overrides.cache_clear()

    # SERVE_PERMISSIONS is the same bug with teeth. A blank TITLE is
    # embarrassing; a lost SERVE_PERMISSIONS means the singleton keeps
    # drf-spectacular's own default — AllowAny — and the schema, Swagger UI and
    # ReDoc serve the whole API surface, permission classes included, to anyone
    # who can reach the service. apply_patches() refuses this key by name, so
    # it is written straight onto the singleton, and onto the view classes that
    # read it once at import time.
    if real.get('SERVE_PERMISSIONS') and _unpoison_serve_permissions(
        spectacular_settings, real['SERVE_PERMISSIONS']
    ):
        patches['SERVE_PERMISSIONS'] = real['SERVE_PERMISSIONS']

    return patches


_SPECTACULAR_HOOK_KEYS = ('PREPROCESSING_HOOKS', 'POSTPROCESSING_HOOKS')


def _spectacular_import(spectacular_settings, key, value):
    if key in spectacular_settings.import_strings:
        from rest_framework.settings import perform_import

        return perform_import(value, key)
    return value


def _spectacular_differs(spectacular_settings, key, declared) -> bool:
    """True when the singleton's value for *key* is not what the host declared.

    Import-string settings are compared after resolution, because the singleton
    holds imported objects while the host's dict holds dotted paths.
    """
    current = getattr(spectacular_settings, key, None)
    return current != _spectacular_import(spectacular_settings, key, declared)


def _merge_core_hooks(key: str, declared) -> list:
    """Host hooks first, then core's required hooks the host did not list.

    Core's required set is the hook list of ``stapel_core.django.settings.
    SPECTACULAR_SETTINGS`` for *key*, plus (post-processing only) the
    flows/verification hook that ``get_spectacular_settings`` appends. Entries
    are deduplicated by dotted path, first occurrence wins, so a host that
    already used ``get_spectacular_settings`` gets its list back unchanged.
    """
    from stapel_core.django.settings import SPECTACULAR_SETTINGS as base

    required = list(base.get(key) or ())
    if key == 'POSTPROCESSING_HOOKS':
        required.append('stapel_core.django.openapi.extensions.stapel_postprocessing_hook')
    merged: list = []
    for hook in [*(declared or ()), *required]:
        if hook not in merged:
            merged.append(hook)
    return merged


def _unpoison_serve_permissions(spectacular_settings, declared) -> bool:
    """Force *declared* onto the settings singleton and drf-spectacular's views.

    ``SERVE_PERMISSIONS`` is an import-string setting: the singleton holds
    imported classes while the project's dict holds dotted paths, so both are
    resolved before comparing — otherwise this would rewrite on every call and
    could never report "nothing to do".

    Returns True when something was actually changed.
    """
    import inspect

    from drf_spectacular import views as spectacular_views
    from rest_framework.settings import perform_import
    from rest_framework.views import APIView

    desired = list(perform_import(declared, 'SERVE_PERMISSIONS') or ())
    changed = list(getattr(spectacular_settings, 'SERVE_PERMISSIONS', None) or ()) != desired
    spectacular_settings.SERVE_PERMISSIONS = desired

    # The views bind ``permission_classes = spectacular_settings.
    # SERVE_PERMISSIONS`` at class-definition time, so patching the singleton
    # alone leaves them holding the poisoned list — the same reason ready()
    # already rebinds DRF's own APIView attributes below.
    for _, view_cls in inspect.getmembers(spectacular_views, inspect.isclass):
        if not issubclass(view_cls, APIView):
            continue
        # ONLY the views drf-spectacular defines. Its module does
        # `from rest_framework.views import APIView`, so getmembers yields
        # DRF's base class too — and rebinding permission_classes there
        # rewrites the default for EVERY view in the process that does not
        # declare its own. That is not a documentation artifact: it made
        # passkey and TOTP endpoints staff-only at runtime in every service
        # declaring SPECTACULAR_SETTINGS, i.e. it locked users out of login.
        if not view_cls.__module__.startswith('drf_spectacular'):
            continue
        if list(getattr(view_cls, 'permission_classes', ()) or ()) != desired:
            view_cls.permission_classes = desired
            changed = True
    return changed
