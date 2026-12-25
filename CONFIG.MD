# CONFIG.MD — stapel-core

Config registry for **stapel-core** (`static-scaffold-and-config.md` §2). One
row per configuration key core reads, its **source** (`env` = the process
environment; `vault` = the secret-provider seam, `stapel_core.secrets`;
`settings` = a Django setting with a default, never required from env or
vault), what it is for, whether it is required, and its default.

`get_config(key)` (`stapel_core.config`) routes each read here: `env` keys are
read from `os.environ`; `vault` keys are delegated to `get_secret` (which is
the environment too, until a project points `STAPEL_SECRETS_PROVIDER` at
OpenBao/Vault); `settings` keys (0.92.1+) are read from the owning lib's
`STAPEL_<MOD>` dict (`## stapel-cdn` → `STAPEL_CDN`), then a flat Django
setting of the same name, then the row's default — a required `settings` row
that resolves to none of those fails `manage.py check` with
`stapel_core.config.E002`, whose hint names the row. This file is a **library registry**: at scaffold time
`assemble_scaffold` aggregates it (under the `## stapel-core` owner heading
below) with the CONFIG.MD of every other selected lib into the project's own
root CONFIG.MD, and the `config-lint` gate (CFG001–CFG003) checks the result.

The keys below are read *inside* stapel-core (its `django/settings.py`,
`secrets`, `bus`, `kafka`, monitoring), so they are owned by core and exempt
from CFG003 in a consuming project — the project need not read them itself.

**Required is enforced at boot, not on first use** (0.11.1+): a `Required:
yes` row with no value and no default used to only raise
(`ConfigUnavailable`) the first time some code path called `get_config(key)`
— possibly never, for a key nothing reads through the config seam yet. The
`stapel_config` system check (`stapel_core.config.checks`) now walks every
required key at `manage.py check` / boot-smoke time and fails loud
(`E001: config 'X' is required — needed for: ...`) before the service is
allowed to start.

**Metadata can come from code, not just this hand-written table**:
`get_config(key, purpose=..., required=...)` (or the standalone
`declare_config(key, source=, purpose=, required=, default=)`, called once at
import time) records the same purpose/required/default a regenerator would
otherwise have to trust this file to have kept in sync with the code — the
declaration never overrides a real row here (this table wins on overlap),
it only fills in keys this file does not know about yet. See
`declared_config_entries()`.

## stapel-core

### Secrets (source: vault)

| Key | Source | Purpose | Required | Default |
|-----|--------|---------|----------|---------|
| SECRET_KEY | vault | Django secret key (signing, sessions, CSRF). Prod boot refuses a placeholder. | yes | |
| JWT_SECRET_KEY | vault | HS256 JWT signing/verify secret. | no | falls back to SECRET_KEY |
| JWT_PRIVATE_KEY | vault | RS256 JWT signing key, base64 PEM (auth service only). | no | |
| SERVICE_API_KEY | vault | Shared service-to-service API key. | no | |
| POSTGRES_PASSWORD | vault | Database password. | no | stapel |
| KAFKA_CLIENT_PASSWORD | vault | Kafka SASL password. | no | |
| TELEGRAM_BOT_TOKEN | vault | Telegram bot token for the alert log handler. | no | |

### Runtime configuration (source: env)

| Key | Source | Purpose | Required | Default |
|-----|--------|---------|----------|---------|
| DJANGO_ENV | env | Deploy profile: `local` \| `prod` (turns on prod hardening). | no | local |
| DEBUG | env | Django debug mode. | no | derived from DJANGO_ENV |
| LOG_LEVEL | env | Root logger level. | no | INFO |
| SERVICE_NAME | env | Service name stamped into logs/events/alerts. | no | |
| STAPEL_HOST | env | Primary public host (ALLOWED_HOSTS / issuer / origins derive from it). | no | localhost |
| STAPEL_SITES_FILE | env | Path to the sites registry JSON (`{"sites":[{"host":…,"brand":…}]}`) — one build, N hosts. ALLOWED_HOSTS, CSRF_TRUSTED_ORIGINS, the WebSocket origin allowlist and the brand bootstrap all derive from it; empty = ordinary single-host deployment. | no | |
| STAPEL_SITES_JSON | env | The same registry inline, read only when STAPEL_SITES_FILE is unset. | no | |
| STAPEL_AUTH_SERVICE_PREFIX | env | Mount prefix of the auth service; empty = no dedicated auth service. | no | auth |
| ALLOWED_HOSTS | env | Comma-separated host allowlist; empty = derive from STAPEL_HOST. | no | |
| CSRF_TRUSTED_ORIGINS | env | Comma-separated CSRF trusted origins; empty = derive from STAPEL_HOST. | no | |
| CORS_ALLOWED_ORIGINS | env | Comma-separated CORS origin allowlist. | no | |
| CORS_ALLOW_ALL_ORIGINS | env | Allow any CORS origin (dev only). | no | False |
| REDIS_URL | env | Redis cache / session store URL. | no | redis://redis:6379/0 |
| POSTGRES_DB | env | Database name. | no | (per-service) |
| POSTGRES_USER | env | Database user. | no | stapel |
| POSTGRES_HOST | env | Database host. | no | db |
| POSTGRES_PORT | env | Database port. | no | 5432 |
| CONN_MAX_AGE | env | Django persistent-connection age (seconds); 0 = per-request. | no | 0 |
| STAPEL_BUS_BACKEND | env | Message-bus backend dotted path; kafka/nats/redis_streams are explicit opt-in (0.11.0+). | no | stapel_core.bus.backends.memory.MemoryBus |
| KAFKA_BOOTSTRAP_SERVERS | env | Kafka bootstrap servers. | no | kafka:9092 |
| KAFKA_SECURITY_PROTOCOL | env | Kafka security protocol. | no | PLAINTEXT |
| KAFKA_SASL_MECHANISM | env | Kafka SASL mechanism. | no | |
| KAFKA_CLIENT_USER | env | Kafka SASL username. | no | |
| STAPEL_BUS_CONNECT_TIMEOUT | env | Seconds a NATS publish waits for the process's first connection. | no | 3 |
| STAPEL_BUS_PUBLISH_TIMEOUT | env | Seconds a NATS publish waits for the JetStream ack. | no | 3 |
| STAPEL_BUS_CONNECT_RETRY_SECONDS | env | Seconds during which publishes fail at once after a failed NATS connect; 0 = every publish tries. | no | 5 |
| STAPEL_BUS_CONSUMER_STALL_SECONDS | env | Seconds a bus consumer may hold an EMPTY partition assignment (or make no successful poll) while the brokers answer, before it logs CRITICAL and exits 75 for the supervisor to restart; 0 disables the exit. | no | 120 |
| STAPEL_BUS_CONSUMER_HEARTBEAT_PATH | env | Liveness file a consumer touches while it owns an assignment; read by `manage.py bus_consumer_alive` (legacy alias: KAFKA_CONSUMER_HEARTBEAT). | no | /tmp/stapel-bus-consumer-alive |
| STAPEL_BUS_HANDLER_BUDGET_SECONDS | env | Seconds ONE message may legitimately occupy a bus consumer. The heartbeat records it while a handler runs, so `manage.py bus_consumer_alive` can tell a busy consumer from a hung one instead of restarting a working process mid-message. 0 = unstated, and the probe falls back to its own `--max-age`. | no | 0 |
| STAPEL_REDIS_BUS_URL | env | Redis Streams bus connection URL. | no | REDIS_URL, else redis://redis:6379/0 |
| STAPEL_REDIS_BUS_CLAIM_IDLE_MS | env | XAUTOCLAIM idle threshold (ms) before a pending entry is reclaimed from a presumed-dead consumer. | no | 60000 |
| STAPEL_REDIS_BUS_STREAM_MAXLEN | env | Approximate XADD stream cap (MAXLEN ~); 0 disables trimming. | no | 100000 |
| JWT_PUBLIC_KEY | env | RS256 JWT verify key, base64 PEM (non-signing services). | no | |
| JWT_ALGORITHM | env | JWT algorithm; auto RS256 if a key is present, else HS256. | no | HS256 |
| JWT_ISSUER | env | JWT `iss` claim. | no | https://STAPEL_HOST |
| JWT_AUDIENCE | env | JWT `aud` claim. | no | stapel |
| JWT_ACCESS_TOKEN_LIFETIME | env | Access-token lifetime (seconds). | no | 3600 |
| JWT_REFRESH_TOKEN_LIFETIME | env | Refresh-token lifetime (seconds). | no | 604800 |
| JWT_COOKIE_NAME | env | Access-token cookie name. | no | stapel_jwt |
| JWT_REFRESH_COOKIE_NAME | env | Refresh-token cookie name. | no | stapel_refresh_jwt |
| JWT_COOKIE_DOMAIN | env | Cookie domain; empty = host-only. | no | |
| JWT_COOKIE_SECURE | env | Send auth cookies only over HTTPS. | no | True |
| SESSION_COOKIE_SECURE | env | Send the session cookie only over HTTPS. | no | True |
| CSRF_COOKIE_SECURE | env | Send the CSRF cookie only over HTTPS. | no | True |
| STAPEL_TRUST_PROXY_SSL_HEADER | env | Believe `X-Forwarded-Proto` (only behind a proxy that overwrites it). | no | False |
| STAPEL_PUBLIC_API_SCHEMA | env | Serve the OpenAPI schema / Swagger / ReDoc to anonymous callers. | no | False |
| JWT_COOKIE_SAMESITE | env | Auth cookie SameSite policy. | no | Lax |
| STAPEL_WS_ALLOWED_ORIGINS | env | Comma-separated WebSocket origin allowlist, WITH ports. Required wherever browsers open cookie-authenticated sockets: empty is NOT a wildcard — cookie handshakes are refused (4403) and `manage.py check` fails with `stapel_core.jwt.E001`. `STAPEL_REALTIME['ALLOWED_ORIGINS']` is read as a fallback. | no | |
| SENTRY_DSN | env | Sentry DSN; empty disables Sentry. | no | |
| SENTRY_ENVIRONMENT | env | Sentry environment tag. | no | dev |
| STAPEL_SECRETS_PROVIDER | env | Bootstrap dotted path of the secret provider (before django.setup). | no | env provider |
| TELEGRAM_ALERT_CHAT_ID | env | Telegram chat id for alerts. | no | |
| TELEGRAM_ALERT_THREAD_ID | env | Telegram topic/thread id for alerts. | no | |

### Client IP (source: settings, `STAPEL_SECURITY`)

Never read from the environment: which header is trusted for the client IP is a security decision a stray variable must not make. `STAPEL_NETINTEL["TRUSTED_PROXY_HEADER"]` is the deprecated home of the key, honoured when this one is absent (`stapel_core.security.W001`).

| Key | Source | Purpose | Required | Default |
|-----|--------|---------|----------|---------|
| TRUSTED_PROXY_HEADER | settings | META key of a client-IP header the edge proxy overwrites on every request (e.g. `HTTP_X_REAL_IP`); `client_ip()` takes its first hop. Empty = `REMOTE_ADDR` only. | no | |

### CDN claims (source: settings, `STAPEL_CDN_CLAIMS`)

The claim mechanism of `CdnRefField` / `CdnRefListField` (`django/cdn/claims.py`). `UNTRACKED_WRITE` and `E003_LEVEL` are read from the environment as `STAPEL_CDN_CLAIMS_<KEY>`; `EXEMPT_FIELDS` is a dict and settings-only.

| Key | Source | Purpose | Required | Default |
|-----|--------|---------|----------|---------|
| UNTRACKED_WRITE | settings | What `QuerySet.update()` / `bulk_update()` of a ref field does: `error` raises `UntrackedCdnRefWrite`, `warn` logs and writes without a claim. Test suites that import `stapel_core.testing.cdn_untracked_write_gate` always get `error`. | no | error |
| E003_LEVEL | settings | Severity of `stapel_core.cdn.E003`: `warn` (default in this release) or `error`. Non-silenceable either way; the default becomes `error` once the holder libraries adopt `CdnRef*` fields. | no | warn |
| EXEMPT_FIELDS | settings | `{"app_label.ModelName.field": "reason"}` for media-named columns of models the project cannot edit; read by `stapel_core.cdn.E003` and `cdn_claims_audit`. An empty reason exempts nothing. | no | {} |

### Sitemap aggregator (source: settings, `STAPEL_SITEMAP`)

Each key is read from the environment only as `STAPEL_SITEMAP_<KEY>` (`STAPEL_SITEMAP_ORIGIN`, `STAPEL_SITEMAP_CACHE_TTL`, …); the bare key name is never read. A blank value means the default. `PROVIDERS` is a dict and is refused from the environment (`stapel_core.conf.E002`); set it in the settings dict.

| Key | Source | Purpose | Required | Default |
|-----|--------|---------|----------|---------|
| PROVIDERS | settings | Sitemap providers `{name: "<module>.sitemap_entries"}` merged over `register_sitemap_provider`; `None` removes one. | no | {} |
| CACHE_TTL | settings | Seconds a complete sitemap set is served from the cache. Env: `STAPEL_SITEMAP_CACHE_TTL`. | no | 3600 |
| PARTIAL_CACHE_TTL | settings | Seconds a set built while a provider did not answer is kept. Env: `STAPEL_SITEMAP_PARTIAL_CACHE_TTL`. | no | 300 |
| CACHE_ALIAS | settings | Django cache alias of the sitemap sets. Env: `STAPEL_SITEMAP_CACHE_ALIAS`. | no | default |
| PAGE_MAX_URLS | settings | URLs per sitemap page (protocol limit 50 000). Env: `STAPEL_SITEMAP_PAGE_MAX_URLS`. | no | 50000 |
| PAGE_MAX_BYTES | settings | Uncompressed bytes per sitemap page (protocol limit 50 MiB). Env: `STAPEL_SITEMAP_PAGE_MAX_BYTES`. | no | 52428800 |
| BATCH_LIMIT | settings | `limit` sent per provider call. Env: `STAPEL_SITEMAP_BATCH_LIMIT`. | no | 1000 |
| MAX_URLS | settings | Ceiling on URLs per site across providers; the build stops and logs "truncated at N". Env: `STAPEL_SITEMAP_MAX_URLS`. | no | 1000000 |
| CALL_TIMEOUT | settings | Seconds one provider call may take before it counts as unanswered. Env: `STAPEL_SITEMAP_CALL_TIMEOUT`. | no | 5.0 |
| URL_TEMPLATE | settings | How a site-relative path becomes a URL: `{origin}`, `{path}`, `{locale}`. Env: `STAPEL_SITEMAP_URL_TEMPLATE`. | no | {origin}{path} |
| ORIGIN | settings | Origin when the site registry is empty; empty = the request's own. Env: `STAPEL_SITEMAP_ORIGIN`. | no | |
