# stapel-core — MODULE.md

Agent-facing map of this package: what it provides, its fork-free extension
points, and anti-patterns. Use it to classify a desired change: business- or
deployment-specific behavior belongs in the **app layer** via the extension
points below; a generic fix or gap belongs **upstream** (see
[CONTRIBUTING.md](CONTRIBUTING.md)). Never fork this package to customize it.

## What this module provides

- `comm` — inter-module communication primitives: **Action** (`emit` /
  `@on_action`, transactional fire-and-forget via the outbox), **Function**
  (`call` / `@function`, synchronous RPC by name), **Task** (`start` /
  `status` / `@task_handler`, long-running work with persistent state),
  **Signal** (`signal`, at-most-once ephemeral delivery to a live observer's
  screen — silent no-op without a delivery transport) and **Projection**
  (`Projection` subclass, event-carried read-models over Action with
  generated idempotency and first-class rebuild).
  Modules never import each other — both sides know only a string name and a
  payload schema; transports are deployment configuration, not code.
- `bus` — transport-agnostic message bus (`publish`, `get_bus`, `Event`,
  `BusBackend`, `BaseBusConsumerCommand`) with in-memory, Kafka, NATS
  JetStream and per-topic routing backends.
- `conf.AppSettings` — per-app settings namespaces (the DRF `api_settings`
  pattern, generalized) with dotted-path `import_strings` seams.
- `verification` — step-up verification on any endpoint
  (`@requires_verification`), pluggable factor registry, per-user policy
  resolved via the `auth.verification.policy` comm Function, and a **fleet-wide**
  challenge/grant store (`core/fleet_cache.py`) so a factor completed in one
  service counts in the peer that demanded it. Every record it writes has a
  public verb that removes it again — `drop_challenge`,
  `drop_verification_token`, `revoke_grants` — each returning a `DropReport`
  rather than `None` (0.46.0). Since 0.47.0 **every removal in the package**
  speaks that one vocabulary (`core/drop.py`): a delete measures what it did
  instead of claiming it.
- `flows` — self-documenting business scenarios (`Flow`, `@flow_step`,
  `flow_registry`) with doc generation and a CI completeness gate.
- `i18n` — domain-agnostic shipping of localized content: per-app
  `translations/<domain>.<lang>.json` catalogs (later-wins, fork-free host
  override), a `.state.json` provenance sidecar where only `origin: human`
  counts as reviewed, write-time `translate_catalogs` (seed → translator seam,
  byte-stable, writing only where the loader reads) and the
  `check_translation_catalogs` gate. `STAPEL_I18N["LOCALES"]` is the single
  project-languages knob.
- `django` — service conventions: transactional outbox, task store,
  `StapelResponse` / `StapelErrorResponse` / error-key registry, the
  serializer seam and thin-view base (`SerializerSeamMixin` /
  `StapelAPIView`), OpenAPI helpers and postprocessing hooks, JWT auth
  middleware, common settings, management commands.
- `media` — one media interface over swappable storage backends
  (images-and-cdn.md §1): `media.describe(ref)` returns the render-metadata
  snapshot (`{mime, bytes, width, height, aspect, duration_ms, preview_b64,
  square, variants[]}`) from either the PIL/ImageField path (default,
  zero infrastructure — `generate_variants` writes `<stem>__<tier><branch>.webp`
  siblings) or the stapel-cdn service (`STAPEL_MEDIA_BACKEND="cdn"` →
  `cdn.describe` comm Function). Ladder core (min-side thumbnails 16/32/64/120,
  w/h preview branches 160–1080 incl. 560, square dedup, no upscaling) is
  reusable plan math in `media.variants`.
- `signals` — in-process Django signals for business milestones
  (`user_registered`, `user_logged_in`, `payment_completed`,
  `subscription_changed`, `media_processed`, `profile_updated`,
  `workspace_member_changed`).
- `gdpr` — `GDPRProvider` ABC, in-process `gdpr_registry`,
  `GDPRServiceConsumerCommand` for microservices mode, and the data-owner
  erasure subscriber (`register_gdpr_owner`, `pseudonymize`).
- `captcha` — `CaptchaVerifier` ABC with turnstile / recaptcha / hcaptcha /
  noop backends, plus the tiered challenge policy (`captcha/policy.py`,
  `@captcha_protected`) driven by the client's network class.
- `security` — the fleet's security primitives: `client_ip(request)` with
  its trusted-proxy configuration (`STAPEL_SECURITY["TRUSTED_PROXY_HEADER"]`),
  `parse_rate("30/m")`, the CORS credentials rule, reviewed auth backends.
- `netintel` — IP intelligence seam: `classify_ip(ip) -> IpProfile`,
  `country_of(ip)`; pluggable provider (MaxMind mmdb / generic HTTP JSON /
  null), Django-cache-backed, fail-open. `netintel.client_ip` is a re-export
  of `security.client_ip`.
- `eventstore` — append-only stream seam for high-volume streams (LLM-call
  ledger, gateway audit, analytics, delivery logs): `append` / `query`
  (cursor read) / `rollup` / `purge`; buffered batch writes, generic nullable
  identity columns (`project`/`task`/`container`), pluggable backend
  (`PostgresEventStore` default with PG time-partitions / SQLite plain-table
  degradation; ClickHouse the documented scale-out point), per-stream
  retention.
- `gateway` — privilege gateway mechanism: declared **verbs** (name + JSON
  schema + policy `{tiers, rate_limit, require_confirmation, audit_stream}`
  + handler) in a deny-by-default merge-registry; project-scoped opaque
  scope tokens (issue/verify/rotate/revoke) with network-identity binding;
  HTTP door for containers + comm Functions (`gateway.invoke` /
  `gateway.confirm`) for the control plane; two-phase confirmation; one
  audit line per outcome into the eventstore. Capability without
  credentials (system-design §5.9).
- `observability` — signals out, vendors swappable: structured JSON logging
  (`logging_config` / `configure_logging`, mandatory field set, secrets
  redacted at the formatter), a metrics facade
  (`metrics.counter/gauge/histogram/timer`) over a `METRICS_BACKEND` seam
  (Prometheus default, statsd/logging/no-op/your own), an `ERROR_REPORTER`
  seam with a Sentry-shaped interface and a no-op default, and **trace
  correlation carried in the comm envelope** — one `trace_id` follows a
  business operation from the HTTP request through every module and service it
  touches. Health/readiness are re-exported from `django.monitoring.health`,
  not re-implemented.
- `core` — framework-agnostic JWT primitives (`JWTHandler`, `TokenManager`,
  `TokenBlacklist`, `JWTConfig`).

All public root exports are lazy (PEP 562, see `__init__.py`); importing
`stapel_core` never touches Django until a Django-dependent attribute is used.

### Layers and the dependency budget (`tests/test_layering.py`, `tests/test_dependency_budget.py`)

One wheel, three declared layers. The table lives in `tests/test_layering.py`
(`LAYERS`, `DJANGO_L2`); a unit that is in none of them fails the gate.

| Layer | Units | May import |
|---|---|---|
| L0 base | `conf`, `conf_checks`, `config`, `secrets`, `security`, `signals`, `hashing`, `schema_strict`, `net` | stdlib, Django, L0 |
| L1 kernel | `comm`, `bus`, `core`, `access`, `gdpr`, `observability`, `verification`, `sites`, `eventstore`, `notifications`, `flows`, `i18n`, `language`, `staticfiles`, `templates`, `kafka` (constants used by `notifications.publish`), `django/*` except the L2 apps (incl. `django/cdn`, re-exported by `stapel_core.django`) | L0, L1 |
| L2 optional | `captcha`, `django/captcha`, `django/captcha_checks`, `netintel`, `gateway`, `django/gateway`, `media`, `django/sitemap`, `django/workspaces`, `oauth`, `lint`, `testing` | L0, L1, L2 |

Rule (R1): L0/L1 never import a higher layer at module level, and import it
lazily only through a pair in `LAZY_ALLOWED` — today four, each with its
reason: the two system-check registrations in `CommonDjangoConfig.ready()`
(`netintel.checks`, `django.captcha_checks`), the OpenAPI contract profile
reading captcha guards, and `stapel_preflight` probing the workspaces peer.
Adding a pair is a design decision written next to it. String imports
(`import_string`, root `_LAZY_EXPORTS`) are invisible to the gate.

Rule (R3): the hard dependencies in `pyproject.toml` equal `BUDGET` in
`tests/test_dependency_budget.py`. Adding one means adding it there with its
installed size and why it cannot be an extra; a feature's third-party need is
an extra imported lazily. `make layering` runs both gates.

### The contract document — `docs/capabilities.json` (`make contract`)

The machine-readable answer to *"does stapel already have a mechanism for X?"*.
Until 0.17 this repository — the most reused one in the fleet — was the only
significant library with no such document, and the reason was structural, not
neglectful: the format could describe the **configuration** surface (`axes`,
"what can be switched on") and the **substitution** surface
(`extension_points`, "what can be replaced"), and the core has no feature axes
and no OpenAPI operations. It had nothing to say in the format.

What the core does have is the **usage** surface — the symbols a product is
meant to *call* — and that is the third section, `surface`: one entry per
permission class, factory, predicate and template, each with a curated line
saying when to reach for it, and (where it applies) `instead_of`, naming the
outside symbol it displaces. Two rules make it stay true:

- the entry set is **derived** by AST from the `surface_roots` declared in
  `docs/capabilities.meta.json` — scopes, not symbols, so it cannot be a stale
  hand-written list;
- a selected export with **no intent line fails emission**, naming the symbol.
  A library that exports a mechanism it cannot explain in one line has just
  built the next mechanism nobody adopts.

Run `make contract` after touching anything under a declared root and commit
the result; `tests/test_contract.py` is the drift gate.

## Extension points (fork-free)

### Settings namespaces (`stapel_core.conf.AppSettings`)

`AppSettings(namespace, defaults, import_strings=...)` resolves each key in
order: `settings.<NAMESPACE>` dict → flat Django setting of the same name →
environment variable → default. Keys in `import_strings` are dotted paths
resolved with `import_string` — the standard seam for swapping behavior
without forking. Host apps and other stapel modules create their own
instances (e.g. `verification_settings` below).

**An environment value arrives in its default's type.** A key whose default
is a `bool`, `int` or `float` is read back from the environment in that type
(`"5242880"` → `5242880`; `true/false`, `1/0`, `yes/no`, `on/off` → bool), so
a numeric cap compares as a number and `FLAG=False` is falsy. A blank or
whitespace-only value on such a key is "unset": the declared default applies
(`KEY=` from an env-file template never turns a default-on gate off). A bool
key set to any other word keeps its declared default and fails
`manage.py check` (`stapel_core.conf.E004`); an int/float that does not parse
reaches the library as the string it is and is named by
`stapel_core.conf.W002`. A boolean read directly from the environment outside
a namespace (a settings module) uses `stapel_core.conf.env_bool(NAME,
default)`, with the same rules and the same E004; the shipped
`stapel_core.django.settings` reads every boolean that way. A number read the
same way uses `stapel_core.conf.env_number(NAME, default)` (blank or
unparseable → default, W002 names the latter). A key whose library parses the string
itself (a ceiling that also takes the word `unlimited`) is declared
`env_raw=("KEY",)` and is passed verbatim. Int/float values from the
settings dict and flat settings are never converted.

**A bool key reads strictly from every source** (`stapel_core.conf.strict_bool`):

| Source | `True`/`False` | `0`/`1` | true/false words | `None` | blank | anything else |
|---|---|---|---|---|---|---|
| `STAPEL_<MOD>` dict / flat setting | as is | bool | bool | `False` | `False` | fallback + E005 |
| environment | — | bool | bool | — | unset (declared default) | fallback + E004 |

Words: `1/true/yes/on`, `0/false/no/off`, case- and space-insensitive. The
fallback is the declared default, or `False` for a `fail_closed` key. A
rejection is recorded when the value is read (`AppSettings.bool_rejected(key)`,
cleared by `reload()`) and logged once at ERROR, for processes that never run
checks. E005 names `<NAMESPACE>.<KEY>`, where it was set and the value's type;
the value itself only when it is a number or a short word. A trust hatch that
must open only on a real `True` declares `literal_bools=("KEY",)`: any word,
even `"true"`, is rejected there (`STAPEL_DELEGATION["ACCEPT"]`).

**Two fallbacks, on purpose.** A general bool key falls back to its declared
default, because `False` is not always the safe side (a default-on signature
check turned off by a typo is a hole). A **surface axis** falls back to
`False`, because for a surface off is always safe. `gated_urls` marks every
flag it registers with `AppSettings.mark_fail_closed`, so the attribute
(`settings.FLAG`), `axis_on` and the URLconf give one answer; a package may
declare `fail_closed=(...)` in its `AppSettings` so reads before its URLconf
is imported agree too. Both fallbacks are a blocking ERROR at check time.

**Keys in `import_strings` skip the environment step** — they are implicitly
`no_env`. Such a key does not carry a value, it names the class the process
imports and runs, so a same-named env var in a shared pod would choose the
implementation of a provider, backend or policy. The project's settings dict
and the flat setting still select it; the environment does not. A deployment
that genuinely selects an implementation per environment opts out by name:
`AppSettings(..., import_strings=("PROVIDER",), env_overridable=("PROVIDER",))`.
Declaring the same key in both `no_env` and `env_overridable` raises at
construction rather than picking a winner.

**`env_enum=` — the environment may choose among the names the library
ships, and only those.** `env_overridable` is all-or-nothing, and for a
provider-shaped key neither end is right. Closed, and a deployment cannot
pick its mail backend per environment without every host re-implementing
`os.getenv` in its own settings module — which one fleet did, so the
documented variable worked there and nowhere else while W001 truthfully
reported it ignored. Open, and an env var can name an **arbitrary dotted
path**, which is precisely the threat the closure exists for.

`AppSettings(..., import_strings=("PROVIDER",), env_enum={"PROVIDER":
("resend", "smtp", "mock")})` splits the difference along the line of the
threat: choosing among implementations the library ships is a deployment
decision and belongs in the environment; naming new code to import is a
trust decision and stays in the settings module, which only the project can
write. A dotted path from the environment is refused with a message that
says where it belongs; an unknown bare name is refused with the list of
known ones. Refused, never ignored — ignoring is what the blanket closure
already did, and it is what produced a documented variable that quietly did
nothing.

The vocabulary may be an iterable, a zero-arg callable, or a dotted path to
one; callable and dotted forms resolve lazily at first read and are asked
per read, so a registry filled after boot counts and a `conf.py` never
imports its provider modules at declaration time. `env_enum` with
`env_overridable` or with `no_env` raises at construction, as does an
`env_enum` naming a key the namespace has no default for — a typo there
would silently never apply. A rejected value is `stapel_core.conf.E003` at
`manage.py check` (Error, not Warning: unlike W001 the process is not
running a safe value, it raises at first read — which on a notifications
service is the first passcode after a green-looking deploy).

**`resolvers=` — the import_strings family with a custom string→object step.**
A value that is legally "registry short name OR dotted path" cannot go through
the base class's eager `import_string`, so packages used to subclass
`__getattr__` or keep the key out of `import_strings` with a comment — the
second of which silently drops the key out of W001's scope.
`AppSettings(..., resolvers={"PROVIDER": callable_or_dotted_path})` delegates
only the resolution, at the same lazy, cached point where `import_string`
runs today; a dotted-path resolver is itself imported at first use so a
`conf.py` never drags a channel module into every import. Policy is
unchanged from `import_strings`: implicitly env-closed, reopened only by
`env_overridable`, reported by W001 with the class wording. Resolver
exceptions pass through with their own type and message (a registry's
`ImproperlyConfigured` naming the short names it knows survives instead of
degrading to a bare `ImportError`). Declaring a key in both `import_strings`
and `resolvers` raises at construction.

Ignoring a variable is silent, so it is announced: `manage.py check` emits
`stapel_core.conf.W001` (warning, tag `stapel_conf`) for every environment
variable that is set while the namespace refuses to read it, naming the
variable, the namespace and the key. Nobody has to grep a deploy manifest to
learn that the process is running an implementation other than the one the
environment asks for. **Scope is every key the namespace closes** — the
implicit closure over `import_strings`/`resolvers` *and* `no_env` — because
`no_env` was invented for the same threat model, and a set-but-ignored env
var on a policy key is exactly the "the operator believes X is configured and
it is not" silence W001 exists to end. The message branches on which family
closed the key, so it never tells an operator that a policy toggle names a
class. A key reached through a namespace's own alias route (media's
`STAPEL_MEDIA_BACKEND`) is correctly not reported: that variable IS read.

**Calling library helpers from the settings module**
(`stapel_core.settings_loading`). A helper meant to be called from a settings
module takes explicit arguments and reads no settings. While settings modules
execute, no read is reliable: a later line or a later layer may still change
the value. `AppSettings` answers such a read from the settings layers executing
at that moment (`base.py` under `stand.py`), then the environment, then the
default. It never caches the answer, warns once per call site
(`EarlySettingsReadWarning`, with the file and line), and records the read. When
the core app becomes ready every record is compared with the final settings,
and a difference raises `ImproperlyConfigured`, naming the namespace, the key
and the call, never the values: the caller acted on a value the deployment does
not have. The comparison uses the values as the host wrote them, so import
strings and normalised keys do not count as differences. A dict or list edited
in place after the read is still the object the caller got, so it is logged
and does not stop the start. To fix a difference, pass the value explicitly,
or make the call at the end of the module `DJANGO_SETTINGS_MODULE` names. The
same step refuses to start when `django.conf.settings` lacks names its module
defines (the module was imported directly and something used
`django.conf.settings` before it finished, or the names were assigned on it
after Django had loaded it); a settings object that is not Django's own is not
asked. After that step reads are cached as usual, without looking at the stack.
Without the core app in `INSTALLED_APPS` the end of `django.setup()` counts
instead, and nothing is compared.
A settings package whose `__init__.py` imports a layer is warned about, not
refused. When that layer star-imports the core settings, the warning appears
only if a Django setting stands above the star-import. Leave that file empty.
`STAPEL_CORE["EARLY_SETTINGS_READ"] = "warn"` logs both instead. Settings
layers are recognised by the top-level package they share with the settings
module. Code that needs one setting at that stage uses `host_setting(name,
default)` instead of `django.conf.settings`.

### comm transports — `STAPEL_COMM` dict (`comm/config.py`)

| Key | Default | What it customizes |
|---|---|---|
| `ACTION_TRANSPORT` | `"inprocess"` | Action delivery: `inprocess` \| `bus` \| `memory` (`bus` delegates to `stapel_core.bus`) |
| `OUTBOX_ENABLED` | `True` | Route every `emit()` through the transactional outbox (disable only in tests) |
| `OUTBOX_RETENTION_DAYS` | `14` | How long a delivered outbox row is kept once `sweep_outbox --apply` is scheduled; `None` keeps it |
| `OUTBOX_RETENTION_STREAMS` | `{}` | Topic prefix → days or `None`, longest prefix wins, e.g. `{"audit.": None, "chat.": 2}` |
| `OUTBOX_PARK_AFTER_DAYS` | `7` | A row that has failed for this long is parked (with the next key); `None` retries for ever |
| `OUTBOX_PARK_MIN_ATTEMPTS` | `20` | ... and at least this many attempts |
| `OUTBOX_STALLED_MINUTES` | `15` | A row due for longer than this is reported: no relay is running, or it does not keep up |
| `EMIT_OUTSIDE_ATOMIC` | `"warn"` | `emit()` with the outbox on but outside `transaction.atomic()`: `warn` (log with stack) \| `error` (raise `EmitOutsideAtomicError`) \| `allow`. Set `error` in module test settings to gate on it |
| `FUNCTION_TRANSPORT` | `"inprocess"` | Function RPC: `inprocess` \| `nats` \| `http` \| dotted path to `transport(name, payload, timeout=None)` (e.g. gRPC) |
| `FUNCTION_ROUTES` | `{}` | http transport: longest-prefix map of function name → base URL, e.g. `{"cdn.": "http://svc-cdn:8000/cdn"}` |
| `FUNCTION_TIMEOUT` | `5.0` | Default Function call timeout (seconds) |
| `LARGE_REPLY` | `{}` | A request/reply too large for one broker message travels by REFERENCE through a shared object store instead (`comm/overflow.py`): `{"STORE": "django" \| dotted path \| None, "THRESHOLD_BYTES": None (= the broker's `max_payload`), "TTL_SECONDS": 86400, "PREFIX": "stapel/comm/overflow"}`. The same store on both ends; the caller's transport resolves it, so no call site changes. Unset (default) = the old loud refusal. Boot-gated by `stapel_core.comm.E004` |
| `CHECKPOINT_INLINE_MAX_BYTES` | `65536` | Largest task checkpoint value kept inline in the row's JSON column; above it the value rides `LARGE_REPLY["STORE"]` |
| `NATS_URL` | `"nats://nats:4222"` | NATS transport broker address |
| `NATS_SUBJECT_PREFIX` | `"stapel.fn"` | NATS Function subject prefix |
| `VALIDATE_SCHEMAS` | `True` | Validate payloads against schemas from `@function` / `@on_action`. On everywhere, `DEBUG` included and excluded; set `False` to opt out explicitly. A refusal raises `SchemaValidationError` naming the field path and the violated rule (`payload.code: expected type string or null`), never the value, with no chained jsonschema error; `.path` and `.rule` carry the two parts. Property names are written only when the schema declares them (an undeclared key in a path reads `<key>`; refused extra properties are counted), and the message is capped at a few hundred characters. The gateway's `ArgsInvalid` is worded the same way (`args.<field>`) |
| `TASK_EXECUTOR` | `"inline"` | How a worker runs a claimed task: `inline` \| `celery` \| dotted path to `callable(task_id)` |
| `TASK_DISPATCH` | `"action"` | How `task.requested` reaches the worker: `action` (rides `ACTION_TRANSPORT`) \| `bus` (task.\* events go straight to the bus) \| `inline` (synchronous, tests only) |
| `SIGNAL_TRANSPORT` | `"none"` | Signal delivery: `none` (silent no-op — the right setting for every HTTP-only host) \| a name registered with `register_signal_transport()` (`"channels"`, from `stapel-realtime`) \| dotted path to `transport(stream_key, frame)`. Boot-gated by `stapel_core.comm.E003` |
| `SERVICE` | `None` | Service name stamped into emitted events; falls back to `SERVICE_NAME` |

`comm_setting()` also reads `HTTP_CONNECT_RETRIES` (2), `HTTP_POOL_CONNECTIONS`
(10), `HTTP_POOL_MAXSIZE` (50) for the pooled http transport session.

**Checkpoints — a retry is bound to a STEP, not to the handler.** The retry
ladder re-runs the whole handler, so a handler whose first step calls a paid
provider pays for it again on every attempt (2026-09-09: six transcriptions
of one 148-minute meeting, because the step *after* transcription was the one
failing). Any handler with a priced step records it:

```python
@task_handler("llm.transcribe")
def transcribe(payload):
    transcript = resume("transcript")
    if transcript is None:
        transcript = call("stt.run", payload)   # the expensive step
        checkpoint("transcript", transcript)
    return persist(transcript)                  # the step that may fail
```

`checkpoint(name, value)` writes to the task row immediately (a value over
`CHECKPOINT_INLINE_MAX_BYTES` travels by reference through the overflow
store); `resume(name)` reads back what an earlier attempt recorded, or
`None`; `current_task()` gives the `TaskContext` (id, kind, attempts) for
code that prefers an explicit object. Cleared when the task succeeds, kept on
a parked one.

**One terminal outcome per task.** A claim is `(RUNNING, attempts)`; the
worker's DONE / retry / FAILED and the sweep's deadline-FAILED / recovery are
conditional UPDATEs on what each party read, so exactly one of them decides
and announces (`task.completed` or `task.failed`, never both). An attempt
that finishes after losing its claim (the sweep failed it, a recovered newer
attempt took it) is a *late outcome*: the row keeps the decided outcome,
nothing is announced, no callback runs; it is an ERROR log and
`comm_task_late_outcome_total{kind, outcome}`. Replies that attempt paid for
stay in the overflow store under the task's call ledger for a re-run (until
their TTL). Checkpoint and call-ledger writes carry the same claim condition:
a loser writes nothing to the row. After a recovery the newer attempt re-runs
the handler; work outside `call()` / `checkpoint()` is paid again.

Registration seams: `@on_action(name, schema=...)` / `subscribe_action()`
(0..N subscribers per Action), `@function(name, schema=...)` /
`register_function()` (exactly one provider per Function),
`@task_handler(kind)` / `register_task()` (one executor per Task kind).
Registries: `action_registry`, `function_registry` (`comm/registry.py`).

**Fact schema ownership (since 0.96.0).** An Action's schema belongs to the
module that emits it: its `schemas/emits/<name>.json` (autoloaded per
INSTALLED_APP, attributed to that app) or `action_registry.register_schema(name,
schema, owner=...)`. Only those declarations write the emit registry, and
`emit()` validates against the first owner's schema. `@on_action(name,
schema=...)` is a CONSUMER guard stored per subscription: it is checked only
on what that handler is about to receive, and a payload it refuses is parked
for that handler (`bus_dlq_total{reason="consumer_schema"}`, ERROR log naming
the handler; `UNPROCESSABLE_PAYLOAD="raise"` makes it that handler's
retriable failure instead) — never a refusal of the emit, never a change to
the owner's schema. A consumer schema stricter than the owner's therefore
filters that consumer only; the other subscribers still receive the fact.
Two packages declaring one fact's emit schema differently is
`stapel_core.comm.E011` (both named; the first declaration stays in force),
identical declarations `W011`. A module with its own variant of a fact names
it under its own prefix (`orders.payment.completed`, not `payment.completed`).
Bricks gate themselves with
`stapel_core.testing.assert_module_registers_only_own_emit_schemas("<package>")`.
Core's own facts (`gdpr.section.erased`, `gdpr.owner.alive`,
`notification.requested`; every `*/schemas/emits/*.json` in the package) are
declared with `owner="stapel_core"` by
`stapel_core.comm.schemas.register_core_emit_schemas()` from core's
`AppConfig.ready()` and the taskstore autoload, so they are validated at emit
in every process. Core subscribes to stapel-gdpr's facts without `schema=`.

### Outbox atomicity — `mutate_and_emit()` + emit-check (`comm/actions.py`, `lint/emit_check.py`)

The outbox guarantee — *the event leaves iff the surrounding transaction
commits* — is a seam, not a discipline. The canonical mutation+emit pattern:

```python
from stapel_core.comm import mutate_and_emit

with mutate_and_emit() as emit_event:
    listing.status = ListingStatus.PUBLISHED
    listing.save(update_fields=["status"])
    emit_event("listing.published", {"listing_id": str(listing.pk)},
               key=str(listing.pk))
```

Everything in the block commits or rolls back as one unit; the yielded
callable has the exact `emit()` signature (0..N calls per block, refuses to
run once the block exits). `with mutate_and_emit():` without `as` is valid
when emits happen through `emit_*` helper functions inside the block.
Nesting inside a wider `transaction.atomic()` joins the outer transaction.

Mechanical guards behind it (they also protect plain `emit()`):

- a failed emit inside an atomic block marks the transaction rollback-only
  before propagating — swallowing the exception cannot commit the mutation
  without its event (the categories C1 bug class);
- `emit()` outside any atomic block (mutation and outbox row in separate
  transactions — the listings L2 bug class; also emit inside `on_commit`
  callbacks) is flagged per `EMIT_OUTSIDE_ATOMIC` above — and under tests
  that question is asked against DEPTH, see the emit gate below;
- a row is marked `dispatched_at` only once the transport has CONFIRMED that
  message — its own delivery report came back without error
  (`stapel_core.bus.delivery`) — never on the strength of `publish()`
  returning or of a drained queue (a message whose delivery failed for good
  leaves librdkafka's queue too). The first-chance dispatch after commit and
  the relay sweep both wait; a failed or missing report leaves the row unsent
  and it is re-sent;
- `mutate_and_emit(using=...)` accepts only the default database: the outbox
  lives there, so any other alias raises `MultiDatabaseEmitError` before
  anything is written;
- `python -m stapel_core.lint.emit_check .` — static CI gate for the same
  classes (EMIT001 emit in except, EMIT002 swallowed emit, EMIT003
  mutation+emit without shared atomic, EMIT004 emit in on_commit, EMIT005 a
  module-level `emit_*` helper with zero call sites anywhere in the scanned
  package — declared-but-unwired, the `stapel_listings.events.
  emit_listing_updated` defect). Lexical only; suppress a proven false
  positive with `# emit-check: ok — <reason>`. Module repos run it in
  pre-commit/CI next to ruff.

### Outbox retention, parked rows, a relay that is not running (`django/outbox/`)

The outbox is a transit table, but its rows hold the full payload of every
event. What happens to them:

- **Delivered rows** are deleted by `manage.py sweep_outbox --apply` after
  `OUTBOX_RETENTION_DAYS` (14), or the value of the longest matching prefix in
  `OUTBOX_RETENTION_STREAMS`. Without `--apply` the command only counts, per
  topic. Nothing is deleted until a host schedules it: splat
  `get_outbox_beat_schedule()` (`stapel_core.django.outbox.beat`) into
  `CELERY_BEAT_SCHEDULE`, or run the command from cron. Deletes run in batches
  of 1000, each its own transaction; the count exits with 3 when
  rows are past their retention, `--apply` with 1 when it left some. Prefixes
  that match no topic are named. The delete is one SQL statement that repeats
  every condition, so a row put back for delivery meanwhile survives; it sends
  no `post_delete` signals. A host that replays events from the outbox sets
  `None`, or a value longer than its replay window, first.
- **Rows that keep failing** are retried with backoff until they have failed
  for `OUTBOX_PARK_AFTER_DAYS` *and* `OUTBOX_PARK_MIN_ATTEMPTS` times, then
  parked (`parked_at`): never retried on their own, never deleted by the sweep,
  counted in `bus_dlq_total{reason="outbox"}`. `manage.py redrive_outbox` lists
  them; with ids, `--topic` or `--all` it puts them back in the queue;
  `--discard <ids>` deletes them.
- **A relay pass** (`dispatch_pending`) locks, publishes and marks each row in
  a transaction of its own. When a row fails because its broker cannot be
  reached (`BusBackend.broker_unavailable(exc)`), the other rows of that broker
  stay untouched, and the next pass begins with the failed row again, so one
  relay sends the rows that waited through an outage in their order; the attempt
  counts towards parking. Two events can be overtaken: one that timed out while
  no other row of its broker was waiting backs off, and a later event can be sent
  first; and an event committed after the broker is back is sent right after its
  commit, before the relay has sent the waiting ones.
  A message that the broker refuses backs off alone. A timeout on a working NATS
  or Redis connection is checked with the next row of that broker, at the cost of
  at most one more timeout per pass: if it is taken, the first row backs off
  alone. Rows of other brokers and in-process rows are still tried, at any
  `--batch`: the rows that showed a broker to be unreachable do not count towards
  it, nor do rows held by another relay, of which a pass looks past a few (it
  reads at most five times `--batch` rows). A row waits only for the backend that
  carries it (`BusBackend.confirm(event_id, report, timeout)`); a row whose
  subscribers run in the relay's process (in-process transport, `MemoryBus`) is
  marked only when nothing at all is left queued on the bus
  (`BusBackend.unacknowledged(timeout)`), because they can publish there themselves, and otherwise they run again. Together such rows cost
  a pass at most one full flush timeout. During a long outage rows that no pass has reached yet count
  as due (`W004`, `checks.outbox`).
- **Several relays at once.** Where the database has `SKIP LOCKED` (PostgreSQL,
  MySQL 8.0.1+, MariaDB 10.6+, Oracle) a relay passes over a row another relay
  is sending, so two relays never send the same row at the same time and share
  the work. They can swap neighbouring events; order needs a single relay. On older MySQL and MariaDB the second one waits for the row and then
  finds it marked. SQLite has no row locks: two relays can send the same row, so
  run one. Nowhere is this "exactly once": the first attempt right after commit
  takes no lock, and a row whose confirmation was lost is sent again.
  Subscribers must be idempotent.
- **`last_error`** holds the exception class and the first line of its message,
  with values of the event replaced by `<payload>`; at most 300 characters.
  Short, reformatted or partial values are not recognised and can remain.
- **A relay that is not running** shows as `checks.outbox` in `/api/health/`
  (not critical: the service still answers 200, status `degraded`) and in
  `stapel_dependency_up{dependency="outbox"}`.

| id | level | meaning |
|---|---|---|
| `stapel_outbox.E001` | Error | a retention or parking setting cannot be read |
| `stapel_outbox.I001` | Info | no retention chosen, and a beat schedule without a `sweep_outbox` entry |
| `stapel_outbox.I002` | Info | no retention chosen, and delivered rows more than two days past the default exist |
| `stapel_outbox.W003` | Warning | parked rows exist |
| `stapel_outbox.W004` | Warning | rows due for longer than `OUTBOX_STALLED_MINUTES` exist |
| `stapel_outbox.I005` | Info | a prefix kept for ever (`None`) matches no topic: a typo, or a stream without rows |

`OUTBOX_RETENTION_DAYS` in the settings (a number or `None`) or any entry in
`OUTBOX_RETENTION_STREAMS` is a choice and silences I001 and I002.

**The emit gate under tests — `stapel_core.testing`.** `EMIT_OUTSIDE_ATOMIC =
"error"` was supposed to be how a library gated on the rule above in CI, and
it could never fire there: the switch only runs with the outbox on, and
pytest-django wraps every database test in a transaction, so
`connection.in_atomic_block` is True from the first line of every test body. A
gate that cannot start — green in every suite that set it, proving nothing
about any of them. What the rule really asks is whether the code under test
opened a transaction of its OWN, which is measurable inside the test
transaction as atomic DEPTH against the depth the test started at
(`comm/atomic.py`). Install it in a suite with one import:

```python
# conftest.py
from stapel_core.testing import (  # noqa: F401
    emit_outside_atomic_allowed,   # the per-test opt-out
    emit_outside_atomic_gate,      # autouse: the import IS the installation
)
```

An `emit()` at baseline depth then raises `EmitOutsideAtomicError` whatever
production's `EMIT_OUTSIDE_ATOMIC` says. A test that means to emit there —
one exercising the production modes of the guard, or a test with no
transaction to speak of — takes the `emit_outside_atomic_allowed` fixture and
gets the production semantics back for its duration. The gate's own self-test
is `tests/test_emit_atomic_gate.py`: an emit at baseline depth must raise, and
the inert behaviour it replaces is pinned there too.

Review checklist for data-holding modules: every emit is atomic with its
mutation, and a `test_failing_emit_rolls_back`-class test exists (see
`tests/test_emit_atomicity.py` here for the reference shapes).

### Signal — the observer-facing primitive (`comm/signals.py`)

Action, Function and Task all address **code**. Signal addresses a **human's
screen**: *"show this to a live observer, if one is watching."*

```python
from stapel_core.comm import mutate_and_emit, signal

with mutate_and_emit() as emit_event:
    recording.status = "ready"
    recording.save(update_fields=["status"])
    emit_event("recording.completed", {...})           # the fact — durable
    signal(f"recordings:ws:{workspace_id}",             # the screen — ephemeral
           "recording.status",
           {"recording_id": str(recording.pk), "status": recording.status})
```

Guaranteed: delivery only to subscribers connected at the moment of the emit;
ordering within one stream key; never ahead of the transaction it describes
(scheduled through `transaction.on_commit`, no outbox row). NOT guaranteed:
delivery at all, ordering across streams, redelivery, any history. Losing a
frame is correct behaviour — the truth stays in the DB behind REST, and a
signal is a reason to refetch, never the state itself. Durability, where a
module needs it (chat), belongs to that module's own model.

- **Addressing** — `<mod>:<scope_type>:<scope_id>[:<topic>]`, built with
  `stream_key("recordings", "ws", workspace_id)` and validated on every emit
  (`InvalidStreamKey`). The scope is part of the name so a group physically
  cannot cross a workspace; the name is not a secret, subscription is
  authorized separately and fail-closed by the substrate.
- **Envelope (wire v1)** — `{"v": 1, "type", "stream", "payload"}`. `stream`
  is optional in the schema (a v1 socket serves one stream) but always
  populated: it is what makes a multiplexed socket possible later without a
  v2 envelope. There is deliberately no `seq` — frame kind is structural, so
  an ephemeral frame can never be mistaken for, or persisted as, journal
  state. Frame types reserved by the wire protocol (`hello`, `welcome`,
  `ping`, `kick`, …) are refused (`InvalidSignalType`).
- **Transport seam** — `STAPEL_COMM["SIGNAL_TRANSPORT"]`, closed by default.
  Core carries the emitter only (stdlib; no channels, no redis, no ASGI):
  emitting has to be free for the libraries that never serve a socket, or
  modules quietly stop signalling. Delivery — consumers, per-stream
  authorization, revoke/kick — is the separate `stapel-realtime` library,
  which calls `register_signal_transport("channels", …)` from its
  `AppConfig.ready()`. Contract: `transport(stream_key, frame)`, called after
  commit, may raise (the frame is dropped and logged; a courtesy to an
  observer must never break the caller).
- **Not an Action in the browser.** Signals never ride the outbox:
  at-least-once with 300s of retries would deliver "typing…" five minutes
  late into a table with no retention, and an Action's subscriber is a module
  obliged to handle it, while a Signal's subscribers are 0..N browsers whose
  absence is normal. The canonical bridge is the opposite direction and is
  encouraged: an `@on_action` handler turns a committed fact into a
  `signal()`.

### Realtime border — realtime-check (`lint/realtime_check.py`)

Four independent realtime implementations already exist in the fleet (video
lobby, chat, studio-dialog, runner-protocol) and three of them re-invent the
same 80% — none mounted by any host, all green in isolation. `python -m
stapel_core.lint.realtime_check .` is the border that stops the fifth, drawn
by asking who is on the other side of the socket: **a human in a browser →
`stapel-realtime`, emitting through `comm.signal()`; our own process → a
named application protocol (`stapel-runner-protocol`) that owes an answer to
"why not a Function/Task"**.

RT001 Channels consumer, RT002 hand-rolled socket auth middleware (the one
home is `stapel_core.django.jwt.channels`, G14), RT003 raw
`websockets.serve()` — errors; RT004 hand-rolled SSE endpoint, RT005 direct
channel-layer fan-out instead of `comm.signal()` — warnings. Suppress a
genuine one-off with `# realtime-check: ok — <reason>`; the four existing
implementations are grandfathered by an in-code allowlist where every entry
names the migration phase that deletes it. That list is a debt register: it
shrinks, never grows.

### Projections — event-carried read-models (`comm/projections.py`, `django/projections/`)

A cross-domain read (a catalog listing showing its like count owned by an
engagement module) is served by a **local read-model table** that a consumer
fills from the owner's Action events — no synchronous call on the read path.
The pattern was re-invented per table (idempotency hand-rolled as a unique
constraint, backfill as a one-off script, counters drifting when a bulk
`update()` skipped a `post_save` signal). `Projection` formalises it. Declare
which topic(s) feed which table and how each event upserts a row; subclass the
read-model from `ProjectionModel` (it carries the source key + sequence +
event-id bookkeeping):

```python
from django.db import models
from stapel_core.comm import Projection
from stapel_core.django.projections.models import ProjectionModel

class ListingLikes(ProjectionModel):          # the read-model table
    likes_count = models.PositiveIntegerField(default=0)
    class Meta:
        app_label = "catalog"

class ListingLikesProjection(Projection):     # the declaration
    name = "catalog.listing_likes"
    consumes = "engagement.likes_changed"     # Action topic(s)
    model = "catalog.ListingLikes"
    source_key = "listing_id"                 # payload field = row identity
    source_of_truth = "engagement.likes_export"  # Function for rebuild
    sequence_field = "revision"               # ordering token (else event ts)
    def apply(self, event):
        return {"likes_count": event.payload["likes_count"]}
```

The framework gives, once: **idempotency + ordering** — an event applies only
if its position (`sequence_field`, else event timestamp) is strictly newer
than the row's, so a redelivered duplicate is a no-op and a reordered/stale
event never overwrites fresher state (idempotency by event id + unique source
key, §10); a **consumer runner** wired through the ordinary action registry
(same in-process `on_commit` delivery in a monolith, same bus consumer across
services — the projection code does not change on split); **first-class
rebuild** — `manage.py rebuild_projection <name>` (or `comm.rebuild(name)`)
re-derives the whole table from the owner's `source_of_truth` Function,
batched, all-or-nothing, with progress, and `--check` (`comm.drift_check`)
compares row counts without writing; **`comm.projection_status(name)`** for
row count / last sequence / lag.

**Two modes, one declaration** (projections-and-composition §1). The mode is
a property of TOPOLOGY at process start, never of business code.
`resolve_mode(proj)` auto-detects it from the owner's app label — the first
`consumes` topic prefix (`"engagement.likes_changed"` → label `engagement`;
convention: a module's `app_label` == its bus namespace prefix; looked up
via `apps.get_app_config(label)`, NOT `is_installed()` which compares dotted
module paths). Optional `force_mode = "local" | "remote"` overrides.

- **remote** (owner not installed — separate services): everything above; a
  materialised table fed from the bus, `model` required.
- **local** (owner installed in the same process): no table, no bus
  subscription (`wire_projections()` skips it); reads go first-hand through
  the owner's **`live_query`** Function — a keyed batch lookup, contract
  `{"keys": [<str>, ...]}` → `{key: {..fields..}}`. `live_query` required
  in local mode; `model` optional.

Business code never branches on the mode — it calls the ONE accessor
**`comm.projections.read(name, keys)`** (never the ProjectionModel ORM
directly — that hard-wires remote mode into the caller): returns
`{key: fields}` with stringified keys, identical shape in both modes; absent
keys are simply missing.

Loud config validation at app ready (`validate_registry`, raises
`ProjectionConfigError`), branched by resolved mode: local requires
`live_query` (model/table checks skipped); remote requires `model` and the
existing checks — **one table = one source** (no two projections target the
same model), the model must derive from `ProjectionModel`, required
attributes present. Rules the primitive encodes (review/lint
matters): projections are read-only for business code; one projection owns one
source domain and its table (projected fields never mixed with locally
computed aggregates); the data *owner* computes each aggregate and publishes
it as a fact via `emit()` in its transaction — one-directional fact streams,
never `post_save` recompute loops. The owner's `source_of_truth` Function
pages with `{"cursor", "limit"}` → `{"rows": [{source_key, "seq", **fields}],
"cursor", "total"}`. Install the `stapel_core.django.projections` app to get
the model base and the management command.
`rebuild`/`drift_check`/`projection_status` remain remote-only (local data is
live by construction). Composite libs (stapel-shop &c.) are the canonical
home for cross-domain Projection declarations ("glue" between domain-blind
engines — reviews may not know about listings; the composite may).

### Bus backends — `STAPEL_BUS_BACKEND` (`bus/router.py`)

Resolution: env var first (12-factor), Django setting second, default
`"memory"` (0.11.0+ — kafka/nats/redis are explicit opt-in; see
`bus/router.py`'s docstring for why). Value is a shorthand or any dotted
path to a `BusBackend` subclass — a custom broker needs zero core changes:

| Shorthand | Backend dotted path |
|---|---|
| `memory` | `stapel_core.bus.backends.memory.MemoryBus` |
| `kafka` | `stapel_core.bus.backends.kafka.KafkaBus` |
| `nats` | `stapel_core.bus.backends.nats.NatsJetStreamBus` |
| `redis_streams` (alias `redis`) | `stapel_core.bus.backends.redis_streams.RedisStreamsBus` |
| `routing` | `stapel_core.bus.backends.routing.RoutingBus` |

`routing` splits topics across brokers via `STAPEL_BUS_ROUTES` (env JSON or
Django dict) mapping topic prefix → shorthand/dotted path;
longest-prefix-wins, `""` is the default route (e.g.
`{"task.": "kafka", "": "nats"}`). Connection settings (`bus/_config.py`,
env-first then Django setting): `STAPEL_BUS_NEW_GROUP_START` (`earliest` | `latest`, see below),
`KAFKA_BOOTSTRAP_SERVERS`,
`KAFKA_SECURITY_PROTOCOL`, `KAFKA_SASL_MECHANISM` / `_USERNAME` / `_PASSWORD`;
`NATS_URL`, `STAPEL_NATS_STREAM` (`stapel-events`), `STAPEL_NATS_EVENT_PREFIX`
(`stapel.evt`); `STAPEL_REDIS_BUS_URL` (falls back to `REDIS_URL`),
`STAPEL_REDIS_BUS_CLAIM_IDLE_MS` (`60000` — XAUTOCLAIM staleness threshold),
`STAPEL_REDIS_BUS_STREAM_MAXLEN` (`100000`, approximate XADD trim; `0`
disables); `STAPEL_BUS_FLUSH_TIMEOUT` (`5`, seconds — see `flush()` below);
the NATS publish timeouts (next paragraph). `redis_streams` maps one topic to one Redis stream (XADD), one
consumer group per subscriber (XREADGROUP+XACK, group name = the `group`
passed to `consume()` — same convention as Kafka's `group.id` / NATS's
durable name), and reclaims entries abandoned by a dead consumer via
XAUTOCLAIM once idle past the claim threshold. Consumers subclass
`BaseBusConsumerCommand`.

**A NATS publish waits a bounded time.** `publish()` runs in the process that
made the change, so its waiting is short, and the outbox relay does the rest:

| Setting (env, then Django setting) | Default | Meaning |
|---|---|---|
| `STAPEL_BUS_CONNECT_TIMEOUT` | `3` | seconds a publish waits for the process's first connection |
| `STAPEL_BUS_PUBLISH_TIMEOUT` | `3` | seconds a publish waits for the JetStream ack |
| `STAPEL_BUS_CONNECT_RETRY_SECONDS` | `5` | after a failed connect, publishes fail at once (`BrokerUnavailable`) for this long, then one tries again; `0` makes every publish try |

A value that is not a usable number of seconds is replaced by the default and
reported as `stapel_core.bus.W003` (Warning). Once connected, nats-py reconnects
by itself. A publish that timed out may have reached the stream: sending the
same event again is safe within the stream's duplicate window
(`Nats-Msg-Id: event_id`), and outside it the subscriber sees it twice. Redis
Streams and Kafka have no such suppression, so there a repeated publish is a
second entry with the same `event_id`. Consumers wait for the broker without a
limit. The Redis client takes its timeouts from the query of
`STAPEL_REDIS_BUS_URL` (`?socket_connect_timeout=3&socket_timeout=3`; keep the
latter above the consumer's `poll_timeout`).

**A consumer group is an identity.** `consume_actions` reads as
`<service>.actions`, the service being `STAPEL_COMM["SERVICE"]`, else
`SERVICE_NAME`. **Changing `SERVICE_NAME` replays the retained stream** through
every handler, because the new name is a new group, unless
`STAPEL_COMM["SERVICE"]` or `--group` pins the old one.
`STAPEL_SERVICE_NAME` does not affect the bus identity. A group that does not
exist yet starts where `STAPEL_BUS_NEW_GROUP_START` says: `earliest` (default,
everything the broker still holds) or `latest` (only what is published from
then on). The setting never moves an existing group. Any other value stops the
consumer and is `stapel_core.bus.E002`. The creation of a group is logged as a
WARNING, `NEW consumer group`, with its name, start and the number of retained
entries; for a service that is not new, that line means a changed name. "New"
is per durable on NATS, per topic on Redis Streams, and per partition without a
committed offset on Kafka, so there `latest` can skip the first events of a
topic or partition added later, and an existing group whose offset has expired
or is out of range jumps to the end.

**In-process consumers** (`bus/subscriptions.py`, 0.94.0). On an in-process
bus no consumer command can run (core refuses to start one), so a library
subscribes the same handler from `AppConfig.ready()` with
`stapel_core.bus.subscribe_in_process(topic, handler)`. The registry is
module-level: it survives `reset_bus()` and `MemoryBus.clear()`, only
in-process backends deliver to it (synchronously, inside `publish()`), and a
`RoutingBus` delivers through the backend that owns the topic.
`carries_in_process(topic)` answers "is this topic delivered in this process"
via `BusBackend.backend_for(topic)` (a plain backend answers itself; a
`RoutingBus` answers its route). Users: stapel-cdn (ref sync), stapel-notifications
(`notification.requested`). A handler defers to `on_commit` or wraps itself in
a savepoint when it must not see or break the publisher's transaction.

Every broker backend wraps each handler attempt in
`stapel_core.django.db.worker_db_lifecycle()` — a custom backend must do the
same. A consumer loop has no request lifecycle, so without it the connection
the first event opened is reused for days, and the first idle drop by the
database server turns into a permanent outage (every later event fails with
`InterfaceError: connection already closed`, retries included, because they
all reuse the same dead socket). `close_stale_connections()` probes with
`is_usable()` rather than trusting `close_old_connections()`, which by design
only closes what already errored or aged out.

**Publishing is not delivery — `flush()`.** `publish()` is fire-and-forget,
and for an asynchronous producer that is literal: librdkafka accepts the
message into a process-local queue and a background thread delivers it, so
`publish()` returning says nothing about a broker having seen anything. A
process that exits right afterwards takes the queue with it — librdkafka says
so on the way out (`Producer terminating with 1 message (464 bytes) still in
queue`), and that message is *lost*, not delayed. So:

- `BusBackend.flush(timeout) -> int` waits for the transport's delivery
  reports and returns how many messages are STILL undelivered; `0` is the
  only answer that means nothing was lost. The default implementation returns
  `0` — correct for every backend whose `publish()` already returns on the
  broker's acknowledgement (memory, Redis Streams' XADD, NATS JetStream's
  awaited PubAck). `KafkaBus` overrides it with `Producer.flush(timeout)`;
  `RoutingBus` sums over the backends this process actually opened.
- `stapel_core.bus.flush(timeout=None)` is the process-wide form. It never
  *creates* a backend (a process that never published must not dial a broker
  to learn it has nothing in flight) and logs a WARNING naming the count when
  something is left behind. Timeout: `STAPEL_BUS_FLUSH_TIMEOUT` (env, then
  Django setting), default 5s — bounded, because the wait is on the exit path
  of a process that has already finished its work.
- **It is automatic.** The first `get_bus()` in a process registers an
  `atexit` hook that flushes, so no library author has to remember. `atexit`
  rather than a wrapper around `BaseCommand.execute` because the process that
  loses the message is not always a management command: it is also a celery
  task process (which never passes through `BaseCommand.execute` for the code
  that publishes — the task runs in a pool process long after the worker
  command started), a script calling `django.setup()`, a one-shot container
  entrypoint and a recycled gunicorn worker. One hook covers all of them,
  registered from the place that knows a producer now exists.
- The outbox relay waits for the event's own report (`confirm()`, which is
  `flush()` unless a backend can wait for less) *before* marking a row
  `dispatched_at`, which is the whole point — see the outbox section below.
  After a row whose subscribers ran in its own process it asks for everything
  this process has queued: `unacknowledged(timeout)`, also `flush()` by default;
  NATS answers 0 without a round trip and `RoutingBus` sums its backends.
- **A drained queue is not a delivered message.** `flush()` returning 0 means
  every report is in, not that every report was good. A caller that marks a
  specific message as sent opens `with track_delivery() as report:` around
  publish + flush and reads `report.outcome(event_id)` → `delivered` /
  `failed` / `pending` / `untracked` (`stapel_core.bus.delivery`). An
  asynchronous backend registers each message with `expect_delivery(event_id)`
  and resolves it from its delivery callback; a synchronous one registers
  nothing (`untracked`: its `publish()` returning was the ack).
- **Kafka DLQ parking is confirmed.** The consumer commits a source offset
  only after the DLQ copy's delivery report came back clean. A copy that
  failed rewinds the partition to that offset (`seek`) and retries after a
  backoff without re-running the handler; nothing later on the partition is
  consumed or committed meanwhile. The retry may leave duplicate DLQ copies
  (dedupe on `event_id`); `bus_dlq_parking_outstanding{topic}` counts the
  offsets held.

Every backend must also call `stapel_core.bus.dlq.record_parked(topic, event)`
at the moment it gives up on an event (and with `reason="undecodable"` for a
message it could not deserialize). That increments `bus_dlq_total`, which is
the number a deployment alerts on — a non-zero rate is work being dropped. A
backend that parks an event without calling it leaves the deployment with a
DLQ nobody can see growing, which is how eight login codes were lost over two
and a half days while every container reported healthy.

A process that parks events usually serves no HTTP, so it has no
`/api/metrics/` for a scrape to reach. Set
`STAPEL_OBSERVABILITY["EXPORTER_PORT"]` and every long-lived worker the
framework starts — the consumer commands, `serve_functions`,
`dispatch_outbox`, `celery worker` and `celery beat` — opens a listener
serving the same exposition text; without it the counter increments where
nothing can read it. The table under
[Scraping a process that serves no HTTP](#scraping-a-process-that-serves-no-http)
says which process is wired where, and why `--pool=prefork` still needs
`PROMETHEUS_MULTIPROC_DIR`. `BaseBusConsumerCommand`
also declares the series at zero for its topics at startup, so an alert on
`rate(bus_dlq_total[15m])` has a subject before the first failure rather than
after it.

**A consumer with no assignment is not alive** (`bus/liveness.py`). On a
client host a Kafka consumer logged one `SESSTMOUT … revoking assignment and
rejoining group`, never rejoined, and then sat in its poll loop for 16 hours:
the container was `Up`, no healthcheck went red, the consumer group had ZERO
members and nothing was processed until a human restarted it. Three things
were wrong and all three are fixed:

- **The loop watches the assignment, not just the poll.** `ConsumerLiveness`
  tracks the last successful `poll()`, the last non-empty assignment, the
  current assignment size (from librdkafka's rebalance callbacks — `on_assign`
  / `on_revoke` / `on_lost` — cross-checked against `consumer.assignment()`)
  and the client's `error_cb` (fatal errors, `_ALL_BROKERS_DOWN`,
  `_MAX_POLL_EXCEEDED`). Those error classes never become a *message*, so a
  loop that only looks at messages cannot see them at all.
- **The rule.** An empty assignment (or no successful poll) for longer than
  `STAPEL_BUS_CONSUMER_STALL_SECONDS` (default 120, `0` disables) **while the
  brokers are reachable**, or a fatal client error, is logged CRITICAL with
  the facts and the process **exits 75**. Exiting is the mechanism: the
  supervisor (`restart: unless-stopped`, a k8s restart) hands the client a
  fresh process that joins the group cleanly. An in-process rejoin loop is
  exactly what silently failed, so there is none. Reachability is a real
  metadata request — if the brokers are gone, an empty assignment is the
  correct state of the world and restarting cannot help, so the exit is held
  back (and logged).
- **Not a stall:** a handler slower than the window. Handler time is credited
  back to both baselines, so a worker is never killed mid-message. A handler
  that outruns `max.poll.interval.ms` is a different condition with a
  different fix and is reported as itself.
- **The heartbeat means something now.** `touch_heartbeat()` refreshes the
  file **only while partitions are owned** — the old code touched it after
  every poll return, including the returns of a consumer that owned nothing,
  which is precisely why a file seconds old kept a dead container green for
  sixteen hours. Path: `STAPEL_BUS_CONSUMER_HEARTBEAT_PATH` (default
  `/tmp/stapel-bus-consumer-alive`; the older `KAFKA_CONSUMER_HEARTBEAT` is
  still honoured). The in-process watchdog thread that used to read this file
  is gone: a watchdog whose evidence the failing loop keeps writing cannot
  detect that loop failing.
- **The probe is a separate process.** `manage.py bus_consumer_alive
  --max-age 90` exits 0/1 on the heartbeat's age — for a Docker HEALTHCHECK
  (and it is what covers a handler that hangs forever, which the in-loop rule
  deliberately will not act on). Pick `--max-age` above the longest handler
  in the service.

```yaml
  actions-consumer:
    command: python manage.py consume_actions
    restart: unless-stopped          # the exit is only useful with this
    environment:
      STAPEL_BUS_CONSUMER_STALL_SECONDS: "120"
    healthcheck:
      test: ["CMD", "python", "manage.py", "bus_consumer_alive", "--max-age", "90"]
      interval: 30s
      timeout: 10s
      retries: 3
```

Metrics (on the same exporter as `bus_dlq_total`, declared at startup so an
alert has a subject before the first failure):
`stapel_bus_consumer_assignment_size`,
`stapel_bus_consumer_seconds_since_last_poll` (gauges, labelled by `group`)
and `stapel_bus_consumer_stall_exits_total` (counter). The alert worth having
is the one nobody had:

```yaml
- alert: BusConsumerHasNoAssignment
  expr: stapel_bus_consumer_assignment_size == 0
  for: 2m
  labels: {severity: critical}
  annotations:
    summary: "Consumer group {{ $labels.group }} owns no partitions"
    description: "It is a member of nothing and consumes nothing. The process
      exits itself after STAPEL_BUS_CONSUMER_STALL_SECONDS; if this alert
      persists, the restarts are not helping — look at the brokers."
```

**NATS needs the heartbeat, not the exit.** The Kafka client can be a group
member of nothing while looking busy; a JetStream pull consumer cannot. It
*asks* for messages over a connection it owns, so a broken connection
surfaces as an exception from `fetch` rather than as silence; nats-py
reconnects indefinitely and announces both halves
(`disconnected_cb`/`reconnected_cb`, logged); and a durable that disappeared
server-side makes `fetch` raise out of the loop, which already ends the
process non-zero. So `NatsJetStreamBus` gets the heartbeat (touched only
while `nc.is_connected`) and the gauges, and its stall window is `0`.

**NATS durables are reconciled on every boot.** A JetStream durable outlives
the process that made it, and `js.pull_subscribe(durable=…)` binds to an
existing consumer while discarding the `ConsumerConfig` it is handed — so
without this, a service that gained a topic kept its pre-deploy
`filter_subjects` server-side and went deaf on the new subject with no error
anywhere. `NatsJetStreamBus` therefore compares the live consumer against the
declared one before binding: mutable drift (`RECONCILABLE_FIELDS` — subjects,
`ack_wait`, `max_deliver`, …) is updated **in place**, which preserves the ack
floor, and is logged with the before/after subject sets; immutable drift
(`IMMUTABLE_FIELDS` — `ack_policy`, `replay_policy`, `deliver_subject`, …)
raises `ConsumerConfigConflict` at startup rather than running deaf. Start
position (`deliver_policy`, `opt_start_*`) and fields the backend never
declares are left alone. The match is verified against the server after setup,
so the log line naming the subjects is a fact, not an intention.

### Verification factors & policy — `STAPEL_VERIFICATION` (`verification/conf.py`)

| Key | Default | What it customizes |
|---|---|---|
| `DEFAULT_FACTORS` | `["otp_email", "totp", "passkey"]` | Factors offered when a view doesn't pass its own list |
| `DEFAULT_MAX_AGE` | `300` | Grant lifetime (s) when a view doesn't pass `max_age` |
| `CHALLENGE_TTL` | `600` | Challenge lifetime (s) |
| `MAX_ATTEMPTS` | `5` | Failed attempts before a challenge is invalidated |
| `EXTRA_FACTORS` | `[]` | Dotted paths of custom factor classes, applied at boot by `CommonDjangoConfig.ready()` |
| `DEFAULT_LEVEL` | `"strict"` | Level used when a view passes `level=None`: `strict` \| `default_on` \| `opt_in` |
| `POLICY_CACHE_TTL` | `60` | Cache TTL (s) for the resolved per-user policy |
| `GRANT_NAMESPACE` | `"stapel_verification"` | The **fleet-wide** cache key prefix challenges/grants/tokens are written under (0.45.0). A wire format between peers — change it only to run two fleets against one store, and then change it in EVERY peer (`stapel_core.verification.W001`, security-critical) |
| `GRANT_CACHE` | `"default"` | `CACHES` alias the shared connection is borrowed from (`stapel_core.verification.E001` when it names an alias that does not exist and there is no `default` — grants written nowhere means step-up is permanently refused) |

**Grants are fleet-shared state, not per-service** (0.45.0). Until 0.44.2
challenges, grants and verification tokens went through
`django.core.cache.cache`, which Django namespaces under the *deployment's*
`KEY_PREFIX` — a value every service in a split deployment sets differently on
purpose. A step-up completed in the auth service was therefore invisible to the
peer that demanded it (`auth:1:stapel:verification:grant:<uid>:sensitive`
versus `stapel_profiles:1:…`). Grants now use `stapel_core.core.fleet_cache`,
the same mechanism revocation has used since 0.39.0. The key is fleet-stable
because the identity is: `user.pk` is the UUID the JWT `user_id` claim carries,
and consumer-mode services materialise the local row under that same pk.

**Dropping a record is a reported fact, not a gesture** (0.46.0). Until 0.46.0
this module could create a challenge, read it and complete it, and had no
public way to *remove* one. A consumer testing the expired-challenge path had
to reach into the private `grants._cache()` — or compute the key itself against
`django.core.cache.cache`, which is what stapel-auth 0.28.0 did. Once 0.45.0
moved the store onto the fleet namespace that plain-cache delete computed a
different key, removed nothing, and was indistinguishable from a delete that
worked: the test's setup silently did nothing and its assertion "verified" an
emptiness that had never been created. The release died on it.

| Verb | Removes | Returns |
|---|---|---|
| `drop_challenge(challenge_id)` | the challenge | `DropReport` |
| `drop_verification_token(token)` | one stateless `X-Verification-Token` | `DropReport` |
| `revoke_grants(user_id, scopes)` | the user's grants for those scopes | `list[DropReport]`, one per scope, in order |

Each reads the key **this module** computes, deletes it, reads it **back**, and
reports one of three outcomes that must never be folded into one another
(`DropOutcome`): `DROPPED` (it was there, a read-back confirms it is gone),
`NOT_FOUND` (nothing was stored under that key — already spent, aged out, or
*the writer computed a different key*), `STILL_PRESENT` (the delete ran and the
record is still readable; never success). `DropReport` is falsy unless the
outcome is `DROPPED`, so `assert drop_challenge(cid)` is a real assertion — a
bare `str`-Enum would be truthy on every member, including the one the
primitive exists to expose. `NOT_FOUND` logs a warning and `STILL_PRESENT` an
error, both naming the namespace, so a caller who ignores the return value
still cannot obtain a quiet no-op.

These are deliberately operational primitives that tests also use, in the
ordinary public API rather than a `testing` sidecar: a step-up nobody
requested, an erasure, a session known to be compromised are the same removal
`record_failed_attempt` already performs when the attempt budget runs out. A
"for tests only" function operations would reach for anyway is better named
honestly than quarantined where the contract does not describe it — the
private version of this seam is exactly what cost a consumer a release.

**One vocabulary for every removal in the package** (`core/drop.py`, 0.47.0).
The 0.46.0 audit named six more calls of the same shape and left them; they are
fixed here, and `DropOutcome` / `DropReport` moved out of `verification.grants`
so they are not re-invented per module. The shape is *not* "the function
returned nothing": Django's `cache.delete` returns `False`, not `None` — **the
return was a truthful answer about a key the module never writes, which is no
evidence about the record the caller meant.** A truthful answer to the wrong
question is worse than silence, because it looks like information. Four of the
six said even less: `True` for "the call did not raise".

| Verb | Was | Now |
|---|---|---|
| `jwt.tombstone.lift_tombstone(uid)` | `True` if it did not raise | `DropReport` — the operator is restoring a **wrongly deleted user**; a `True` that lifted nothing left that person locked out fleet-wide with no signal |
| `jwt.authentication.unblacklist_user(uid)` | `True` if it did not raise | `DropReport` — the concern `blacklist_user` documented, finally carried to the delete path |
| `TokenBlacklist.remove_from_blacklist(jti)` | `True` if it did not raise | `DropReport` |
| `TokenBlacklist.clear_all()` | `True` if it did not raise | `DropReport`, measured with a **probe** (see below) |
| `OneTimeCodeStore.discard()` / `.unblock()` | `None`, and `discard` swallowed `StoreUnavailable` | `DropReport`, with `UNAVAILABLE` as its own outcome |
| `mandate.invalidate_mandate_cache(user_id)` | `None` | `DropReport`; the report names the per-service scope |
| `verification.policy.invalidate_policy_cache(user_id)` | `None` | `DropReport` (the namespace **move** is deferred — see below) |
| `workspaces.invalidate_membership_cache(ws, user)` | `None` | `DropReport` |

`DropOutcome` gained a fourth member, `UNAVAILABLE`: the store could not be
reached, so nothing is known about the record — not a removal, and not evidence
of absence either. All four are logged bar `DROPPED`.

**Where a verb genuinely cannot read back, it says so.** `clear_all()` empties
a whole connection and nothing enumerates what was there, so `True` for "did not
raise" was the most comforting of the six lies. It now measures the one thing
that *is* measurable — that `clear()` reached the namespace this library writes
— by writing a probe first and reading it back after, and it documents that it
does **not** claim only revocation keys were removed.

**Two of these caches are deliberately service-local, and say so in the
report.** `OneTimeCodeStore` stays on `django.core.cache.cache` because the
issue and the check of a one-time code happen in one service; sharing it would
publish a bearer credential to every peer and make the attempt budget, block
and send-window shared state. The mandate cache stays local because the
*invalidation* is the fleet-wide part — each peer drops its own copy from the
same broadcast. Their reports carry `namespace="service-local:<KEY_PREFIX>"`,
so a `DROPPED` is visibly a measurement about this process only.

**Deferred, deliberately: the policy cache's namespace.**
`verification.policy` is the last part of `stapel_core.verification` still on
`django.core.cache.cache`, so invalidating a policy in auth does not invalidate
it in the peer that enforces it and the peer serves the stale answer for
`POLICY_CACHE_TTL`. Moving it is a wire format between peers, exactly as
`GRANT_NAMESPACE` was, so it gets its own release rather than riding an
additive one. What 0.47.0 fixes is that the reach is now visible in the return
value instead of invisible in a `None`.

`revoke_grants` does **not** reach a minted verification token: `TOKEN_KEY` is
keyed by the token itself, so it cannot be enumerated from a user id and a
holder still satisfies `has_grant(user, scope, token=...)` for the token's full
`max_age`. Use `drop_verification_token` when you hold the value; when you do
not, its lifetime is the only bound.

Custom factors: subclass `VerificationFactor` (define `id`, implement
`verify`, optionally `available_for` / `initiate`) and call
`register_factor(instance_or_dotted_path)` from an `AppConfig.ready()`, or
list the dotted path in `EXTRA_FACTORS` — **declaring it is enough**:
`stapel_core.django.apps.CommonDjangoConfig.ready()` calls
`load_configured_factors()` at boot (0.16.1; before that the loader had no
caller anywhere in the framework and the setting was inert). Entries are
registered *pinned*: a factor id the host claims in `EXTRA_FACTORS` beats any
library registration of the same id whatever the `INSTALLED_APPS` order is, so
overriding e.g. stapel-auth's `otp_phone` no longer depends on where the
host's app sits in the list. A dotted path that cannot be imported (or is not
a valid factor) raises `ImproperlyConfigured` at boot.
`@requires_verification(scope=...,
factors=..., max_age=..., level=...)` protects any DRF view method; the
per-user policy for `default_on` / `opt_in` levels is owned by the auth
service and resolved via the `auth.verification.policy` comm Function —
overriding policy storage means providing that Function, not patching core.

### Flows (`flows/registry.py`)

`Flow(flow_id, title=..., description=..., actors=...)` +
`@flow_step(flow, order=..., note=...)` on view methods; non-HTTP steps via
`Flow.action/.function/.task/.human`. `autodiscover_flows()` imports
`<app>.flows` from every installed app — a host project adds flows by
creating a `flows.py`, no registration wiring needed. `manage.py
generate_flow_docs --out docs/flows` renders markdown + `flows.json`;
`manage.py check_flows [--allow SUBSTRING]` is the CI completeness gate.

### Flow SA-document renderer (`flows/docs.py`, flow-system.md §4)

`STAPEL_FLOWS["FLOW_DOC_RENDERER"]` (dotted path; default
`DefaultFlowDocRenderer`) turns a `Flow` into a markdown SA-document: a
GitHub-native `mermaid` step diagram, the numbered steps, and an
**Endpoints** table with request/response serializers and the step-up
verification contract (`scope` + factors). Point the seam at your own class
to swap the whole look — no fork. Protocol: `render_flow(flow, index, texts,
language)` / `render_index(flows, index, texts, language)`.

The renderer's own scaffolding (headings, table columns, "User action") is
localized by the `language` argument (`en`/`ru` built in; unknown → English)
while the content resolves from i18n keys — so a module shipping only en/ru
catalogs still renders any language with English chrome around translated
content.

`manage.py generate_project_docs --out docs/flows [--llm]` writes one
**byte-stable tree per `STAPEL_FLOWS["DOC_LANGUAGES"]`** language (`["en",
"ru"]` by default) from the single language-agnostic `flows.json`:
`docs/flows/{flows.json, README.md, en/…, ru/…}`, the root README links each
tree. The determinism is the point — regenerate + `git diff --exit-code` is
the release-gate drift check (library-standard §4); a no-op regen is a no-op
diff. The module README tags both trees, e.g.
`[Flows (EN)](docs/flows/en/README.md) · [Флоу (RU)](docs/flows/ru/README.md)`.

### Flow Gherkin projection (`flows/gherkin.py`, flow-system.md §3)

The flow is the source, the `.feature` is a projection. `manage.py
generate_flow_features --out features [--languages en,ru] [--llm]` writes
one **self-consistent bundle per project language**: `<flow_id>.feature`
(localized Gherkin — positional Given/When/Then over the resolved step
notes, `# language:` header + localized keywords for non-en) plus
`steps/flows.steps.ts` + `steps/fixtures.ts`, a **playwright-bdd** step
library. HTTP steps drive the codegen typed client (`@stapel/core`
`createStapelClient`); human/UI steps are honest `TODO(testid)` stubs
(no testid plan on the flow model yet — system-design §7.20); comm-effect
steps are pending side-effect assertions. Byte-stable — the same
regenerate-and-diff drift gate as the SA-doc trees.

Programmatic surface: `render_feature` / `render_step_defs` /
`render_fixtures` / `write_language_bundle`, and `load_flows_json` — rebuild
`(flows, endpoint index)` from a committed `flows.json` to generate without
booting the producing Django instance (never touches the registry). The
committed reference (3 stapel-auth flows, en+ru) lives in
`docs/examples/auth-flow-features/` gated by
`tests/test_flow_feature_reference.py`.

### Flow i18n (`flows/i18n.py`, flow-system.md §2)

Flow texts are i18n keys, not literals: each flow/step derives an implicit
key (`flow.<id>.title` / `flow.<id>.description` /
`flow.<id>.step.<order>.note`; explicit `title_key`/`description_key`/
`note_key` parameters override) while the in-code literal stays the
canonical English source text and the render fallback — literal-only flows
work unchanged. `flows.json` carries keys + literals + API bindings and is
language-agnostic.

Rendering in language X (`resolve_flow_texts(flows, lang)`, or `manage.py
generate_flow_docs --lang X [--llm]`) resolves each key through:

1. committed per-app catalogs `<app>/translations/flows.<lang>.json`
   (merged over INSTALLED_APPS, later apps win — modules ship en/ru,
   reviewed as code; stapel-auth is the reference);
2. the `translate.resolve` comm Function (host-project values, best-effort,
   fills only keys the catalogs do not cover);
3. the **`STAPEL_FLOWS["DOC_TRANSLATOR"]` seam** (opt-in via `--llm` /
   `llm=True`) — dotted path; the default `CommDocTranslator` calls the
   `llm.translate` comm Function *by name* (core never imports the agent
   package). Output goes through a content-hash cache file (commit it):
   regeneration without source changes = zero LLM calls, zero diff — the
   same byte-stable discipline as `dump_translations`;
4. the source literal.

`STAPEL_FLOWS["DOC_SOURCE_LANGUAGE"]` (default `"en"`) declares the literal
language passed to the translator. A custom translator is any class with
`translate(entries: dict[key, source_text], source_language,
target_language) -> dict[key, text]`.

### i18n catalogs — domains, provenance, gate (`i18n/`, `STAPEL_I18N`)

`stapel_core.i18n` generalizes the flow-i18n contour to arbitrary content
**domains** (i18n-shipping.md). A domain `D` (`"flows"`, `"errors"`, …) ships
per-app catalogs `<app>/translations/D.<lang>.json` — flat `{key: text}` —
discovered over INSTALLED_APPS and merged **later-wins** (the host app, last,
overrides module texts without a fork; the same merge-over-builtins semantics
as every other registry). `flows.i18n` is the `"flows"` domain over this
(`CommDocTranslator`, `DocTranslationCache` live in `stapel_core.i18n`).
`docs/errors.json` stays language-agnostic (en canon); localized error
texts live in `translations/errors.<lang>.json`, gen-errors reads them per
locale.

Catalogs are discovered from three kinds of root, lowest precedence first
(`catalog_search_dirs()`): the package directory of every **registered error
owner** (`error_owners()`, resolved with `importlib.util.find_spec`), every
installed app's package directory in INSTALLED_APPS order, then
`STAPEL_I18N["EXTRA_CATALOG_DIRS"]`. The first kind is what makes a library
installed only as a client work: its `.client` import registers its codes by
side effect, so they are in the canon, and the `translations/` its wheel ships
are now read from the same place — without the host naming the package in
`EXTRA_CATALOG_DIRS`. A root reached twice keeps its latest position, so
INSTALLED_APPS and extra-dir precedence is exactly what it was and the host
still overrides every library. An owner with no package directory (a bare
module, a namespace package, an unimportable name) is skipped and named in the
listing `resolve_catalog_dir()` prints when it refuses a directory
(`error_owner_roots()` exposes the same map). `owner_of_dir()` /
`owner_languages()` / `owner_catalog()` resolve ownership over the same roots,
so the pairing gate and the loader agree on what a client-only library ships.

Localized texts are a **static, reviewed-as-code artifact**, generated
write-time:

- `manage.py translate_catalogs --domain errors --lang ru [--seed FILE] [--llm]
  [--app LABEL | --out DIR] [--approve KEY… | --approve-all]` materializes
  `<out>/errors.ru.json` (byte-stable) + a `.state.json` **provenance sidecar**
  keyed `<domain>.<lang>` → `{key: {hash: h(source_en), origin}}`. Per key: keep
  (source hash still matches) → seed from a curated corpus
  (`origin: seed:<label>`) → the `STAPEL_I18N["TRANSLATOR"]` seam (`--llm`,
  content-hash cached, `origin: llm`) → left missing (fails the gate).
  `--approve` flips keys to `origin: human` without retranslating. Editing the
  en canon auto-staleness-marks exactly that one key (the hash no longer
  matches).
- **Provenance says where a value came from; only `human` means reviewed.**
  `llm` (machine), `seed:<label>` (curated corpus — cheap, still machine-made)
  and `imported` (already in the catalog, authorship unknown) are all
  UNREVIEWED, and `--approve` is the only thing that clears the counter.
  Seeding is meant to be the obvious path, so it must never double as review.
  Two predicates, two questions: `is_reviewed(origin)` (did a human sign off →
  the gate's W-counter) and `is_curated(origin)` (was it placed deliberately →
  never silently re-derived, so a stale seed stays put and is reported stale).
- **The output directory is resolved against the loader, not the shell.**
  Catalogs are found by walking the *package* directories of INSTALLED_APPS, so
  a relative `--out` against a service root wrote a file nothing would ever
  read. The default is now the app package the command runs from; `--app LABEL`
  names one; an explicit `--out` that is not `<app package>/translations` (or an
  `EXTRA_CATALOG_DIRS` root) is refused, naming the places the loader looks.
  `resolve_catalog_dir()` and `load_app_catalogs()` share `catalog_search_dirs()`
  so writable and readable cannot drift apart.
- The **first ru is not machine-translated**: `stapel-i18n-seed` (stapel-tools)
  exports the already-curated stapel-translate builtin fixtures (155 `error.*`
  × ru) into a seed the command applies — requirement "clients don't spend
  tokens" is met by copying, not re-running an LLM.
- `manage.py check_translation_catalogs --domain errors` is the CI gate
  (module pytest wraps `check_translation_catalogs(...)`, like `check_flows`):
  **E** on a missing key, a stale one (en changed, translation didn't), a
  `{param}` mismatch vs the canon, or a non-byte-stable file; **W** counts
  unreviewed values — everything no human approved (`llm`, `seed:<label>`,
  `imported`, unknown) — with `--strict` making them fatal, after the first
  review pass. It resolves `--out`/`--app` the same way `translate_catalogs`
  does: gating a directory the loader cannot read is as useless as writing one.
- `manage.py generate_error_docs [--lang ru]` writes the human-readable
  `docs/errors.<lang>.md` reference (i18n-shipping.md §4); README links both
  languages (lint rule `R100` in `stapel_tools.lint`).

**Core ships its own catalogs, and a module translates only what it owns.**
`django/translations/errors.{ru,es}.json` (the `stapel_core.django` app
package — what `CommonDjangoConfig.path` is, so the loader already walks it)
carries the 41 cross-cutting keys core registers: `COMMON_ERRORS`, the
verification step-up keys, the captcha/network keys. Before it existed the
canon `check_translation_catalogs` demanded was the **whole** in-process
registry, so every module that localized its own errors had to re-translate
core's 41 to go green: five libraries × two languages = 410 byte-identical
duplicated entries, none of them an intentional reword, every one of them a
future stale shadow of a text core owns.

So keys carry an **owner** and the canon is scoped by it:

- `register_service_errors(errors, remediation=None, owner=None)` records who
  answers for a key. `owner` defaults to the caller's top-level package and is
  recorded only for a key nobody owns yet — **first registrant wins**, so
  re-registering somebody else's key still overrides its en text (the §3
  fork-free seam is untouched) without taking over its catalog duty. Core
  passes `owner="stapel_core"` explicitly where import order would otherwise
  decide. `error_owners()` / `error_owner(code)` read it back.
- An **unclaimed reword** — re-registering another owner's key with a
  different en — leaves the owner's translations behind the en this instance
  serves. It is recorded (`error_text_overrides()`) and
  `check_registry_catalog_pairing` (run by `generate_error_keys`) reports
  **E `stale`** wherever the owner's `.state.json` hash differs from the
  instance's en. Move the wording to the owner, or claim the key (`owner=`) and
  translate it. A `remediation`/`param_types` declaration for someone else's
  key needs no copy of its text (since 0.99.0).
- The **loader does not change**: `load_app_catalogs` stays a flat later-wins
  merge over `catalog_search_dirs()`, so precedence is still position — a
  client-only owner's catalog, core's catalog, then a module's declared
  override, then the host app last. Ownership is enforced at write and gate
  time, never inside the merge.
- `check_translation_catalogs` requires only the **owned** keys and raises
  **E `foreign`** for a catalog entry belonging to another package that
  already ships that language — with the gap-filling carve-out: covering a key
  its owner does *not* translate in that language (a host generating Turkish
  for the whole fleet) is legal and silent until the owner ships it.
- A deliberate reword says so: `translate_catalogs --declare-override KEY…`
  writes `override: <owner>` into the `.state.json` row. The catalog file
  stays a flat `{key: text}` map — the runtime merge, `gen-errors.mjs` and
  human readers all depend on that, so the declaration lives in the sidecar
  that is already tooling-only and already per-key. A declaration that repeats
  the owner's text verbatim is **W `vacuous_override`**.
- `translate_catalogs` will not emit a key the target package does not own, so
  the command that manufactured the 410 duplicates cannot manufacture more.
- **The reader follows ownership too.** `generate_error_docs --translations
  <dir>` reads one module's catalog directory, and a module's reference covers
  the whole registry — so the moment a module stopped duplicating core's keys,
  those 41 rows fell back to `_(en)_` and the Russian reference silently became
  English. `module_catalog(domain, lang, dir)` is the read seam that closes it:
  the module's own text wins (that is what a declared override is), a key it
  does not own is read from `owner_catalog()`, and a key it *does* own is never
  back-filled — an owner's own gap must stay the coverage error it is. Pruning
  is therefore byte-neutral for `docs/errors.<lang>.md`, which is what makes
  the sweep safe to run across the fleet.

**The two halves of the contract are gated against each other.** The registry
export (`docs/errors.json`, instance-scoped: every code the deployment can
emit, like schema.json) and the catalogs (ownership-scoped) are produced by
different commands; the seam between them is where translated keys used to
ship unreachable (gdpr) or registries declared codes no catalog carried:

- every `errors.json` entry carries **`owner`** (`build_error_registry`) — the
  package whose catalogs hold its translations, so a consumer pairs the two
  without knowing the mount graph;
- `generate_error_keys` runs `check_registry_catalog_pairing(entries)` before
  writing: **E `untranslated`** (an owner ships the language but not the
  declared code — emission refuses), **W `unshipped`** (an owner with declared
  codes ships no catalogs in an otherwise translated instance);
- `check_translation_catalogs` checks the reverse: **E `no_registry_export`**
  (catalogs for owned keys and no export at all) and **E `unexported`** (a
  translated owned key the export does not declare). Injectable via
  `export_resolver=` for unit tests;
- **where the export lives follows what the package is**
  (`DOMAIN_EXPORTS["errors"]`). A distributable carries it in its wheel, at
  `<top-level package>/docs/errors.json` — the only place a consumer who
  installed it can look. A project's own app (a monolith's `accounts`,
  `rooms`, …) is not a wheel and has no `docs/` to put anything in, so its
  codes are declared by the project's export: `<BASE_DIR>/docs/errors.json`, or
  `STAPEL_I18N["REGISTRY_EXPORT"]`. Two conditions keep that from becoming a
  way out of the gate — the package must have no installed distribution
  (something that ships as a wheel must carry its own export; a project export
  never stands in for it) and must live inside the project root — and the
  project export answers for a code only where it attributes it to that app,
  so it cannot vouch for a neighbour's keys;
- core ships its own export (`docs/errors.json`, 41 keys), drift-gated by
  `tests/test_error_registry_artifact.py`.

`STAPEL_I18N` (`i18n/conf.py`): `LOCALES` (default `["en","ru"]`) — the single
"project languages" knob; `STAPEL_FLOWS["DOC_LANGUAGES"]` delegates to it
(`project_languages()`) unless a host sets it explicitly (doc languages may
differ from product languages). `EXTRA_CATALOG_DIRS` adds catalog roots outside
the apps. `TRANSLATOR` / `SOURCE_LANGUAGE` are the domain-agnostic
machine-translation seam (the `llm.translate` comm Function by name, default).
`REGISTRY_EXPORT` names the project's own registry export when it is not at the
`<BASE_DIR>/docs/errors.json` default (env-closed — it decides which file the
pairing gate accepts). `UNDECLARED_OVERRIDES` (`"error"` default, `"warn"`) is
the one policy switch:
the escape hatch for a host onboarding a legacy catalog it did not write.
Fleet libraries run the default.

### Anchor pagination — tie-safe keyset (`django/api/pagination.py`)

`AnchorPagination` serves `{items, next_anchor, prev_anchor, has_next,
has_prev, count}` with `anchor`, `limit`, `direction` (`next`/`prev`/`center`).
Class attributes a subclass sets:

| Attribute | Default | Meaning |
|---|---|---|
| `anchor_field` / `ordering` | `id` / `-id` | The keyset column and display direction |
| `tie_safe` | `False` (base), `True` on `CreatedAtAnchorPagination` and `UpdatedAtAnchorPagination` | Key on `(anchor_field, tiebreak_field)`, so rows sharing an anchor value are each served exactly once |
| `tiebreak_field` | `pk` | Unique column that orders rows within one anchor value |
| `anchor_separator` | `~` | Joins the two parts of a tie-safe anchor |
| `anchor_type` | `None` (string or integer) | What the schema declares the anchor as |

- **Wire format.** A tie-safe paginator emits `<value>~<tiebreak>` (e.g.
  `2026-01-01T10:00:00+00:00~42`); clients treat anchors as opaque and echo
  them back. A single-value anchor (`<value>`, the format every paginator
  emitted before) is still accepted and pages strictly past that value as
  before.
- **Schema:** a tie-safe paginator declares both anchors as an opaque
  `string` and says so in the `anchor` parameter's description; `tie_safe`
  wins over `anchor_type`.
- **Leave `tie_safe` off when the anchor column is unique** (an id, a gapless
  sequence): the plain value already identifies one row, and the anchor keeps
  its raw type (an integer stays an integer).
- **A view with its own envelope** reads the page state through the public
  API after `paginate_queryset`: `has_next`/`has_prev` (properties),
  `next_anchor()`/`prev_anchor()`, or `page_state()` (an `AnchorPageState`
  with all four). They return exactly what `get_paginated_response` sends;
  before a page exists both flags are `False` and both anchors `None`. Do not
  read `_has_next` or call `_anchor_of` from a host; a subclass that sets
  `_has_next`/`_has_prev`/`_items` itself is read correctly by the public API.
  `page_items` (property) is the page just served, in display order, as a copy
  (`[]` before a page exists); read it instead of `_items`.
- **Malformed anchors are a 400** on the `anchor` field (DRF `ValidationError`,
  rendered by the error envelope as `error.400.field.invalid`): each part is
  converted by its model field before the query runs. A field the model does
  not declare (an annotation) passes the raw value through.
- Not covered: `eventstore.anchor.anchor_page` (a stream, not a queryset) keeps
  its single-timestamp anchor; subclasses that override `paginate_queryset`
  wholesale keep their own keyset.

### Serializer seam & thin views (`django/api/views.py`)

The layered stance (system-design §8.1) asks a view to be *thin*: validate with
a serializer, hand a DTO to the service layer, render through a serializer,
return `StapelResponse`. Nothing in that shape is module-specific — and yet
twenty-three stapel modules hand-wrote the same `SerializerSeamMixin` — twenty-four
definitions counting the stapel-tools library template — because the
core did not ship one (`docs/reference/module-extension-gaps.md`, client-gap
item 2). 0.37.0 ships it once.

```python
from stapel_core.django.api.views import SerializerSeamMixin, StapelAPIView

class CheckoutView(StapelAPIView):
    request_serializer_class = CheckoutRequestSerializer
    response_serializer_class = CheckoutResponseSerializer

    def post(self, request):
        data = self.validated_request_data(request)
        url, sid = services.create_checkout_session(**data)
        return self.serialized_response(CheckoutResponse(url, sid))
```

**`SerializerSeamMixin`** — `request_serializer_class` /
`response_serializer_class` class attributes, read only through
`get_request_serializer_class()` / `get_response_serializer_class()`. A host
swaps a direction by subclassing and setting the attribute, or overrides the
getter for a per-request decision; it never copies an HTTP method body and
never forks the library. `None` on either side is a *value*, not an error — it
says "this direction carries no serialized payload" (raw `request.FILES`, a
204). Views with several serializers per direction keep the suffix and add a
purpose prefix: `list_response_serializer_class` +
`get_list_response_serializer_class()`.

**`StapelAPIView`** — `APIView` + the seam + the two moves the hand-written
bodies were already making, three hundred call sites over:
`validated_request_data(request, partial=False)` (raises DRF 400 on invalid
input, `ImproperlyConfigured` when the view declares no request serializer —
a view bug is not a client error) and `serialized_response(payload,
status=200, many=False)` (renders through the response seam; passes the
payload through untouched when the seam is `None`). Neither helper is
mandatory — a branchy body keeps calling the getters directly.

**What it deliberately does not do:** it never defines DRF's own
`get_serializer_class()`. `GenericAPIView` and every `ViewSet` already define
that method, and shadowing it from a mixin placed first in the MRO would
silently disable per-action serializer selection. ViewSet-based modules
(stapel-listings) keep their own per-action seam.

#### Migration recipe for a consumer library

Per-lib, one release each — do not batch across libraries:

1. `from stapel_core.django.api.views import SerializerSeamMixin` (add
   `StapelAPIView` if you also want the two helpers).
2. Delete the local `class SerializerSeamMixin` / `SerializerSeamsMixin`
   definition. Nothing else changes: the class attributes and getter names are
   identical, so every `class FooView(SerializerSeamMixin, APIView)` and every
   `self.get_response_serializer_class()` call site stays as written.
3. Modules that named it `SerializerSeamsMixin` (plural — stapel-profiles,
   stapel-workspaces) import under the old name rather than touching every
   view header: `from stapel_core.django.api.views import SerializerSeamMixin
   as SerializerSeamsMixin`.
4. Modules that folded the seam into a base view (stapel-gdpr's `GDPRAPIView`)
   keep the base view and re-base it: `class GDPRAPIView(StapelAPIView)`.
5. Floor-bump the `stapel-core` pin to `>=0.37.0` in `pyproject.toml`, run the
   suite, release the library (minor — the deletion is not a behaviour change,
   but the dependency floor moved).
6. `stapel-tools`' library template (`_library_templates.py`) emits the copy
   into every *new* library — fix the template in the same sweep, or new
   libraries keep being born with the duplicate.

Three copies are **deliberate divergences and stay local** — do not "unify" them:

- **stapel-auth** (`utils.py:44`) — a `__getattr__` that *synthesizes*
  `get_<purpose>_serializer_class()` for any `*_serializer_class` attribute a
  view declares, so a view with a dozen serializers writes no getters at all.
  A different mechanism, not a drifted copy; the canonical mixin stays explicit
  (two named attributes, two named getters — greppable, typeable, and it does
  not swallow attribute errors). If the fleet wants the dynamic form, it comes
  upstream as its own opt-in mixin, not by folding it into this one.
- **stapel-listings** (`views.py:80`) — a ViewSet module. Its mixin defines
  `get_serializer_class()` (DRF's own hook) as a fallback, and
  `ListingViewSet` overrides it for per-action selection. Different seam,
  different method, on purpose.
- **stapel-mailtrap** (`views.py:30`) — response direction only. Adopting the
  canonical mixin is safe (it merely adds an unused `request_serializer_class
  = None`), but the narrowing was intentional; migrate it only when the module
  grows a request-validating endpoint.

### Error registry (`django/api/errors.py`)

`register_service_errors({key: template}, remediation={key: hint},
param_types={key: {param: type}})` adds
service-specific error keys to the global registry used by
`StapelErrorResponse(status, key, params)`. Raise
`StapelValidationError(key, params)` from serializers or
`StapelServiceError(status, key, params)` from services — both are converted
by `stapel_exception_handler` (wired as DRF's `EXCEPTION_HANDLER` in the
common settings). Subclass `ErrorKeysView` and override
`get_service_errors()` to serve a service's key dictionary.

**Declared params** (since 0.99.0). `errors.json` lists a code's `params` from
its en template; a template names what the sentence prints, not everything the
answer carries. `param_types={code: {name: "integer"|"number"|"string"|"boolean"}}`
adds the names the template leaves out to `params` and emits
`"param_types"` on the entry (absent when nothing is declared, so other
entries stay byte-identical) — the field a generated client (stapel-kmp
codegen) types the params by. Core declares the three params of
`error_429_rate_limit` (`RETRY_PARAM_TYPES`); `error_param_types()` reads the
declarations back.

**Every DRF error carries the envelope, including the ones no view raises**
(since 0.61.0). `NotAuthenticated`/`AuthenticationFailed` (authenticators),
`PermissionDenied` (permission classes), `Http404`, `MethodNotAllowed`/
`NotAcceptable`/`UnsupportedMediaType` (dispatch) and `Throttled` are answered
with the same `{localizable_error, error, params, error_language}` body as
everything else — DRF's own handler still decides status, headers and
rollback, and only the body is re-dressed, so `WWW-Authenticate` on a 401 and
`Retry-After` on a 429 survive intact and DRF's 401-vs-403 verdict is taken
from the response, not from the exception class. The original DRF detail rides
on as `params.detail`; a `Throttled`'s wait also lands in `params.retry_after`.
The key comes from the exception's `default_code` when that names a registered
key (this is how `MandateUnavailable`'s `error.503.mandate_unavailable` is
reached, and how a host's own `APIException` subclass opts in), otherwise from
the status via `_DRF_STATUS_ERROR_KEYS` (400–500, all `COMMON_ERRORS` keys). A
status with neither keeps DRF's bare shape — raise `StapelServiceError` to get
an enveloped error on an arbitrary status. A host that wrapped
`stapel_exception_handler` to dress auth failures itself can delete the
wrapper.

The optional `remediation` map declares a machine-readable "what to do" hint
per key from the finite `REMEDIATION_VOCAB` (`retry`, `wait_and_retry`,
`reauthenticate`, `verify`, `fix_input`, `contact_support`, `bug`); undeclared
keys fall back to a status+name heuristic. `generate_error_keys --out
docs/errors.json` emits the backend codegen artifact — a byte-stable JSON array
of `{code, status, params, remediation, en}` (the companion of
`schema.json`/`flows.json`) that the frontend error bundle is generated from.
Commit it and gate drift with a regenerate-and-diff test (see stapel-auth's
`tests/test_error_keys.py`).

**Override semantics — the registry is `dict.update`, last-wins (a contract,
not an accident).** A host app's `errors` module (autodiscovered *after* the
framework modules) may re-word any shipped en text by registering the same key
— `register_service_errors({"error.423.locked": "…"})` — and both the artifact
and the raise-time render take the host value, no fork. This is the en tier of
the fork-free override seam (i18n-shipping.md §3); it is pinned by
`tests/test_error_i18n_contract.py` so it is never "fixed" into a duplicate
check. A localized override lives in a catalog instead (see i18n below); either
kind MUST preserve the canon `{placeholders}` — the gate enforces it.

### What language is `error` in? — `STAPEL_CORE["ERROR_REGISTRY_LANGUAGE"]`

Every envelope carries `error_language` next to `error`, and it is not
decoration: `@stapel/core` 0.26.1 compares it to the UI locale with `===` and
prints `error` to the user verbatim on a match. The label is the trigger, so a
wrong one is a user-visible defect.

Until 0.62.0 the field defaulted, at dataclass construction, to the request's
**active Django locale**. That is right for exactly one tier — the DRF /
Django-`ValidationError` fallback, whose message is `str(detail)` over
`gettext_lazy` strings that really are rendered per request. It is wrong for
the tier used most: a registry template is a plain Python string that nothing
translates, so on a service running `ru` an English sentence went out labelled
`"error_language": "ru"` (measured on a client stand, 2026-09-09:
`{"localizable_error": "error.404.not_found", "error": "Not found.",
"error_language": "ru"}`). A fleet whose services all answer `en-us` never saw
it; the first deployment to set a locale would have seen it everywhere at once.

Since 0.62.0 the label is **derived where the string is produced**, and
`StapelError.error_language` has no request-derived default at all — a
construction site that says nothing says `""` ("unknown"), which drives the
client back to translating `localizable_error` + `params`.

* registry-sourced (`StapelErrorResponse`, every `error_4xx_*` helper, the
  `ApiErrorPagesMiddleware` envelope and DRF-refusal tier 4) →
  `registry_language(code)`;
* the two `ValidationError` tiers → the active locale, as before.

`registry_language` answers per key. Core's own `COMMON_ERRORS` declare
`"en"` — a fact about strings in this repo, and the same one `errors.json`
already states by naming the template field `en`. A host says so for its own:

```python
register_service_errors({"error.400.po_russki": "Неверный запрос"}, language="ru")
```

**The fork, and it is one line.** What an *undeclared* template is labelled is
`STAPEL_CORE["ERROR_REGISTRY_LANGUAGE"]`:

| value | shape | cost |
|---|---|---|
| unset (`None`, default) | per key: the declared language, `""` where nobody declared | none — it never states anything untrue, but a host that registers templates without declaring gets no verbatim fallback |
| `""` | fail closed everywhere, declarations and core's keys included; no client ever prints a registry sentence | loses the verbatim fallback even where the label would have been correct |
| `"en"` (or any tag) | assume undeclared templates are written in that language; declarations still win | a host that registers another language without declaring it is mislabelled again |

`error_languages()` is the inventory: the codes missing from it are exactly
the ones whose `error` no client will print.

### JSON error pages for API prefixes — `STAPEL_CORE` (`django/api/error_pages.py`)

`ApiErrorPagesMiddleware` answers an unknown path or wrong method under a
configured API prefix with the same `StapelErrorResponse` envelope a DRF view
returns, instead of Django's HTML `page_not_found`/`HttpResponseNotAllowed`
pages — the gap `stapel_exception_handler` above cannot close, since it only
runs for a 404/405 raised *inside* a DRF view, not an unmatched URL or a
plain (non-DRF) view's method mismatch. It rewrites the final response only
when the status is 404/405, the path matches `STAPEL_CORE["API_PREFIXES"]`
(default `["/api/"]`, substring match against the full request path — every
fleet service already mounts its REST surface at `.../api/...`), and the
response is not already JSON — a DRF-rendered error and any non-API path are
left untouched. Ships inside `COMMON_MIDDLEWARE`, so a service on the shared
settings preset needs no change; a hand-assembled `MIDDLEWARE` list that
mounts API urls but drops the middleware gets `stapel_core.error_pages.W001`
(`django/error_pages_checks.py`) instead of silent HTML on its API surface.

### The envelope's own wiring is checked — `stapel_error_envelope` (`django/exception_handler_checks.py`)

Every one of the twelve refusals above reaches the envelope through one seam,
`REST_FRAMEWORK["EXCEPTION_HANDLER"]`, and until 0.62.0 nothing verified that
a deployment's **effective** setting still carried it. A project that writes
its own `REST_FRAMEWORK` dict — the ordinary thing to do the moment it wants
one different renderer — drops the key, DRF falls back to its own
`exception_handler`, and every refusal of every installed module answers
outside the envelope. Nothing raises and nothing logs; the symptom is a
frontend error path that cannot translate a 401. Found for real while adopting
0.61.0: a library's own test settings had exactly this hole, so its suite could
assert an envelope only where a view had hand-built one.

| id | level | meaning |
|---|---|---|
| `stapel_core.error_envelope.E001` | Error | `EXCEPTION_HANDLER` does not resolve to a callable — DRF imports it lazily, so this is not a boot failure but a 500 raised inside exception handling on the first refused request |
| `stapel_core.error_envelope.W001` | Warning | the effective handler is neither core's nor anything that reaches it — refusals answer DRF's bare `{"detail": …}` instead of the fleet envelope |

W-level matches `stapel_core.error_pages.W001`, which reports the other half of
the same symptom: the deployment serves, and what degrades is the *shape* of
refusal bodies. It reads `rest_framework.settings.api_settings`, never
`settings.REST_FRAMEWORK` and never core's own preset — an absent key resolves
there to DRF's default, which is the degradation being reported.

**A wrapper that delegates is not a finding, and a name is never the
evidence.** A host may wrap the handler (add a header, log the refusal,
convert one of its own exception types first) and such a wrapper must pass.
The configured callable is imported and inspected, in four widening steps:
identity with `stapel_exception_handler`; unwrapping (`functools.wraps`,
`functools.partial`, a bound method, a callable object's `__call__`);
reference by identity, via `inspect.getclosurevars` — the globals and closure
cells the code actually reads, module values looked through by `co_names`, and
functions found this way followed one level further; and, for an import
deferred into the function body where identity is not available without
running it, evidence in the code object — the exact dotted path in `co_consts`
(`import_string`), or the handler's `__name__` in `co_names` **together with**
a reference to the module that defines it. Both halves are required; the
symbol name alone is never enough.

What that cannot see is a wrapper that *computes* its delegate from a
registry or a setting. Those declare themselves in one greppable attribute —
`my_handler.stapel_delegates_to_exception_handler = True` — the same bargain
`stapel_anonymous_access` strikes in `stapel_core.adoption`: a claim its author
makes, not a fact the check verifies.

The complementary rule, for the other way this closure fails silently, lives
outside the process: `stapel-lint`'s **R012** reports a view that overrides
`handle_exception` and branches on a `rest_framework.exceptions` type, i.e.
intercepts a refusal this handler owns (stapel-cdn 0.20.0 was exactly that —
its describe view converted `Throttled` itself and answered a wait one second
off the `Retry-After` on the same response). Converting a module's **own**
exception type there stays legitimate and is not reported.

### A `REST_FRAMEWORK` key must actually be in force — `stapel_drf_settings` (`django/drf_rebind.py`)

DRF reads its policy defaults **in its class bodies**, once, at import time:

```python
class APIView(View):
    renderer_classes = api_settings.DEFAULT_RENDERER_CLASSES
    ...
    metadata_class = api_settings.DEFAULT_METADATA_CLASS
```

The trap is a settings module that imports DRF, itself or through a library,
**above** its own `REST_FRAMEWORK = {...}`. Importing `stapel_core.django` or
its settings helpers does not import DRF. At that moment Django is reading a half-built
`Settings` object (setting `_wrapped` only after the module finishes, so an
access from inside it re-enters `_setup()` and sees the attributes defined so
far), the key does not exist yet, and DRF binds its own defaults. The
deployment then sets the key and gets no error, no warning and no effect.

`CommonDjangoConfig.ready()` used to rewrite two of those attributes by hand,
`authentication_classes` and `permission_classes`. DRF 3.17 binds **twenty-four**
— eight on `APIView`, `filter_backends` and `pagination_class` on
`GenericAPIView` (that one silently turns a deployment's pagination off),
`DEFAULT_THROTTLE_RATES` on `SimpleRateThrottle` (a rate limit configured and
not applied), `PAGE_SIZE` on three paginators, and the filter/versioning/JSON
flags. The other twenty-two were inert.

`rebind_api_settings()` writes the live `api_settings` value back onto every
one of them, in every DRF module already imported. **The set is derived from
the installed DRF's source** (`derive_binds()`, an AST read of each imported
`rest_framework.*` module), not hand-listed, so a DRF upgrade that adds an
attribute is covered the day it is installed. `DECLARED_BINDS` is the floor for
a source-stripped install, and `tests/test_drf_rebind.py` asserts the two
agree — a DRF that adds a bind turns this repo red rather than a client's
setting quiet. A module nobody imported is left alone: it binds correctly on
its own later.

The loud half is `stapel_drf_settings` (`django/drf_rebind_checks.py`), which
checks the **outcome**, not the repair — every derived bind is compared against
the live `api_settings` value after boot:

* **E001** — a class attribute does not hold the configured value, naming the
  class, the attribute, the `REST_FRAMEWORK` key and both values. Error: the
  whole symptom is silence (the setting reads back correctly from
  `settings.REST_FRAMEWORK`, `api_settings` agrees with it, and the only thing
  that disagrees is the class every view inherits from). A deployment that
  really does patch a DRF class attribute past its own setting silences
  `stapel_core.drf_settings.E001`.
* **E002** — a `REST_FRAMEWORK` import string that does not resolve. DRF
  imports those lazily, so without this the deployment boots green and raises
  inside the first request that touches the policy.
* **W001** — an imported DRF module whose source cannot be read, so coverage
  of it fell back to the declared floor.

### OpenAPI hooks (`django/openapi/`)

`get_spectacular_settings(title, description, version, **extra)` merges
service settings over the common `SPECTACULAR_SETTINGS` and auto-appends
`stapel_core.django.openapi.extensions.stapel_postprocessing_hook`, which
annotates every operation with `x-stapel-flows` and `x-stapel-verification`
(plus a documented 403 challenge response). Extend via `**extra_settings`
or standard drf-spectacular `PREPROCESSING_HOOKS` / `POSTPROCESSING_HOOKS`
lists — hooks are dotted paths, so a host app adds its own without touching
core. `get_swagger_urls()` / `get_dev_urls()` provide the URL patterns; the
DRF defaults (`DEFAULT_SCHEMA_CLASS = PermissionAwareAutoSchema`,
`EXCEPTION_HANDLER`) are plain settings a project may override.

The document is staff-only: `SERVE_PERMISSIONS` defaults to
`IsStaffUserForSwagger` (it was `AllowAny`), and `AppConfig.ready()` forces the
choice onto drf-spectacular's settings singleton *and* its view classes, both
of which snapshot it at import time — without that the setting is decorative
for any project that star-imports `stapel_core.django.settings`. A genuinely
public API sets `STAPEL_PUBLIC_API_SCHEMA=True`.

Profile 2 (`contract.py`) binds error codes per operation from a static walk.
Reaching DRF's generic lookup (`GenericAPIView.get_object`, the retrieve /
update / destroy mixins, `get_object_or_404`) binds `error.404.not_found`;
modules do not declare it with `@raises`. The walk remembers what it visited by
function object, not by code object, so every function behind one
`functools.wraps` decorator is followed (their wrappers share one code object).

`@accepts_credentials(Credential(name, scheme), session=True, anonymous=False)`
(handler or view class) declares a credential the operation checks in its own
body — one no authenticator sees (a refresh cookie, a service key, a
single-purpose token). In every profile the operation's `security` becomes the
session alternatives (dropped with `session=False`), one `{name: []}` per
credential, and `{}` only with `anonymous=True`; each scheme is registered in
`components.securitySchemes`. Without it an open-at-DRF view that refuses in
its body reads as public, or as session-only.

### Captcha backends & challenge policy — `STAPEL_CAPTCHA` (`captcha/`)

| Key | Default | Semantics | What it customizes |
|---|---|---|---|
| `BACKEND` | `None` (→ `noop`) | replace | Verifier: `turnstile` \| `recaptcha` \| `hcaptcha` \| `noop` \| dotted path to a `CaptchaVerifier` subclass |
| `SECRET` | `None` | replace | Backend secret; **required** whenever `BACKEND` names a real verifier — a named backend without a secret raises `CaptchaConfigurationError` (boot check `stapel_captcha`), it does not silently disable captcha. Leave `BACKEND` unset (or `noop`) to disable |
| `CHALLENGE_MATRIX` | `{}` | **merge** over `DEFAULT_CHALLENGE_MATRIX` | ip-kind → level: residential/unknown → `invisible`, datacenter/vpn → `interactive`, tor → `interactive+ratelimit` |
| `ACTION_OVERRIDES` | `{}` | merge (per action) | `{action: {kind: level} \| "+1"}`; `"+1"` bumps one level (saturates at `block`) |
| `CHALLENGE_POLICY` | `stapel_core.captcha.policy.MatrixChallengePolicy` | replace (dotted path) | The whole `ChallengePolicy` (`level_for(request, action) -> level`) |

`BACKEND`/`SECRET` are read from the `STAPEL_CAPTCHA` dict only (no env
fallback — a stray generic `SECRET` env var must not enable captcha).

Levels are ordered `none < invisible < interactive < interactive+ratelimit <
block` (`CHALLENGE_LEVELS`, `bump_level`, `level_gte`). Serializers use
`CaptchaMixin`; views use `@captcha_protected(action="register")`
(`django/captcha.py`): `none` passes, `block` → 403
`error.403.network_blocked`, other levels verify the token via the backend.
Backends MAY accept an optional `level` keyword
(`verify(token, ip=None, *, level=None)`) to force interactive challenges —
the decorator passes it only to backends that declare it, so legacy
two-argument backends work unchanged. Rate limiting is NOT performed by
captcha: the decorator sets `request.stapel_challenge_level` and rate-limit
middleware/hosts consume it (`interactive+ratelimit`). Every decision is
logged at INFO (`ip_kind, action, level, allowed`) — the input of host-side
antifraud scoring. With no netintel provider configured, every request
classifies as `unknown` → `invisible`, i.e. exactly the historical binary
behavior. `remoteip` sent to siteverify and the IP in logs use
`security.client_ip` — the *same* trust model as classification (REMOTE_ADDR
unless `TRUSTED_PROXY_HEADER` is set), not a separate `X-Forwarded-For` read.

**Tiering is currently nominal for the builtin backends.** The three builtin
verifiers (`Turnstile`/`Recaptcha`/`Hcaptcha`) do not declare the `level`
kwarg, so every level above `none`/`block` verifies the token *identically* —
the *effect* of the tier is carried by `request.stapel_challenge_level`
(rate-limit middleware) and by the 403 at `block`, not by a stricter token
check. Genuine per-level verification needs a custom backend that (a) accepts
`level` and (b) is paired with a frontend channel that renders the matching
widget strictness (Turnstile interactive vs managed) and/or enforces a
reCAPTCHA-v3 score threshold. The `level` kwarg seam exists precisely so such
a backend drops in without touching the builtins. See the M2 note in the
change log for the proposed future contract.

`ACTION_OVERRIDES` bumping (`"+1"`) **saturates at `block`**: applied to an
already-strict kind (e.g. `tor` → `interactive+ratelimit`, or `vpn` on a
matrix that raised it) a single `"+1"` can reach `block` and 403 the request.
`block` is otherwise never produced by the default matrix — blocking a
network class is always an explicit host decision, so audit `"+1"` overrides
against the strict rows of the matrix.

### Secret provider — `STAPEL_SECRETS` (`secrets/`)

`get_secret(name, default=…) -> str | None` resolves a secret through a
dotted-path provider seam. The pattern: **settings read secrets through
`get_secret`, not `os.getenv`**, so a project moves its production secrets off
the environment into Vault by pointing one setting at a different provider —
no change to the settings that consume the secret.

```python
from stapel_core.secrets import get_secret

SECRET_KEY = get_secret("SECRET_KEY", "…dev fallback…")   # env by default
DATABASES["default"]["PASSWORD"] = get_secret("POSTGRES_PASSWORD")  # fail-closed in prod
```

| Key | Default | Semantics | What it customizes |
|---|---|---|---|
| `PROVIDER` | `stapel_core.secrets.EnvSecretProvider` | replace (dotted path/class/instance) | The secret source (duck type: `get(name) -> str | None`, optional `fail_closed`). Point at `stapel_vault.VaultSecretProvider` for OpenBao/Vault |
| `CACHE_TTL` | `300` | replace | Per-process value cache TTL (s); also the rotation re-read window. `0` disables caching |

- **Env default, zero deps.** `EnvSecretProvider` reads `os.environ`; local
  dev, the `minimal` preset and any unconfigured project are unchanged.
- **Fail-closed.** A provider returning `None` with no caller `default` raises
  `SecretUnavailable` — a missing prod secret is a loud boot failure. The env
  provider is `fail_closed = False` (missing var + no default → `None`,
  matching `os.environ.get`).
- **Bootstrap.** Prod settings resolve `SECRET_KEY` before `django.setup()`;
  the provider is then taken from the explicit `STAPEL_SECRETS_PROVIDER` env
  var (the generic `PROVIDER` key stays `no_env`). `django/settings.py`
  resolves `SECRET_KEY`/`JWT_SECRET_KEY` through `get_signing_secret`: its
  development default stands in only for the environment provider, any other
  provider must hold the key or the start fails with `SecretUnavailable`
  (for `JWT_SECRET_KEY` at startup, and only when the final `JWT_ALGORITHM` is
  not `RS256`). At startup the bootstrap
  provider and its cached values are dropped; from then on
  `STAPEL_SECRETS["PROVIDER"]` applies when set, else the env var.
- **Cache/rotation.** Values are memoized for `CACHE_TTL`; `invalidate_secret()`
  forces an eager re-read (stapel-vault's rotation hook). Misses are never
  cached.
- **prodguard.** Guards run over the resolved value —
  `guard_secret("SECRET_KEY", get_secret("SECRET_KEY"))` — so a
  placeholder/short/empty secret is caught regardless of provider.
- **prodguard, transport.** `guard_cookie_security(globals())` in the prod
  settings tier refuses to boot with a cleartext session/CSRF/JWT cookie, no
  HTTPS redirect or HSTS, or a trusted `SECURE_PROXY_SSL_HEADER` the
  deployment never vouched for. An edge that already redirects and sends
  HSTS says so with `STAPEL_TLS_TERMINATED_UPSTREAM = True`; one that
  overwrites `X-Forwarded-Proto` says so with
  `STAPEL_TRUST_PROXY_SSL_HEADER = True`.
- **prodguard, at startup.** `verify_signing_keys()` runs from
  `CommonDjangoConfig.ready()`, so WSGI/ASGI servers run it too. Outside
  `DEBUG` and the prototype stage of `STAPEL_POSTURE` it raises
  `ImproperlyConfigured` for a `SECRET_KEY` that is empty or listed in
  `SHIPPED_SECRET_KEYS`. `STAPEL_PRODGUARD` does not switch it off. Logged
  only: a listed HS256 signing key (the service starts, and unless `DEBUG` is on
  issuing or verifying a token fails until `JWT_SECRET_KEY` is set to a value
  of its own; the start will be refused in a later release), JWTs signed with
  `SECRET_KEY`, a `django-insecure-` or short `SECRET_KEY`, an empty or listed entry in `SECRET_KEY_FALLBACKS`. In RS256 mode the JWT key is not
  looked at. In the prototype stage this step lets an empty or listed
  `SECRET_KEY` through, but the boot gate in `COMMON_MIDDLEWARE` still refuses
  to serve WSGI on one that is empty, a known placeholder or shorter than 50
  characters (E001, below); that is unchanged.
  `GENERATED_TEST_SUITE_SECRET_KEY` as the HS256 key is the exception: it still
  signs tokens, because pytest turns `DEBUG` off in generated projects' suites.
  Anyone can forge those tokens, so it is logged whenever `DEBUG` is off, in
  the prototype stage too, and a later release refuses it.
- **prodguard, automatic.** The two functions above are also a system check
  (`stapel_prodguard`, E001/E002), registered from `CommonDjangoConfig.ready()`
  and on the boot-gate roster. They were opt-in for years — imported only by
  the prod tier stapel-tools GENERATES, so a project scaffolded elsewhere (or
  before the template grew the call) had no guard and no way to notice, which
  is how a six-character `SECRET_KEY` boots. The check CALLS the guards; it
  does not restate them, and no finding carries a value. `STAPEL_PRODGUARD` =
  `auto` (default: enforce unless `DEBUG` or a test run) | `enforce` | `off`
  (W001, reported at every boot). `STAPEL_PRODGUARD_SECRETS` adds settings
  names; the DB password is asked for only where the engine has one.
- System checks (W-level, `stapel_secrets`): W001 unimportable provider, W002
  not a provider. The env default never trips them.

### The third principal state — `django/mandate.py`

Anonymous / **guest** / mandated, as three distinguishable answers plus a
fourth outcome that is not an answer. A registered account with no active
membership anywhere is not "authenticated enough": it is stapel-workspaces'
guest (`permissions.is_guest`), a predicate that had zero consumers outside
that package and that no sibling could reach in a split deployment — the
workspaces comm surface publishes only workspace-scoped questions.

| Name | What it is |
|---|---|
| `MandateState` | `ANONYMOUS` / `GUEST` / `MANDATED` — a `str` enum |
| `mandate_state(user)` / `has_mandate(user)` | The predicate. Raises `MandateLookupUnavailable` rather than answering `GUEST` for a question it could not ask |
| `HasWorkspaceMandate` (`api.permissions`) | The DRF gate. Mandated → allow; anonymous/guest → 403; could-not-ask → `MandateUnavailable`, 503 `error.503.mandate_unavailable` |
| `MANDATE_FUNCTION` = `workspaces.check_mandate` | The seam. `MANDATE_SCHEMA` / `MANDATE_RESULT_KEY` are the contract the **stapel-workspaces** provider implements — it reads workspace tables, so it belongs there, not here |
| `mandate_seam_unreachable_reason()` | Settings-and-registry only, never a liveness probe. `None` when this deployment can ask |
| `stapel_core.mandate.E001` | Security-critical Error: views gate on a mandate and nothing here can answer. Not a boot gate (it resolves the URLconf); `stapel_preflight` lifts it |

`IsNotAnonymousUser` is unchanged and still means "a real account" — widening
it was the option not taken, because a name that reads as "is a real user"
must not quietly start meaning "holds a mandate".

Resolution order: the comm Function when `function_unreachable_reason` says it
is reachable, then the in-process `stapel_workspaces` predicate (the monolith
path, which is what makes this usable before the provider ships), then a loud
refusal. Never an admission.

**Cache.** Per user, `STAPEL_MANDATE_CACHE_SECONDS` (default 30, `0`
disables). `workspace.member_removed` / `workspace.member_suspended` drop the
entry as they arrive (subscribed from `ready()`), so the TTL bounds the bus
failing rather than the normal path. A grant may lag by up to the TTL — that
direction fails toward refusal. A non-answer is never cached.
`invalidate_mandate_cache()` returns a `DropReport` (0.47.0) — an invalidation
over an authorization answer is the last place a no-op may be silent — and the
broadcast subscriber passes `absence_is_normal=True`, because a peer that never
cached that user is the ordinary case there and a warning per event teaches the
reader to ignore the one that matters.

**The workspace client answers three things, never two** (`django/workspaces.py`,
0.47.0). Granted, denied, and *could not be asked* — the third is
`WorkspaceLookupUnavailable`, which callers turn into 503. `require_capability`
used to log a `FunctionCallError` and return `None`, and the degrade path's
membership lookup swallowed the same exception, so a workspaces outage reached
the caller as a **denial**: a user locked out by an outage and a user correctly
refused got the same 403, and the consumer's `unavailable → 503` branch could
never fire. `require_capability` and `require_role` now default to
`strict=True`; `get_membership` keeps `strict=False` because it is a reader with
legitimate non-authorization callers, and any caller rendering its `None` as 403
must ask for strict.

A no-verdict is logged once per `(peer, reason)` per window, not once per
request (0.95.4): the first occurrence is a WARNING with its context, repeats in
the window are counted at DEBUG and the count rides the next WARNING, and the
first answer after an outage logs one INFO with the hidden total. The window is
`WORKSPACES_NO_VERDICT_LOG_WINDOW_SECONDS` (env, default 60; `0` logs every
occurrence); the throttle is per process and holds at most 64 keys. `reason` is
a bounded classification carried on the exception
(`WorkspaceLookupUnavailable.reason`: `transport`, `path_skew`,
`status_<code>`, `capability_call`, `connectors_field`); the message keeps ids
and URLs.

**Delegated requests need the workspace's `connectors_allowed`.** While
`current_delegation()` is set (a request admitted under a delegated token),
`get_membership`, `require_role`, `require_capability` and the capability
fallback require the boolean `connectors_allowed` in the workspaces answer
(stapel-workspaces >= 0.42.0 sends it in the internal membership answer, 200
and 404, and in `workspaces.check_capability`): `false` is "not a member" for
that request; absent or not a bool is no verdict (`WorkspaceLookupUnavailable`
with `reason="connectors_field"` under strict, `None` otherwise), so an older
workspaces service fails closed for delegated reads. Delegated verdicts are
cached for the same 30 s under their own keys,
`workspaces:membership-delegated:v1:<ws>:<user>` and
`workspaces:capability-delegated:v1:<ws>:<user>:<capability>`, as
`{"v": 1, "role": <role or None>}`; any other value there is a miss. A
different prefix rather than a suffix, so no id or capability string makes a
first-party key equal a delegated one. First-party keys, values and behaviour
are unchanged, and neither family is read for the other kind of request;
`invalidate_membership_cache` drops both. A switch flipped off is seen by a
delegated request within the 30 s TTL of a cached "member" verdict, not at
once: invalidation runs on membership writes, not on the switch. Not covered:
a process that answers membership in-process (`stapel_workspaces.permissions`
in a monolith) does not go through these helpers; code that calls the
`workspaces.check_membership` Function directly (`comm.call`) gets the raw
answer and must read `connectors_allowed` itself; core consumes no batch
Function (`check_memberships` / `check_capabilities`), and
`workspaces.check_mandate` is workspace-agnostic and carries no switch. A
lookup with no delegation context is a first-party lookup (see "Delegated
tokens": threads, pre-authentication code).

### Silenced checks — `django/check_guard.py`

`SILENCED_SYSTEM_CHECKS` was a blanket line nothing in the fleet read: any
project could mute any library's security check with no signal to anybody.

| Name | What it is |
|---|---|
| `declare_security_critical(id, why)` | Returns the id, so the module constant IS the declaration — the marking lives with the check and cannot drift into a separate list |
| `SecurityCriticalError` / `SecurityCriticalWarning` | Override `is_silenced()`: the blanket setting does not apply to them |
| `STAPEL_SECURITY_CHECK_WAIVERS` | `{id: reason}`. The only route to quiet — per check, greppable, with a written reason, reported at every boot (W002). A blank reason waives nothing (E002); a waiver for a non-critical id is reported (W003) |
| `stapel_check_guard` | E001 a critical id silenced by the blanket route; W001 lists everything else that is muted |

Core marks its own: `cors.E001`, `auth_backends.E003`, `blacklist.W001`,
`mandate.E001`, `prodguard.E001`/`E002`.

### Client IP — `STAPEL_SECURITY["TRUSTED_PROXY_HEADER"]` (`security/proxy.py`)

`stapel_core.security.client_ip(request)` is the one reading of a request's
client address: rate-limit keys, lockouts, audit and session IPs, captcha
`remoteip`, IP classification. Default: `REMOTE_ADDR` only. Behind an edge
proxy that **overwrites** a client-IP header on every request, point
`STAPEL_SECURITY["TRUSTED_PROXY_HEADER"]` at its META key (e.g.
`"HTTP_X_REAL_IP"`); the first non-empty hop of that header is used, else
`REMOTE_ADDR`. A header the edge only appends to is client-controlled.

```python
STAPEL_SECURITY = {"TRUSTED_PROXY_HEADER": "HTTP_X_REAL_IP"}
```

Resolution (`trusted_proxy_header()`): `STAPEL_SECURITY` dict →
`STAPEL_NETINTEL` dict (legacy home of the key) → flat
`TRUSTED_PROXY_HEADER` setting → `None`. **Never the environment**
(`no_env`): a stray variable must not decide which header is believed. A
configuration that only used the legacy key resolves exactly as before.

| Check | When |
|---|---|
| `stapel_core.security.W001` | `STAPEL_NETINTEL["TRUSTED_PROXY_HEADER"]` is set — deprecated, still honoured; move it to `STAPEL_SECURITY` |
| `stapel_core.security.W002` | both keys are set and differ — `STAPEL_SECURITY` wins, the legacy value is ignored |

Kept for the 0.x line: `stapel_core.netintel.client_ip` (the same function
object) and `netintel_settings.TRUSTED_PROXY_HEADER` (answers with the
effective header, whichever namespace sets it). Setting the header is not a
request for IP classification: `netintel.W003` does not count it.

`stapel_core.security.parse_rate("30/m") -> (30, 60)` (`security/ratelimit.py`)
is the rate-string parser for any fixed-window limiter (`N/s|m|h|d` or
`N/SECONDS`); a malformed or non-positive rate raises `InvalidRate`
(a `ValueError`), never "no limit". `stapel_core.gateway.ratelimit.parse_rate`
keeps working and keeps raising `GatewayConfigError`.

### NetIntel providers — `STAPEL_NETINTEL` (`netintel/`)

`classify_ip(ip) -> IpProfile{kind: residential|datacenter|vpn|tor|unknown,
asn, asn_org, country, confidence}`, `country_of(ip)`.
Fail-open by contract: provider errors log a warning once per provider class
and return the unknown profile — `classify_ip` never raises. Root exports:
`stapel_core.classify_ip` / `country_of` / `IpProfile` (lazy).

| Key | Default | Semantics | What it customizes |
|---|---|---|---|
| `PROVIDER` | `stapel_core.netintel.providers.NullProvider` | replace (dotted path/class/instance) | The IP intelligence source (`NetIntelProvider` ABC: `classify(ip)`, optional `country(ip)`) |
| `CACHE_ALIAS` | `"default"` | replace | Django cache used for results (key prefix `stapel-netintel:`) |
| `CACHE_TTL` | `86400` | replace | Positive result TTL (s) |
| `NEGATIVE_CACHE_TTL` | `60` | replace | Fail-open (unknown) result TTL (s) — short, so a provider outage self-heals but does not hammer an unhealthy provider on every miss |
| `MAXMIND_ASN_DB` / `MAXMIND_COUNTRY_DB` / `MAXMIND_ANONYMOUS_DB` | `None` | replace | mmdb paths for `MaxMindProvider` (extra `stapel-core[netintel-maxmind]`); unset databases are skipped |
| `EXTRA_DATACENTER_ASNS` | `[]` | **merge** over builtin `HOSTING_ASNS` | Extra ASNs treated as hosting/datacenter |
| `HTTP_URL_TEMPLATE` / `HTTP_API_KEY` | `None` | replace | `HttpJsonProvider` endpoint (`{ip}` placeholder) and bearer key |
| `HTTP_RESPONSE_MAPPER` | `None` (builtin mapper) | replace (dotted path/callable) | `mapper(data, ip) -> IpProfile` — adapts any ipinfo/IPQS-style JSON |
| `TRUSTED_PROXY_HEADER` | `None` | deprecated | Legacy home of `STAPEL_SECURITY["TRUSTED_PROXY_HEADER"]` (see *Client IP*); honoured when the new key is absent, reported by `stapel_core.security.W001` |

`PROVIDER`, `HTTP_URL_TEMPLATE`, `HTTP_API_KEY` and `TRUSTED_PROXY_HEADER`
carry trust/security weight and have generic names, so they are **never**
sourced from a same-named environment variable (an `AppSettings(no_env=…)`
guard) — they resolve only from the `STAPEL_NETINTEL` dict, a flat Django
setting, or the default. This mirrors captcha's `BACKEND`/`SECRET`: a stray
env var must not silently change which header is trusted or which provider
runs.

Resilience under load: `classify_ip` memoizes the provider instance
module-level (so `MaxMindProvider`'s per-instance mmdb `Reader`s — mmap + fd —
are opened once, not per request; lazy open is `threading.Lock`-guarded for
the shared singleton). Provider errors fail open, are cached for
`NEGATIVE_CACHE_TTL` (per-IP), and advance a small consecutive-failure
**circuit breaker**: after 5 straight failures the provider is skipped for a
short window (local unknown) so a flood of *distinct* IPs against an
unhealthy provider cannot pin every request on it. `HttpJsonProvider` does a
**blocking** `requests.get` on the request path and is **not** intended for a
production hot path — use the offline `MaxMindProvider` there; reserve
`HttpJsonProvider` for low-volume/offline enrichment.

System checks (W-level, registered by `stapel_core.django` app):
`stapel_core.netintel.W001` (PROVIDER unimportable), `W002` (not a
`NetIntelProvider`), `W003` (the seam is depended on but never wired — fires
when a classification key of `STAPEL_NETINTEL` (MaxMind paths, HTTP provider,
`EXTRA_DATACENTER_ASNS`) is configured while `PROVIDER` is left at the default
`NullProvider`, or when captcha rules are keyed by a class no request can
ever carry; silent under DEBUG, and it names settings, never their values).
A broken or unwired provider degrades, it never blocks a deploy.

MaxMind kind derivation: Anonymous-IP flags (tor > vpn > hosting) → ASN
hosting list → org-name keyword heuristic → **`residential` only when the
Anonymous-IP database was consulted and did not list the address** →
otherwise `unknown` with `confidence=None`. Residential requires evidence: a
known ASN is not evidence of a residence, and treating it as one made every
unenumerated hosting provider come out as the most permissive class in every
consumer of the seam. `asn`/`asn_org`/`country` still travel with an
`unknown` profile, so "we know who routes it, not what it is" stays
distinguishable from "nothing is known".

The builtin `HOSTING_ASNS` list (AWS/Azure/GCP/Cloudflare/Fastly/…) is a
**heuristic fallback only and intentionally incomplete**; it can promote to
`datacenter` and can no longer demote to `residential`. The accurate source
of truth is the offline MaxMind **Anonymous-IP** database
(`MAXMIND_ANONYMOUS_DB`, `is_hosting_provider`), consulted first — and now
also the only thing that can assert `residential`. Without that mmdb the ASN
heuristic under-detects datacenter/VPN egress and everything it does not
promote stays `unknown`. AS15169 (Google's
main ASN) is deliberately excluded — it also carries consumer traffic;
AS396982 (Google Cloud) is the datacenter-only ASN. `manage.py
download_geolite` is a TODO (netintel package docstring). Consumers: captcha
challenge policy, OAuth region resolution (stapel-auth), rate limits,
analytics.

### Observability — `STAPEL_OBSERVABILITY` (`observability/`)

Structured logging, a metrics facade, an error-reporting seam and **trace
correlation through the comm envelope**
(docs/pending/data-storage-and-observability-v2.md §2). The framework/platform
border is the usual one: this package *emits* clean signals through seams;
Prometheus/Grafana/Loki/Sentry/Alertmanager *collect and display* them and are
a deployment's business, not a library's.

Public surface (all re-exported from `stapel_core.observability`):

- `metrics.counter/gauge/histogram/observe/timer(name, value, labels=…)` — a
  module instruments itself and never imports `prometheus_client`.
- `logging_config(service=…)` / `configure_logging(…)`, `JsonFormatter`,
  `TraceContextFilter` — one JSON object per record.
- `report_error(exc, context=…, tags=…)` / `report_message(…)`.
- `start_trace(...)` / `continue_trace(envelope)` / `current_trace()` /
  `trace_ids()`, plus `parse_traceparent` / `format_traceparent` for W3C
  interop and `sanitize_id` for ids read off the network.
- `TraceContextMiddleware` (`observability/middleware.py`).
- Health/readiness are **not re-implemented**: `health_check`,
  `readiness_probe`, `liveness_probe`, `prometheus_metrics`,
  `get_health_urls`, `register_dependency_check` and
  `register_metrics_exporter` are lazily re-exported from
  `stapel_core.django.monitoring.health`, so the observability surface is one
  import.

| Key | Default | Semantics | What it customizes |
|---|---|---|---|
| `METRICS_BACKEND` | `stapel_core.observability.backends.PrometheusMetricsBackend` | replace (dotted path/class/instance) | Where measurements land (`MetricsBackend`: `counter`/`gauge`/`histogram`/`expose`). Ships `Prometheus`, `Statsd`, `Logging`, `Noop` |
| `ERROR_REPORTER` | `stapel_core.observability.errors.NoopErrorReporter` | replace (dotted path/class/instance) | Where `report_error()` sends an exception (`ErrorReporter`: `capture_exception`/`capture_message`). Ships `Sentry`, `Logging`, `Noop` |
| `SERVICE_NAME` | `None` → `comm.service_name()` | replace | Name stamped on every record, metric and report |
| `LOG_FORMAT` / `LOG_LEVEL` | `"json"` / `"INFO"` | replace | `logging_config()` output shape and level |
| `LOG_STATIC_FIELDS` | `{}` | **merge** into every record | Deployment/region/image-tag fields |
| `LOG_INCLUDE_SOURCE` | `False` | replace | Adds `module`/`func`/`line` |
| `LOG_EXEMPT_LOGGERS` | `[]` | **merge** | Loggers `logging_config()` leaves entirely to the host |
| `REDACT_FIELDS` | password/token/secret/authorization/cookie/… | replace | Record fields blanked to `"***"` at the formatter |
| `SECRET_PATH_SEGMENTS` | `["share", "shares"]` | replace | Path segments whose next segment is a bearer token; it is written as `<redacted>` in the WSGI access log, Django's `Not Found` warning and quoted referers (`observability.url_secrets`, installed by core's AppConfig) |
| `METRIC_NAMESPACE` | `"stapel_"` | replace | Prefix on every metric name (matches `STAPEL_METRICS_PREFIX` on `/api/metrics/`) |
| `HISTOGRAM_BUCKETS` | HTTP-latency ladder (s) | replace | Default histogram buckets; per-call `buckets=` wins |
| `STATSD_HOST` / `STATSD_PORT` | `"127.0.0.1"` / `8125` | replace | `StatsdMetricsBackend` target |
| `EXPORTER_PORT` / `EXPORTER_ADDR` | `None` / `"0.0.0.0"` | replace | Metrics listener for a process with no HTTP (consumers, `serve_functions`, `dispatch_outbox`, `celery worker`/`beat`). `None` = off; `0` = any free port |
| `REQUEST_ID_HEADER` / `TRACE_ID_HEADER` / `CORRELATION_ID_HEADER` | `X-Request-ID` / `X-Trace-Id` / `X-Correlation-Id` | replace | Headers `TraceContextMiddleware` reads and echoes |
| `TRUST_INCOMING_TRACE` | `True` | replace | Accept a caller-presented trace (what makes one trace span services). Incoming ids are always sanitized; turn off at an internet-facing edge that wants ids it minted |
| `ECHO_TRACE_HEADERS` | `True` | replace | Stamp the ids on the response |
| `REQUEST_METRICS` | `True` | replace | `http_requests_total` + `http_request_duration_seconds` from the middleware |

`METRICS_BACKEND` and `ERROR_REPORTER` are `import_strings` (implicitly
env-closed — they name the class the process runs, not data). The three header
names and `TRUST_INCOMING_TRACE` carry trust weight and are `no_env` for the
same reason `security.TRUSTED_PROXY_HEADER` is.

**Nothing in the facade raises into a caller.** A measurement is an observation
of the work, not part of it: a missing client library, an unreachable statsd,
a label set that contradicts an earlier registration and a reporter that
itself fails are each absorbed, logged once, and dropped. Instrumentation that
can take a request down fails exactly when the system is already unhappy.

Optional dependencies are guarded and *degrade with a name*: without
`prometheus-client` (`stapel-core[prometheus]`) the default backend still
constructs, reports `available = False`, records nothing, and is named by
check `W002`; without `sentry-sdk` (`stapel-core[sentry]`)
`SentryErrorReporter` does the same via `W003`. Never an `ImportError` at
request time.

System checks (W-level, registered by the `stapel_core.django` app, **all
gated on adoption** — a service with no `STAPEL_OBSERVABILITY` block is told
nothing, the `netintel.W003` rule): `W001` backend could not be built,
`W002` backend is unavailable, `W003` reporter could not be built / is the
no-op default while `SENTRY_DSN` is set, `W004` `TraceContextMiddleware` is in
no `MIDDLEWARE` so no request starts a trace, `W005` `EXPORTER_PORT` is set on
a `manage.py` command that opens no listener.

#### Scraping a process that serves no HTTP

A web process publishes facade metrics on `/api/metrics/` and needs nothing.
Every other long-lived process — the ones that record the numbers worth
alarming on — has to open a port of its own, and that is the single setting
`STAPEL_OBSERVABILITY["EXPORTER_PORT"]` (off by default; a worker listening on
a port nobody asked for is a surprise, and in some deployments a finding).

`serve_metrics()` is called for you from every one of them:

| Process | Wired in |
|---|---|
| `manage.py consume_*` (any `BaseBusConsumerCommand`) | `bus/consumer.py` |
| `manage.py serve_functions` | the command's `handle()` |
| `manage.py dispatch_outbox` (loop mode, not `--once`) | the command's `handle()` |
| `celery -A config worker`, `celery -A config beat` | `observability/celery.py`, installed by `stapel_core.django`'s `ready()` |

The Celery half needs **no per-service code**: Celery's Django fixup runs
`django.setup()` from the `import_modules` signal, which is sent before
`celeryd_init`, so the app's `ready()` has connected the handler by the time
the worker starts. A project that does not install the `stapel_core.django`
app puts one line in `config/celery.py` instead — `from
stapel_core.observability.celery import install; install(force=True)`.

**Prefork is the trap.** The listener lives in the main worker process; under
`--pool=prefork` with concurrency above one, task bodies run in forked
children whose counters the parent's registry never sees, so the scrape
succeeds and reports nothing. Either run the worker `--pool=solo` /
`--pool=threads`, or set `PROMETHEUS_MULTIPROC_DIR` to an existing empty
writable directory in the container's **environment** (`prometheus_client`
picks its value class at import time) — `PrometheusMetricsBackend.expose()`
then collects through a `MultiProcessCollector`, on `/api/metrics/` as well as
on the worker port. A worker that is prefork, concurrent and has neither logs
a warning naming both ways out at startup.

A long-running command of your own joins this list by calling
`stapel_core.observability.exporter.serve_metrics()` from `handle()` and
setting `stapel_serves_metrics = True` on the Command class — the declaration
`W005` reads.

#### Several workers, one set of numbers (`PROMETHEUS_MULTIPROC_DIR`)

The web half of the same defect, measured on a client host. A service running
`gunicorn` with 2 workers keeps a `prometheus_client` registry **per worker**,
and a scrape reaches whichever one the listening socket picked: a gauge set in
worker A was missing from roughly half the instant queries, while a range
query over the same twenty minutes showed it. Counters undercount, gauges
flap, and no alert rule over an application metric can be trusted. Nothing
logs; a service recording into nowhere looks exactly like a healthy one.

Four things make multiprocess mode correct, and all four ship here:

| what | where | why it is not optional |
|---|---|---|
| `PROMETHEUS_MULTIPROC_DIR`, a per-container tmpfs directory, in the **environment** | the container's entrypoint / compose | `prometheus_client` picks its value class when `prometheus_client.values` is first imported; a value assigned from Python is already too late |
| the directory is **empty at container start** | `multiprocess.prepare_multiprocess_dir()`, also gunicorn's `on_starting` | files are named by pid, a restarted container reuses small pids, and a leftover `.db` is adopted by an unrelated new worker |
| a worker that exits **stops being counted** | `multiprocess.mark_process_dead()`, wired into gunicorn `child_exit` and Celery `worker_process_shutdown` | otherwise a recycled worker's last gauge value outlives it and an alert over it can never clear |
| every gauge declares `multiprocess_mode=` | `metrics.gauge(..., multiprocess_mode=...)` | the library default is `all` — one series **per pid**, so a one-line panel becomes N lines labelled by a number that means nothing |

The gunicorn half is a config module: run
`gunicorn config.wsgi:application -c python:stapel_core.observability.gunicorn`,
or import `on_starting` / `child_exit` into a config file you already have.

Pick the mode from what the number means, not from what looks safe:
`livesum` when each worker owns a *share* (partitions assigned, connections
held), `livemax` for a *flag* any worker can raise about the outside world
(a provider is refusing), `livemostrecent` when every worker reads the *same*
fact from the same place (a count from the database) — summing that one would
multiply it by the worker count. `livemostrecent` is also the default, because
it is what a single-process gauge always meant.

`stapel_metrics_multiprocess` on `/api/metrics/` says which regime a scrape is
in: 1 = aggregated across every worker, 0 = one process's memory. With the
variable unset everything above is inert and the exposition is byte-identical
to a deployment that never heard of it — and check
[`W006`](#stapel_coreobservabilityw006) fires when the process model forks
workers and the variable is missing.

#### One alert per fact per window, per SERVICE

The same per-process split runs on the alerting path. "At most one ERROR per
provider per hour" written as a module-level dict is per *worker*: six workers
refusing produce six pages about one fact, and the answer to that is a filter
rule, after which the real alert is filtered too.

`stapel_core.observability.throttle.claim_slot(key, interval)` claims the
window on the shared cache — `cache.add(key, 1, ttl)`, atomic on Redis and
memcached — so exactly one process wins it; the losers `incr` a companion key
and the next winner reports how many occurrences it stands for.
`release_slot(key)` re-arms it when the condition clears, so a recurrence
after a recovery is as loud as the first time.

`locmem` and `dummy` are treated as **not shared** and fall back to the
in-process slot. Dummy stores nothing, so `add()` would always succeed and
every occurrence would be loud — a throttle that silently stopped throttling.
The fallback is exactly the old behaviour: losing the rate limit turns one
true alert into a storm, while losing the alert is the defect the throttle
lives inside of.

#### Correlation — what no off-the-shelf APM can do here

A generic APM does not know about `stapel_core.comm`, so a request that fans
out into Actions and Functions across modules and services becomes a scatter
of unrelated log lines. Four ids fix that, and they ride in the **envelope**:

`Event` carries `trace_id` (the whole operation), `span_id` (this hop),
`correlation_id` (the *business* operation, which may outlive one trace) and
`causation_id` (the message that caused this one — what makes a fan-out a tree
rather than a bag). They are filled from the ambient trace context at
construction, so `emit()` inside a request inherits it with no call site
passing anything, and they are `compare=False` — two events are the same event
because of what they say, not because of which trace observed them.

The loop closes on the far side: `comm.deliver()` and
`BaseBusConsumerCommand` bind `continue_trace(event)` around the handler, so a
subscriber's own logs, metrics and emits join the operation that caused them —
including when the outbox runs the handler minutes later in another process,
where nothing about the originating request is otherwise in scope.
`Event.from_json` restores the ids explicitly rather than re-stamping with the
reader's trace, which is exactly the outbox relay's situation.

Adoption is three lines in a settings module:

```python
from stapel_core.observability import logging_config
LOGGING = logging_config(service="chat")
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "stapel_core.observability.middleware.TraceContextMiddleware",
    ...,
]
STAPEL_OBSERVABILITY = {
    "ERROR_REPORTER": "stapel_core.observability.errors.SentryErrorReporter",
}
```

Facade metrics need no wiring at all: `stapel_core.observability.exporter`
registers the backend's exposition into the `/api/metrics/` endpoint core
already serves, so a module's counter shows up on the scrape URL the
deployment already scrapes — no second endpoint, no second port. A process
with no HTTP surface gets the same exposition on `EXPORTER_PORT`; see
[Scraping a process that serves no HTTP](#scraping-a-process-that-serves-no-http).

### Event store — `STAPEL_EVENTSTORE` (`eventstore/`)

Append-only sink for high-volume streams that are written often, read as
aggregates, grow without bound, and stay out of band with business
transactions (LLM-call ledger, gateway audit, analytics, delivery logs — one
core primitive, not N bespoke tables). Facade API (root export
`stapel_core.eventstore`, lazy):

- `append(stream, payload, *, ts=None, project=None, task=None, container=None)`
  — buffered write. `append_batch(events)`, `flush()`.
- `query(stream, *, after=None, limit=100, time_range=None, filters=None,
  reverse=False) -> EventPage` — cursor read in `(ts, id)` order (id
  tie-break, so bursts never skip/repeat); `EventPage.cursor` (opaque
  `Cursor` token) feeds the next `after=`. On PostgreSQL the cursor is an
  index range (`ts >= c.ts` next to the tie-break OR), so a long walk stays
  linear. `filters` match identity columns
  or payload keys. `reverse=True` walks newest-first (`(-ts, -id)`; `after`
  then advances into the past) — the journal read order.
- `anchor.anchor_page(stream, *, filters=None, anchor=None,
  direction="next", limit=100) -> AnchorPage` — the `AnchorPagination` wire
  contract (`{items, next_anchor, prev_anchor, has_next, has_prev, count}`,
  newest first, ISO-timestamp anchors, `next`/`prev`/`center`) served from a
  stream, so a journal that moves from a bespoke table into the store keeps
  its released HTTP shape byte-for-byte (first consumer:
  stapel-workspaces `GET <id>/audit`).
- `rollup(stream, *, group_by, sum_fields, time_range=None, filters=None,
  into=None) -> list[RollupRow]` — group-by (identity columns or payload
  keys) + sum-fields; `into=` upserts buckets into a rollup table (replace /
  recompute semantics). Concrete rollups are the consumer's business.
- `purge(stream, *, older_than=None, filters=None) -> int` — retention
  mechanism (`older_than`) **and** subject-scoped erasure (`filters`, same
  contract as `query`: identity columns or payload keys). At least one bound
  is required — `purge(stream)` would delete the whole stream, so it raises.
  An erasure needs no cut-off date: `purge(stream, filters={"subject_id":
  …})` forgets that subject's whole history and leaves everyone else's. A
  backend whose `purge` predates `filters` raises `PurgeFiltersUnsupported`
  rather than silently widening the erasure into a retention sweep
  (`purge_accepts_filters(backend)` is the signature check behind it);
  unfiltered retention still reaches such a backend.
- `rekey(stream, *, field, from_value, to_value, filters=None,
  batch_size=1000) -> int` — the store's **only** mutation, for the one
  shape an append-only log cannot express by appending: two subject keys
  turn out to name one subject (`user.merged` — a guest absorbed into the
  account it just proved it owns). Atomic (all matching rows in one
  transaction, or none), idempotent (a redelivered merge moves 0 the second
  time — nothing reads `from_value` any more), and **silent** (emits no
  event, appends no row; a re-key is bookkeeping about a fact somebody else
  announced, and announcing it again starts a consumer loop). `field`
  resolves like a filter key — identity column when it names one, otherwise
  a payload key; `filters` narrows the population as in `query`. It replaces
  read-all → append-under-the-new-key → purge-the-old: three calls with no
  transaction across them, which under at-least-once delivery counts one
  person's history twice, permanently, in a store whose whole job is
  arithmetic. Refuses a `None` on either side (removing a subject is
  `purge`) and returns 0 for a self-merge. A backend that does not implement
  it raises `RekeyUnsupported` rather than falling back to the sequence it
  exists to remove (`rekey_supported(backend)` is the check behind it).

- `append_unique(events, keys, *, now=None) -> UniqueAppend` — write-time
  de-duplication for at-least-once senders. `keys[i]` is `(source,
  event_id)` or `None`; an event whose `(stream, source, event_id)` is
  already stored is skipped (`UniqueAppend.duplicates`, batch indices; a key
  repeated inside the batch counts too), the rest are written
  (`UniqueAppend.stored`). The same id from another source, or in another
  stream, is another event. Keyless events are buffered exactly like
  `append_batch`. `claim_event_ids(stream, source, ids) -> set[str]` is the
  primitive under it; `prune_claims(older_than=None) -> int` the retention.
  See [Write-time de-duplication](#write-time-de-duplication-claim-table).

| Key | Default | Semantics | What it customizes |
|---|---|---|---|
| `BACKEND` | `…backends.postgres.PostgresEventStore` | replace (dotted path/class/instance) | The `EventStore` ABC impl (`append_batch`/`query`/`rollup`/`purge`/`rekey`) |
| `ROUTES` | `{}` | **merge**-routing by stream name | Per-stream backend override (`{"analytics": "…ClickHouseEventStore"}`); unlisted streams use `BACKEND` |
| `BUFFER_SIZE` | `500` | replace | Flush when the write buffer reaches N rows |
| `BUFFER_INTERVAL` | `5.0` | replace | Flush when the oldest buffered event is ≥ N seconds old |
| `BUFFER_SYNC` | `False` | replace | Write-through every append (tests/low-volume); reads always flush first |
| `RETENTION` | `{}` | replace | Per-stream raw retention in days, applied by `manage.py sweep_eventstore`. A stream not named here is kept for ever and reported by `stapel_eventstore.I004` (Info); `{"audit": None}` keeps it on purpose. `stapel_eventstore.I005` (Info): events more than two days past their limit exist, nothing runs the sweep (`get_eventstore_beat_schedule()` in `stapel_core.django.eventstore.beat`, or cron) |
| `RETENTION_ROLLUP` | `{}` | replace | Per-stream rollup retention in days (raw ≠ rollup) |
| `PARTITION_PERIOD` | `"month"` | replace | PG time-partition granularity (`month`/`day`); structural only off PostgreSQL |
| `AUDIT_STREAMS` | `[]` | replace | Streams `manage.py audit_trail <person>` reads for one person's cross-module history; empty = discover by the `audit`/`*.audit` naming convention (a deployment that ROUTES an audit stream to another backend lists it here — discovery cannot see across backends) |
| `CLAIM_RETENTION_DAYS` | `7` | replace (env `CLAIM_RETENTION_DAYS`) | How long an event id claim is kept; pruned by `manage.py sweep_eventstore`. Must cover the senders' re-send window (the analytics ingest refuses events older than its `MAX_EVENT_AGE_SECONDS`, 7 days) |

`BACKEND`/`ROUTES` decide which store code runs and where a stream lands —
generic names, so `AppSettings(no_env=…)` blocks a stray same-named env var
from silently rerouting a stream (same guard as netintel `PROVIDER`).

Default `PostgresEventStore` (`stapel_core.django.eventstore`, in
`COMMON_INSTALLED_APPS`): append-only `EventRecord` `{stream, ts, payload
jsonb, project/task/container nullable}` + `EventRollup`. On PostgreSQL the
raw table is time-partitioned by `ts` (`django/eventstore/partitions.py` SQL
generators; `manage.py eventstore_partition [--dry-run] [--periods-ahead N]`
creates upcoming partitions idempotently; the parent-table conversion —
`partitions.parent_ddl` — is a one-time ops/RunSQL step). **On the SQLite
minimal profile it degrades to one plain table with no partitions** — same
rows, same API; the partition command reports skipped rather than erroring.
Rollup aggregation runs in Python so it is identical on every engine (pushing
the GROUP BY into SQL / ClickHouse is the scale-out optimization). ClickHouse
is the documented evolution point — the ABC already permits it; it is **not**
implemented here (add a backend, flip `BACKEND`/`ROUTES`). Consumers (Studio
steel thread): LLM-call ledger with the five-component usage split, gateway
audit (SN-4), delivery logs.

#### Write-time de-duplication (claim table)

Senders deliver at least once and re-send with the same event id when an
answer is lost. `append_unique` stores such a re-send at most once:

- **Why not a unique key on the event table.** On PostgreSQL the event table
  is partitioned by `ts`, and a unique index on a partitioned table must
  include the partition key. `ts` is not stable across a re-send (an ingest
  replaces a client clock running ahead with server time), so `UNIQUE
  (stream, source, event_id, ts)` misses exactly the duplicates it is for.
  And event writes are buffered: the INSERT runs later, in another thread,
  where a conflict cannot be reported to the sender.
- **The claim table.** `EventIdClaim` (`stapel_eventstore_eventidclaim`,
  unpartitioned): `UNIQUE (stream, source, event_id)` plus an index on
  `claimed_at` for the prune. One `INSERT … ON CONFLICT DO NOTHING
  RETURNING` per batch (≤1000 keys per statement), the same SQL on
  PostgreSQL and SQLite ≥3.35; other engines raise `NotImplementedError`.
  Keys are inserted sorted, so two batches with overlapping keys take their
  row locks in one order and cannot deadlock. A key part longer than 255
  characters is refused, never truncated (two truncated ids would merge).
- **Atomic with the append.** The claim and the INSERT of the newly claimed
  events run in one transaction on the claim table's database; those events
  are written through, not buffered. Inside a caller's `transaction.atomic()`
  it joins that transaction (an outbox emit next to it commits with it). A
  crash before the commit leaves neither claim nor row, so the re-send is
  stored; a crash after it leaves both, so the re-send is a duplicate. A
  claim never outlives its event (`tests/test_eventstore_claims_postgres.py`
  SIGKILLs a writer between the two statements). A stream `ROUTES`d to a
  backend outside that database is written inside the transaction before
  the claims commit: never lost, but a crash between that write and the
  commit stores the re-send again (at-least-once there).
- **Concurrency.** Two transactions claiming one key: the second waits on
  the unique index and gets it back as a duplicate when the first commits,
  or claims it when the first rolls back. Opposite key orders from two
  processes cannot deadlock (keys are inserted sorted; a test runs the race
  from two processes, and the same race without the sort deadlocks).
- **Isolation.** Claims assume READ COMMITTED (Django's default). Under
  REPEATABLE READ / SERIALIZABLE the waiting transaction gets a
  serialization failure (SQLSTATE 40001) instead of a duplicate: when
  `append_unique` owns the transaction it retries once (the retry reports
  the duplicate); inside a caller's `atomic()` the error propagates and the
  caller re-runs its transaction.
- **Where it runs.** PostgreSQL or SQLite 3.35+; elsewhere `append_unique`
  raises `NotImplementedError` before any SQL and `claims_supported()` is
  False (`stapel_eventstore.W001` at boot). The one-transaction guarantee
  needs `EventIdClaim` and `EventRecord` on the same database
  (`stapel_eventstore.W002` when a router splits them).
- **Cost** (PostgreSQL 16, local, median): a 20-event batch 1.4 ms written
  through with its claims vs 1.2 ms for the bare INSERT; a 500-event batch
  14 ms vs 8.3 ms; an all-duplicate batch 0.9 ms / 4.9 ms (claim only, no
  INSERT). Storage: one short row per stored keyed event for the retention
  window.
- **Retention.** `sweep_eventstore` deletes claims older than
  `CLAIM_RETENTION_DAYS` (default 7) — schedule it (cron / beat, daily);
  unscheduled, the table grows without bound and
  `stapel_eventstore.W003` fires once claims older than twice the window
  exist (one `EXISTS` on the `claimed_at` index). After the window the same key is
  accepted again — a sender re-sending older events must be refused by its
  own age rule (analytics: `too_old`).
- **No backfill.** The migration (`0002_eventidclaim`) creates an empty
  table and does not touch the event table, so it is safe on a large one;
  duplicates stored before it stay until the stream's retention removes
  them.

### JWT credential seam — who may receive tokens (`django/jwt/`)

Three named choke points, and every path in the package goes through one of
them. This is the seam a security fix edits; a caller-side check is not a fix
here, because the next caller will not have it.

| Choke point | Owns | Refuses |
|---|---|---|
| `jwt_provider` (`django/jwt/provider.py`) | ALL minting: `create_tokens(user)`, `create_tokens_from_data(data)`, `refresh_access_token(token)` | a revoked jti, a user-level ban (`is_user_blacklisted`) — before the mint, never after; the session authority's `register_refresh_check` before a mint-from-refresh and `register_access_observer` (records the minted access token on its session) after it |
| `revocation_cache()` (`core/revocation_store.py`) | the ONE key namespace all three revocation facts are written to, shared by every peer service | nothing itself — it is what makes the others reach across services (0.39.0; mechanism generalized into `core/fleet_cache.py` in 0.45.0) |
| `fleet_cache()` (`core/fleet_cache.py`) | the mechanism under every namespace that must be shared rather than per-service — revocation and verification grants today | nothing itself — it is what stops a per-service `KEY_PREFIX` turning fleet state into a per-service illusion (0.45.0) |
| `is_user_tombstoned()` (`django/jwt/tombstone.py`) | "this uid was deleted at the issuer" — consulted on BOTH halves of the gate: authentication (consumer mode) and re-mint (unconditionally) | a deleted account, for at least the refresh-token lifetime (0.40.0/0.41.0) |
| `account_refusal()` (`django/jwt/guard.py`) | "may this account act here", for a token, a refresh token and the Django session of a request; the two resolvers below and `JWTAuthMiddleware` ask it | in this order: a token whose own `is_active` claim is present and not true, a banned user, a **tombstoned** uid (consumer mode, and every re-mint), a uid deactivated at the issuer (consumer mode), a local row that is inactive or has the erased username `deleted-<32 hex>` |
| `load_user_by_uid` (`django/jwt/utils.py`) | the re-mint identity on EVERY refresh path | what `account_refusal()` refuses, a deleted user |
| `get_or_create_user_from_jwt` (`django/jwt/utils.py`) | the principal every authentication path resolves — middleware, DRF class, `JWTAuthBackend`, channels | what `account_refusal()` refuses, an unresolvable user |
| `request_session_id()` / `request_token_claims()` (`django/jwt/claims.py`) | which issuer session a request belongs to: the `sid` claim (`SESSION_CLAIM`) of the access token `request.user` came from, re-verified through `jwt_provider.validate_token`; mint-from-refresh carries `sid` from the refresh token, never from the loader (0.99.4) | a token that fails validation, a token of another user than `request.user`, a refresh token as bearer, a malformed claim — all read as `None` (no claim), which callers treat as "token predates the claim" |
| `jwt_cookie_names()` (`django/jwt/utils.py`) | the ONE resolution of `JWT_COOKIE_NAME`/`JWT_REFRESH_COOKIE_NAME` — HTTP extractor, `set_jwt_cookies`, config loader, both logout views, the CSRF-exemption middleware, the published OpenAPI scheme, and the Channels handshake (0.44.2) | nothing itself — it is what stops one half of the stack setting a cookie the other half never reads |

**Only a token we signed can be revoked** (0.40.0). `blacklist_token()` used
to take its `jti` from an *unverified* decode, so anyone who could observe a
victim's token — any component that logs or forwards one — could mint an
unsigned JWT carrying that `jti` and POST it to the unauthenticated logout
endpoint, killing the victim's live session. The decode now verifies.

**A browser cannot set a header on `new WebSocket()`** (0.44.1). The Channels
handshake extractor (`django/jwt/channels.py`) read only the `Authorization`
header, the `Sec-WebSocket-Protocol` subprotocol and `?token=`. HTTP
authenticates with an httpOnly JWT **cookie**, and there was no cookie branch —
so every real browser handshake closed 4401, the client read that as a
permanent refusal, and the product polled instead. The socket was built,
mounted, proxied and smoke-tested; the smoke test sent a header a browser can
never send, so it proved nothing about the only path that matters. The cookie
is now the fourth channel, tried **last** (an explicit credential always
wins), with names resolved through `utils.jwt_cookie_names()` — the ONE
resolution the HTTP side uses, so the socket cannot read a cookie HTTP never
sets. The refresh cookie is honoured too, gated on `JWT_REFRESH_ALLOWED` and
re-minted through `load_user_by_uid`; the fresh token lands in
`scope["stapel_refreshed_access_token"]` because a handshake has no response
to set a cookie on.

**The cookie answers only a handshake that offers nothing else** (0.109.5). An
offer that cannot be read closes 4401 instead of continuing with the cookie:

| Handshake, with a valid cookie beside it | Answered on |
|---|---|
| `Authorization: Bearer <jwt>`, `["bearer", "<jwt>"]`, `"bearer.<jwt>"`, `?token=<jwt>` | the token; 4401 when it is invalid |
| `Authorization: Bearer` without a token; a JWT under another scheme or none (`Token <jwt>`) | 4401 |
| a recognized scheme without a token after it: `["bearer"]`, `["<jwt>", "bearer"]`, `"bearer."` | 4401 |
| a JWT without a recognized scheme: `["<jwt>"]`, `["auth", "<jwt>"]` | 4401 |
| `?token=` empty, or with the query channel off; `?access_token=` empty or holding a JWT | 4401 |
| any other `Authorization` header (`Basic`, `Digest`, `Negotiate`, empty), subprotocol (`["graphql-ws"]`) or query parameter | the cookie |

A readable token in another channel is still used.

**And a cookie on a socket is ambient authority, so it needs an origin
allowlist** (`django/jwt/ws_origin.py`, 0.44.1). The browser attaches the
cookie to a handshake started by *any* page, and WebSockets are protected by
neither the same-origin policy nor CORS. The cookie branch alone would have
been Cross-Site WebSocket Hijacking, so the guard ships in the same release
and **fails closed**: no allowlist means every cookie handshake is refused
(close 4403), because an empty allowlist is a misconfiguration, not a
wildcard. Declared as `STAPEL_WS_ALLOWED_ORIGINS`, with
`STAPEL_REALTIME["ALLOWED_ORIGINS"]` read as a fallback so a realtime host
declares its origins once. Only the cookie is gated — a header, subprotocol or
`?token=` cannot be produced by a page that has never seen the token, and
gating them would refuse every service-to-service and native client. Boot
gates: `stapel_core.jwt.E001` (security-critical, unsilenceable — cookie WS
auth reachable with no allowlist) and `stapel_core.jwt.E002` (an entry that
can never match an `Origin`). `stapel_chat.E014` states the same fact at its
layer and reads the same list, so the two verdicts agree by construction;
consumers should delegate to `ws_origin.websocket_origin_allowlist()` and
`ws_origin.cookie_websocket_auth_reachable()` rather than re-read settings.

**`scope["stapel_claims"]` carries `exp` and `iat`.** These are integers,
copied from the verified payload by `jwt_provider.validate_token`, so a socket
consumer can close itself when the credential it was admitted with expires.
`jti` and `token_type` stay stripped. Minting overwrites `exp`/`iat`, so a
token built from these claims gets its own. Core has no claims-based expiry
helper; the `is_token_expired`/`is_near_expiry` helpers take the token string.

**The sweep behind that fix** (`tests/test_ws_credential_sweep.py`, 0.44.2)
proves what the per-case tests cannot — the *absence* of a second door, which
is the half that let the original defect live for months. It asserts that
every source the extractor can report is classified ambient or not (so a fifth
credential channel cannot be added without deciding whether the origin gate
applies to it), that the handshake and the HTTP extractor agree on the cookie
name under a **renamed** setting (the default proves nothing — both halves used
to hardcode the same literal), and that no other module in the package either
resolves that name from settings or reads a credential off an ASGI scope.

**A cookie is a browser credential, session or JWT** (0.40.0).
`CsrfExemptAPIMiddleware` counted only the JWT cookie, so an `/api/` request
authenticated by Django's **session** cookie alone — which every browser that
ever logged in holds, because the JWT middleware calls `login()`, and which
DRF's `SessionAuthentication` accepts on its own — was blanket-exempted from
CSRF on every mutating endpoint. It now counts both; a request with no cookie
at all stays exempt, because there is nothing to forge.

**The origin rule for cookie sessions** (`django/jwt/authentication.py`,
switch `STAPEL_JWT_COOKIE_CSRF`, default off). A request authenticated by a JWT
cookie proves its origin with `X-Requested-With: XMLHttpRequest`, or with an
`Origin` (absent one, a `Referer`) of the request's own host or of
`CSRF_TRUSTED_ORIGINS`; otherwise it is answered 403.

| Function | Methods | Use |
|---|---|---|
| `enforce_cookie_csrf(request)` | all but GET, HEAD, OPTIONS, TRACE | raises DRF's `PermissionDenied`; for a host's own cookie authenticator |
| `enforce_cookie_origin(request)` | every method | the same for an endpoint that changes state on `GET` (0.109.4) |
| `cookie_csrf_proof_ok(request)`, `cookie_origin_proof_ok(request)` | as above | the predicates; a plain Django view asks them and answers 403 itself |

None of the four is gated by the switch, and none looks at the credential:
call them for a request authenticated by a cookie. The switch makes core apply
the rule by itself (0.109.4: to both cookies):

| Cookie | What the rule does |
|---|---|
| the access cookie | `JWTCookieAuthentication` answers a write without the proof 403 |
| the refresh cookie (`JWT_REFRESH_ALLOWED`) | a write without the proof is handled by `JWTAuthMiddleware` as a request without that cookie: nobody is signed in from it, no access token is minted or renewed. Nothing is refused on its account. A view that requires a user and gets none answers 401 where its first authenticator is `JWTCookieAuthentication` and no access cookie is sent, and 403 where the first authenticator is `SessionAuthentication` or an access cookie is sent too |
| a cookie of a WebSocket handshake | the origin allowlist (`django/jwt/ws_origin.py`), whatever the switch says |

A bearer header needs no proof, unless an access cookie comes with it: the
cookie is read first, so it is the credential. A view that reads the refresh
token itself, from the body or from the cookie, decides about it itself.
Core's own `JWTRefreshView` and `JWTLogoutView` follow the rule when the refresh
token comes from the cookie, and answer a write without the proof 403. This
includes the admin logout built on the latter. There a write that sends the
refresh cookie needs the proof whatever else it carries, except a valid bearer
header of the user whom all JWT cookies of the request name: the refresh cookie,
and the access cookie if there is one, hold a valid token of that user. When the
bearer or one of these cookies is invalid, expired, revoked or of another user,
the proof is needed. Django's own CSRF check is separate and unchanged. As
before, on a service with `JWT_REFRESH_ALLOWED` the middleware removes the JWT
cookies of a request that carries a revoked token or a token of a deactivated
account, also when one of these views answers it 403; it skips paths that
contain `/logout/`.

A view whose answer must not carry a renewed cookie calls
`withhold_token_cookies(request)`
(`django/jwt/utils.py`), the public name of the request attribute
`_jwt_skip_cookie_update`; setting the attribute keeps working.

`stapel_core.jwt.W005` (Warning, tag `stapel_jwt_cookie`) reports a service that
accepts JWT cookies while the switch is off: a cookie name is set, and
`MIDDLEWARE` or DRF's default authentication classes contain core's JWT class or
a subclass. To keep it off on purpose, list the id in `SILENCED_SYSTEM_CHECKS`
with the reason written next to it; under `check --fail-level WARNING` list
`stapel_core.check_guard.W001` too, which otherwise reports the silenced id.

**Minting from credentials happens in exactly one view.**
`JWTCookieLoginView` (`django/jwt/login_views.py`) is the admin login form —
its template is `admin/login.html` — and it is **staff-only, not
configurable**: `get_form_class()` resolves to Django's
`AdminAuthenticationForm` (lazily, so importing the module before
`django.setup()` still works) and `form_valid()` independently refuses a
non-staff user before `login()` and before `create_tokens()`. Both, because
either alone is a bypass: a subclass naming its own `authentication_form`
would defeat the first, and the first alone would let a permissive form
report success and strand the user. A deployment that needs a **non-admin**
cookie login writes a different view — a setting that can switch a staff gate
off is a staff gate that is off in whichever environment nobody audited.

**Refreshing re-reads the database, everywhere — by default.**
`jwt_provider.refresh_access_token(token)` uses `load_user_by_uid` unless the
caller passes something else; `None` still means "re-mint from the token's own
claims" but now has to be typed out. A refresh token lives
`JWT_REFRESH_TOKEN_LIFETIME` (7 days by default), so re-minting from its own
claims resurrects a staff role revoked in between (AS-2 REPLACE) and
re-credentials a closed account. Making the loader opt-in meant every consumer
call site was one forgotten argument away from that; from 0.39.0 the safe
behaviour is what you get for free, in core AND in every consumer.

**Revocation is fleet-wide, not per-service** (`core/revocation_store.py`,
0.39.0). Both blacklists used to write through `django.core.cache.cache`, and
Django builds the real key from the *deployment's* `KEY_PREFIX` — which every
service sets differently, on purpose. Sharing one Redis is not sharing a
namespace: `auth` wrote `auth:1:jwt_blacklist:<jti>` while `profiles` looked
for `stapel_profiles:1:jwt_blacklist:<jti>`, so a revoked token kept working
everywhere except where it was revoked. `revocation_cache()` borrows the
deployment's cache connection (same backend, same `LOCATION`, same `OPTIONS`)
with `KEY_PREFIX`/`VERSION` forced to fleet values, so every peer computes the
same key on every backend. In 0.45.0 that borrow-and-force step moved to
`core/fleet_cache.py` — verification grants turned out to have the identical
defect, and the answer to a second instance is the same mechanism, not a
second one. `revocation_store.py` keeps the revocation-specific half (which
namespace, which alias) and its public API is unchanged.

```python
# both optional; if you change either, change it in EVERY peer service
STAPEL_JWT_REVOCATION_CACHE = "default"                  # alias to borrow
STAPEL_JWT_REVOCATION_NAMESPACE = "stapel_revocation"    # the shared prefix
STAPEL_JWT_TOMBSTONE_TTL = 1209600  # optional; never below JWT_REFRESH_TOKEN_LIFETIME
STAPEL_JWT_SHADOW_IDENTITY_CONFLICT = "keep_both"   # or "rekey" (legacy, destructive)
STAPEL_JWT_SHADOW_REFUSAL_TTL = 60                  # seconds a refused shadow row is remembered; 0 = off
```

System checks (tag `stapel_blacklist`): `stapel_core.revocation.E001` — the
named alias is absent and there is no `default`, so bans are written nowhere;
`W004` — the alias is absent but `default` exists; `W003` (security-critical)
— a non-default namespace, which is legitimate for two fleets on one store and
is the original defect if it is one service's local opinion; `E002`
(security-critical) — a tombstone TTL shorter than the refresh lifetime. Plus the existing
`stapel_core.blacklist.W001` (fail-open hatch) and `W002` (LocMem, so
revocation is per-worker).

**Deletion is a fact, not a moderation action** (`django/jwt/tombstone.py`,
0.40.0). A consumer-mode verifier (`JWT_CREATE_USERS_FROM_TOKEN=True`) exists
to materialise a local row for a user it has never seen, and it cannot tell
that case from "a user I deleted" — both surface as `DoesNotExist`. So the
issuer publishes a **tombstone** keyed `user_deleted:<uid>` into the shared
revocation namespace, written by a `post_delete` receiver on
`AUTH_USER_MODEL` (connected in `CommonDjangoConfig.ready`) rather than by a
caller who must remember — cascades, `manage.py shell`, the admin and GDPR
erasure jobs are all covered. Consumer-mode verifiers consult it before a
local row is read, created or updated; only the token's own `is_active` claim
and the user ban are looked at earlier. Issuer mode does not read it there,
because on the authentication path the local database *is* the account.

**Both halves of the gate, not just authentication** (0.41.0). `load_user_by_uid`
— the re-mint loader every refresh path passes — consults the tombstone too,
and **unconditionally**, unlike the authentication check. A consumer-mode
service holds a shadow row for a user the issuer has since deleted, so the row
is still there and the query still finds it: without this, that service
re-minted a fresh access token for a deleted account. The token was refused at
authentication, but "harmless because of a check somewhere else" is the shape
that stops being true after one refactor, and a second path to a guarded action
that skips the choke point is this seam's entire failure history. It is not
gated on `JWT_CREATE_USERS_FROM_TOKEN` because a guard that reads a mode flag
has a config-shaped bypass, and the misconfiguration it closes —
`JWT_REFRESH_ALLOWED=True` on a consumer-mode service — happens precisely
because settings get copied between services. The cost is one cache read per
refresh (bounded by the access-token lifetime, not per request), and no new
failure mode: the refresh path already fails closed on an unreachable store via
the user-ban check.

Four key spaces, deliberately distinct, so the four questions never answer
each other's: `jwt_blacklist:<jti>` (is this token revoked), `user_blacklisted:<uid>`
(is this person banned), `user_deleted:<uid>` (is this account gone),
`user_deactivated:<uid>` (is this account suspended).

TTL derives from the longer of the deployment's own `JWT_REFRESH_TOKEN_LIFETIME`
and `SESSION_COOKIE_AGE`, so lengthening either lengthens tombstones
automatically (`W005` warns when an explicit value is shorter than the session);
`STAPEL_JWT_TOMBSTONE_TTL` may raise it and is **clamped**, never obeyed,
below the refresh lifetime. `stapel_core.revocation.E002` refuses a boot that
configures it shorter — a tombstone that ends before the credential does is
not a trade-off, it is an unclosed hole with a number on it.

All four revocation reads fail **CLOSED** on an unreachable store, flipped
together by the single `STAPEL_BLACKLIST_FAIL_OPEN` hatch. For the tombstone
that means a consumer-mode service loses availability while its cache is
down, rather than a deleted person losing their deletion.

**Deactivation is a fact too, and it reaches the peers** (`django/jwt/deactivation.py`, 0.43.0).
Measured on a deployed fleet at 0.41.0: `is_active=False` at the issuer, same
unexpired token — the issuer answered 401 and every consumer-mode peer kept
answering 200. Two causes, either sufficient. The `is_active` claim was
replayed onto the local shadow row **before** the `is_active` gate read that
row, so a token minted while the account was live asserted `is_active: true`,
reactivated the row, and passed the check it had just satisfied — a gate a
credential can satisfy by asserting its own conclusion is not a gate. And
nothing published the change, so a peer would have learned of it only at the
next mint, or never.

Now: a `post_save` receiver on `AUTH_USER_MODEL` (connected in
`CommonDjangoConfig.ready`, like the tombstone) publishes `user_deactivated:<uid>`,
consumer-mode verifiers consult it before a local row is read or written, and
**the `is_active` claim no longer moves the local column in either direction**.
The claim itself is judged first and only against the token: present and not
true, it refuses the token in every mode, whatever the store holds; true or
absent, it decides nothing. In
consumer mode that column now records only what *that* service decided
locally, which a bearer token may not overrule; fleet-wide lifecycle lives in
the key space. Issuer mode does not read this key or, on a request, the
tombstone: its database is the account. It does read the user ban, for a token
and for a Django session alike, so a request that carries only a session costs
one cache read at the issuer and up to three in a consumer.

**Reactivation lifts the record, and that is the deliberate difference from
the deletion tombstone.** `lift_tombstone` exists only for an operator who
deleted the wrong row, because every automatic reason to lift a tombstone is a
way for a token to undo a deletion. That operator now gets a `DropReport`
instead of `True`-if-it-did-not-raise (0.47.0): the person they are restoring
stays locked out fleet-wide if the lift found nothing, and until 0.47.0 nothing
said so. Suspending and restoring an account is an
ordinary, repeatable operation, so the same receiver deletes the key on
`is_active=True`, for an existing user. Creating one lifts nothing: an id that
was deactivated before stays refused until it is saved active again or
`lift_deactivation(uid)` is called. Do not copy the tombstone's no-automatic-lift rule here by
analogy.

Only the authoritative store publishes: the receiver returns early in consumer
mode, because a peer broadcasting its own shadow row's state could *lift* the
issuer's deactivation — the same failure, inverted. The one hole the receiver
cannot close is `User.objects.filter(...).update(is_active=False)`, which emits
no signal; call `deactivate_user(uid)` alongside it.

**Not yet closed** (0.40.0, listed so it is not rediscovered as news):
refresh tokens are neither **rotated** nor **bound to a tracked session row**,
so "log out everywhere" depends entirely on the blacklist and a stolen
refresh token is usable for its full lifetime by whoever holds it. That is a
dedicated wave, not a patch — it needs a session table, an issuing seam that
writes to it, and a migration path for tokens already in the wild. Also:
`JWT_CREATE_USERS_FROM_TOKEN=True` remains a staff-minting primitive by
design (default off) — the tombstone closes resurrection, not elevation; the
staff claim is still authoritative in that mode by construction.

**Event-driven shadow rows are insert-only** (`django/users/shadow.py`).
`ensure_shadow_user(user_id, payload)` is what an event handler calls before
writing a row with a foreign key to `users`. It never goes through
`get_or_create_user_from_jwt`, because that function syncs flags onto an
existing row (and, under `rekey`, deletes rows on a collision). Its single
write is `create_shadow_row(uid, identity)`: one INSERT with `is_staff`,
`is_superuser` and `staff_roles` cleared. If the id was inserted by somebody
else first, that row is returned untouched; the id is re-read after every
failed INSERT and before any refusal, so an account whose row exists is never
refused. A username held by another id gets the reserved name under
`keep_both` (table below). Any other collision, or a username collision under
`rekey`, raises `ShadowUserConflict` and deletes nothing. `ensure_shadow_user`
reports that as `None`. The tombstone and deactivation gates run first, and in
authoritative mode it returns `None`.

**What a token may write on an existing row** (`django/jwt/privileges.py`,
`TOKEN_FIELDS`, 0.107.5). Every column the token sync writes is in that table;
a test walks the writer and fails on one that is not.

| Column | Rule | Meaning |
|---|---|---|
| `is_staff`, `is_superuser`, `staff_roles` | not from an older token | raised only by a token newer than the issuer's record; lowered by any |
| `is_anonymous`, `auth_type` | one way | guest to registered, never back (next section) |
| `email`, `phone` | informational | an outdated value may be written, and the next token or event corrects it |
| `is_active`, `username`, verified flags, names, all others | not written | |

**Lowering a privilege reaches the copies.** After a `save()` of the user that
may have changed a privilege, the issuer publishes what the account holds now,
with the time, as `user_privileges:<uid>` in the shared revocation store
(`post_save` in issuer mode, after commit; kept as long as a deactivation
record). A token issued at or before that time is believed only as far as the
record goes: on the row, in the `staff_roles` claim the access layer reads,
and so in the admin, `IsAdminUser` and the websocket scope of that same
request. A later token is believed as sent, so a promotion still reaches a
service that installs no projection. Only a token that asserts a privilege
costs the one extra store read. `User.objects.filter(...).update(is_staff=False)`
sends no signal: call
`stapel_core.django.jwt.privileges.publish_privileges(uid)` after it, once it
is committed. A `save(update_fields=[...])` that names only the column behind a
computed privilege does not publish the record either: call
`publish_privileges(uid)` as after `update()`. Without a record (an issuer
older than 0.107.5, a flushed or unshared store) a token is believed as before. An unreachable store follows
`STAPEL_BLACKLIST_FAIL_OPEN`.

**Upgrade order.** The issuer and the services with copies work together in
either order; each protection starts when the services it needs run 0.107.5 or
later. Prefer the services with copies first, or one deploy. Ending the
sessions of a closed account needs only the service with the copy. Keeping a
lowered privilege lowered needs both sides; until then an earlier token is
believed as before. Start repairing guest flags (steps 2–4 of 0.107.5 in the
CHANGELOG) only when the issuer and all services with copies run 0.107.5 or
later. Services with copies that use stapel-auth need stapel-auth 0.57.3 or
later: earlier releases' account events are applied under the token rule.

`STAPEL_JWT_TOKEN_MAY_RAISE_PRIVILEGES = False` makes events the only source
that raises privileges; a token then only lowers them, on a new copy too. It is
for a service whose projection passes `source="event"`. The default is `True`,
because a service without a projection would never learn of a promotion.
With `False`, a copy lowered by an older token, or by one failed read of the
privileges record, is not raised by a newer token: it stays lowered until the
next event for the account. The setting suits only a deployment where account
events reach the service reliably.

**Who writes `is_anonymous` and `auth_type`** (`django/jwt/utils.py`,
`_sync_guest_fields`, 0.107.5). A token repeats what was true when it was
issued, and a guest's token outlives the guest's sign-up. An event is the
issuer's own statement. The writer is the same for both, so the caller says
which it is: `get_or_create_user_from_jwt(payload, source="event")` in a
projection handler; the default is `"token"`.

| Stored row | Stated | token, consumer mode | token, issuer mode | `source="event"` |
|---|---|---|---|---|
| guest | registered | written | not written | written |
| registered | guest | not written | not written | written |
| not known yet | either | written | not written | written |
| any | neither field | not written | not written | not written |
| inactive or erased | any | not written | not written | not written |

Consumer mode is `JWT_CREATE_USERS_FROM_TOKEN = True`, issuer mode is anything
else: the setting that already decides the staff columns. `is_anonymous`
decides what is stated; without it `auth_type` does (`"anonymous"` is a
guest); a null is an absent field, and `false` next to an empty `auth_type`
states nothing (it is an unknown copy, read raw by another service). The other claims of the same token are
applied as before. When nothing changes there is no `save()`.

**Is this account a guest?** `stapel_core.django.users.guest_status(user)`
answers `True`, `False`, or `None` when this service has not been told. The
`is_anonymous` column cannot say the third: it is a boolean with the default
`False`, so a copy created by an event that carries only an id reads
"registered" there. **A limit (money, quota, access) asks
`guest_status(user) is not False`, not the column: `None` is limited like a
guest.** This does not limit a registered person in a request: the middleware,
the DRF authentication and the channels middleware apply the token before any
later middleware, permission, throttle, view or consumer runs. `None` is met by:

- a background job or an event handler, before the account's first token or
  `user.created` / `user.updated` event here;
- a middleware installed before `JWTAuthMiddleware`, or a path that middleware
  skips, when it loads the user itself;
- a delegated token (`django/jwt/delegation.py`), which reads the row and
  never writes it;
- a token without `is_anonymous` and `auth_type` (none that core's serializer
  makes from a known account).

So pass the flag at creation: every caller of `ensure_shadow_user` hands over
`is_anonymous` whenever its event carries it, and an event that makes other
services create a copy should carry it.

| Copy created | `is_anonymous` | `auth_type` | `guest_status` |
|---|---|---|---|
| with the flag, on any path | as stated | as stated; `"anonymous"` or the default when absent | `True` / `False` |
| with `auth_type` alone | derived from it | as stated | `True` / `False` |
| with neither, on any path | `False` | `""` | `None` |
| before 0.107.5, by id alone | `False` | `"email"` | `None`, recognised by its shape |

The empty `auth_type` is the marker; there is no migration. The first
statement fills it. The last row of the table is recognised by the default
username of its own id (`user_<hex12>`), `auth_type` `"email"`, no email and no
phone. An older copy created with an email or a username but without the flag
is not recognisable and reads `False`.

**Operator notes (consumer mode).** (1) An account whose username another
local row holds gets a second row named `shadow_<32 hex of its id>`; the
other row is never touched. (2) An email or phone another row holds under a
host unique index is a refusal: no row, the token authenticates nobody, the
event handler gets `None`; an existing row keeps its stored value and still
authenticates. (3) Each conflict logs one `shadow_identity_conflict` line with
`other_id=` (the holder) and the repair command, never a value. (4) A refusal
is remembered per service for `STAPEL_JWT_SHADOW_REFUSAL_TTL` seconds (default
60) and forgotten as soon as the holder no longer holds the value. (5)
`ensure_shadow_user` only inserts. (6) The token sync writes only the
concrete columns whose claim changed, and a demotion always lands, even when
the email or phone cannot be written. (7) `manage.py rekey_shadow_user`
repairs a restored database: dry run by default, listing every reason
`--apply` would refuse; it moves foreign-key rows and what registered
re-pointers move with one UPDATE per relation (no `save()`, no
`post_save`; `RevisionMixin` rows get new revisions; `post_repoint` after
commit), and lists what it cannot see. (8) A merge keeps the live row's
privileges, password, `is_active` and identity and takes the old username
(unless it has the reserved shape or is the name of an erased row); a fresh move carries no privileges or
password unless asked; an inactive old row needs an explicit choice. (9) The
move waits at most `--lock-timeout` seconds (default 10, PostgreSQL) for a row
lock; a lock timeout or deadlock changes nothing and says a re-run is safe.
(10) A mistyped or empty `STAPEL_JWT_SHADOW_IDENTITY_CONFLICT` refuses the
worker at boot (E003). (11) `shadow_<32 hex>` is reserved: the validator
refuses it in any letter case and after NFKC normalisation, and no id takes
another id's reserved name; before upgrading, check for rows whose username
has the reserved shape but whose hex is not their own id (query in the
CHANGELOG). (12) Validated claims carry `exp` and `iat`. Details below.

**Token-seam identity collisions** (`STAPEL_JWT_SHADOW_IDENTITY_CONFLICT`,
`django/jwt/utils.py`). The token seam, `get_or_create_user_from_jwt`, inserts
first, with every claim (phone included) in one savepoint. This setting
decides what happens when that INSERT collides with ANOTHER local id's
username, email or phone. It applies to every caller of the seam, including
event projections that apply issuer claims through it.

| Collision with another id | token seam, `"keep_both"` (default) | token seam, `"rekey"` | event path (`ensure_shadow_user`), `"keep_both"` | event path, `"rekey"` |
|---|---|---|---|---|
| username (compared after NFKC normalisation) | new row under `shadow_<32 hex of the id>` (guests too); the other row untouched | other row deleted (with its cascades), re-created under the token's id | new row under the same reserved name; the other row untouched | `None`, nothing deleted |
| reserved name also held by another id | refused (`ShadowUserConflict`), nothing deleted | n/a | `None`, nothing deleted | n/a |
| email or phone (host unique index) | refused, nothing deleted, no row left behind | email: other row deleted and re-created; phone: see below | `None`, nothing deleted | `None`, nothing deleted |
| primary key (first-contact race, or the row appears while the seam decides) | re-read and sync the winner's row | same | re-read, returned untouched | same |

The event path never deletes in either mode. Under `"rekey"` the token seam
keeps its original order: the phone is written after the INSERT, outside its
savepoint, so a phone held by another row leaves the new row in place without
the phone and that request unauthenticated (inside a caller's transaction the
failed UPDATE breaks that transaction, as it always did); the next request is a primary-key
hit whose sync keeps the row's phone (see "A sync that collides").

**The reserved name.** `shadow_` followed by the 32 hex digits of the id. The
deterministic default for a payload without a username is `user_<hex16>`
(`user_<hex12>` before 0.107.5; `anon_<hex12>` for a guest); the reserved name is used only when that name,
or the payload's username, belongs to another row. `StapelUsernameValidator`
refuses `shadow_<32 hex>` in any letter case, and a value whose NFKC form
(what the user row stores) has that shape, so an issuer that validates
usernames with it cannot register one. Validators run on forms and
serializers, not on `save()`, so existing rows are unaffected. An issuer
that does not run the validator can still hand out such a name; the token
seam and the event path then treat a reserved-shape username that is not
the caller's OWN reserved name as held (`reason=reserved_for_another_id`,
`other_id=` the owning id) and create the row under the caller's own
reserved name. No id can hold another id's reserved name locally, so its
owner is never refused for it. `user_<hex16>`/`anon_<hex12>` are ordinary
registrable names and are not treated this way; when a username-less
event's default name belongs to another row, the reserved name is used.

**A refusal.** The token seam returns `None` with the reason
`shadow row creation failed (ShadowUserConflict)`, so every authentication
path answers "not authenticated", not a 500, and the caller's transaction
stays usable. Each collision logs one line with the stable key
`shadow_identity_conflict`: ERROR for `outcome=refused`, WARNING for
`outcome=fallback_username`. The line carries the field names, `other_id=` (the
holding row's primary key) and a hint naming `manage.py rekey_shadow_user`;
it never carries an email, username or phone, and a conflict is logged
without a traceback or database text (`ShadowUserConflict` is raised `from
None`). Event log lines list the payload's keys, not its values. Every
collision increments `jwt_shadow_identity_conflict_total{mode,outcome}`.

A refused id is remembered per service and path (`token`, `event`) in the
default cache for `STAPEL_JWT_SHADOW_REFUSAL_TTL` seconds (default 60; 0 or
less turns it off; a value that is not a finite number of seconds up to a
week gives the default). The key carries `STAPEL_SERVICE_NAME`, else
`SERVICE_NAME`, else a hash of the default database and the user table
(`shadow.service_discriminator()`), so services sharing a cache without a
`KEY_PREFIX` do not read each other's refusals; an entry this module did not
write is a miss.
The entry records the held fields and the holding ids. A retry inside the
window re-checks them with one primary-key query: while a holder still holds
the value the retry is refused without an INSERT and without a log line above
DEBUG, counted as `outcome=refused_cached`; once none does (resolved by hand,
or the claims now carry another value) the entry is dropped and the retry
proceeds. A refusal with no attributable holder stays for the window. The
memory is consulted only when no row exists, so a row that appears is a
primary-key hit at once. `rekey_shadow_user` clears it for both ids;
`stapel_core.django.users.shadow.forget_shadow_refusals(uid)` clears it by
hand. An unreachable cache means the attempt is made. With a `DummyCache`
default the memory stores nothing and every retry logs:
`stapel_core.jwt.W004` names that (consumer mode only), and the boot
middleware logs it once per worker at WARNING
(`shadow_refusal_memory_inert`).

**A sync that collides.** If a token for an EXISTING row carries an email or
phone another row holds under a host unique index, the save runs in a
savepoint: the row keeps its stored value for the held columns, every other
claim (staff flags and roles included) is written, the other row is never
touched, and the request authenticates. One WARNING per id per refusal window
(`outcome=kept_local_value path=sync`) names the fields and `other_id`.

**The sync writes only what it changed.** `_sync_user_from_jwt` saves with
`update_fields` = the columns whose claim differed (plus the model's
`auto_now` columns) and does not save when nothing differed, so a request
holding a row it read earlier cannot write stale values over a concurrent
change (a merge, an admin edit). Receivers of the user's `post_save` see
those `update_fields`. Only concrete columns are listed (a host model may
expose a claim as a property), and the phone claim is compared in its stored
form (`User.normalize_phone`, E.164). When the email or phone cannot be
written (held by another row, or too long for its column), the staff flags
and roles the claims changed are written alone; a database error other than
a collision still refuses the token.

**Where the mode is checked.** `stapel_core.jwt.E003` (an unknown value; the
seam runs `keep_both`) and `stapel_core.jwt.W003` (`"rekey"` is active) carry
the tag `stapel_shadow_identity`, which is on the worker boot roster. Both
are security-critical, so `SILENCED_SYSTEM_CHECKS` does not mute them. Under
gunicorn/uvicorn E003 refuses the worker (`STAPEL_BOOT_GATES="enforce"`, the
default) and W003 is logged once per worker process at ERROR with the key
`shadow_identity_rekey_active`. `manage.py check` and `stapel_preflight`
report both.

**Repairing a restored database: `manage.py rekey_shadow_user OLD NEW`.** A
service database restored from before an account's issuer id changed holds
the person under OLD. Their first request with NEW meets OLD's username and,
under `keep_both`, gets a second, empty row under NEW. Do not delete that row
by hand: deleting a user row publishes a deletion tombstone, and the live
account is then refused in every service. Run the command instead:

```bash
python manage.py rekey_shadow_user OLD NEW                                   # dry run
python manage.py rekey_shadow_user OLD NEW --apply --merge-into-existing     # NEW has a row
python manage.py rekey_shadow_user OLD NEW --apply                           # NEW has none
```

It moves data, in one transaction. It locks OLD's and NEW's rows (`SELECT ...
FOR UPDATE`, primary-key order; on PostgreSQL a row another connection writes
for OLD meanwhile waits and then fails its foreign key). It creates NEW from
OLD if NEW has no row (every nullable column and the unique text columns of
the user table, from the model and from the database's unique indexes, are
parked until OLD is gone), updates every foreign key, one-to-one and
many-to-many row in this database that references OLD to reference NEW
(CASCADE, PROTECT, SET_NULL, DO_NOTHING alike), runs the registered
re-pointers, asks the deletion collector what deleting OLD would touch
(anything but OLD's own group/permission links aborts the move, naming the
model), deletes OLD without cascading and without a tombstone, and sets
NEW's columns:

| | MERGE (`--merge-into-existing`) | FRESH (NEW has no row) |
|---|---|---|
| `username` | OLD's; NEW's when OLD's has the reserved shape | OLD's; NEW's own reserved name when OLD's has the reserved shape |
| `email`, `phone`, other columns | NEW's | OLD's |
| `first_name`, `last_name`, `avatar`, `bio` | OLD's where NEW's is empty | OLD's |
| `date_joined` / `last_login` | earlier / later | OLD's |
| `is_staff`, `is_superuser` | NEW's (`--carry-privileges`: OR) | false (`--carry-privileges`: OLD's) |
| staff roles, groups, permissions | NEW's (`--carry-privileges`: union) | none (`--carry-privileges`: OLD's) |
| password | NEW's, never carried | unusable (`--carry-password`: OLD's) |
| `is_active` | NEW's, never carried | true; inactive OLD needs `--keep-inactive` or `--activate` |

It aborts with nothing changed, listing table, constraint and counts, when
OLD and NEW both hold the same unique slot of a related table; it never
drops either row. A relation that does not target the user's primary key, a
related model whose primary key is the user link, an unmanaged model, or one
routed to another database is reported as unsupported and aborts the move.
The dry run writes nothing and prints OLD and NEW side by side (username,
masked email, `is_active`, `is_staff`, `is_superuser`, staff roles, usable
password, groups, permission count) with the outcome per column, the
per-relation counts, the registered re-pointers, the collisions, anything
unsupported, and "not moved — check by hand": generic relations and columns
named like a user id (`user_id`, `owner_id`, `author_id`, `created_by*`,
`*_user_id`; a heuristic) with the rows holding OLD's id, then a fixed LIMITS
paragraph. It refuses: issuer mode, ids that are not valid ids, the same id
twice, a missing OLD, an existing NEW without `--merge-into-existing`,
`--carry-password`/`--keep-inactive`/`--activate` on a merge, and a NEW that
is tombstoned, deactivated at the issuer or inactive here unless
`--force-lifecycle` is given. A database failure names the constraint and
table, never values. Everything `--apply` refuses for a reason known in
advance, the dry run prints as `--apply refuses: ...`. On PostgreSQL the
transaction waits at most `--lock-timeout` seconds (default 10) for a lock; a
lock timeout, deadlock or serialization failure changes nothing and says a
re-run is safe. Rows move with one UPDATE per relation: `save()` is not
called and `pre_save`/`post_save` are not sent. A `RevisionMixin` model's
moved rows get distinct new revisions (`MAX+1..MAX+n` under the table's
revision lock), so `get_changes_since(cursor)` returns them, and
`stapel_core.signals.post_repoint` is sent once per relation after commit
(sender: the model; `label`, `field`, `old_id`, `new_id`, `rows`, `using`)
for caches and search indexes. **It re-points rows in THIS service's
database only; every service that holds the person under OLD runs it.**

**Ids the command cannot see: `stapel_core.django.users.rekey`.** A user id
stored without a foreign key keeps OLD's value unless a re-pointer moves it.
Register one from `AppConfig.ready()`; it runs inside the command's
transaction after the foreign keys move, and the dry run prints its count:

```python
from stapel_core.django.users.rekey import (
    register_generic_user_relation, register_user_id_column, register_user_repointer,
)

register_user_id_column(AuditEntry, "actor_id")              # a plain UUID/char column
register_generic_user_relation(Comment, "content_type", "object_id")
register_user_repointer("search-index", count=count_fn, repoint=repoint_fn)
```

`count(old_pk, using)` returns the rows holding OLD; `repoint(old_pk, new_pk,
using)` moves them (`rekey.move_rows(queryset, field, new_value)` is the
revision-aware writer); if either raises, the command refuses naming it. The
same name registered twice with the same callables, or the helpers called
again for the same model and field, is a no-op; another target under the name
raises. A char column registered with `register_user_id_column` matches the
dashed and the 32-hex form of the id; a moved row keeps its form.

### A request conditional on the account — `X-Stapel-Expected-Account` (`django/jwt/expected_account.py`)

A client may name the account it believes it is acting as. A request that is
another account's, or verifiably nobody's, is refused before any view code. A
view runs only for a currently valid identity of the named account. Always on,
no setting.

**Hosts with an authentication class of their own.** The header acts where
requests pass `JWTAuthMiddleware` or `JWTCookieAuthentication`. A class that
does not go through either takes part by one call and one statement; a service
without the middleware then says so in one setting:

```python
from django.contrib.auth import get_user_model
from stapel_core.django.jwt.expected_account import enforce_expected_account

class HostAuthentication(BaseAuthentication):
    checks_expected_account = True          # what the system checks read

    def authenticate(self, request):
        user_id = read_credential(request)  # yours; None when it names nobody
        enforce_expected_account(request, user_id, self)
        if user_id is None:
            return None
        user, _ = get_user_model().objects.get_or_create(pk=user_id)
        return user, None
```

```python
STAPEL_EXPECTED_ACCOUNT_CHECKED = True   # default False; with the shared settings also from the environment
```

- The import stands at the top of the module, also when the class is in
  `DEFAULT_AUTHENTICATION_CLASSES`. A class that DRF loads by name imports
  modules made of views (`tests/test_host_class_imports.py` lists them) inside a
  method.
- Call it on every path and before anything is written: the id first, the row
  after. Pass `None` for nobody: an open view would otherwise run without a
  user.
- Pass the id (a string, an integer, a UUID, or the type of the user key), or an
  instance of the user model (a proxy, a subclass and a lazy user are one).
  Anything else, such as the row of an API client, names no account whatever
  its `pk` or `str()`: with the header it answers 409. A class whose user
  is not a row of the user model passes the id.
- With `self`, a request in which the class recognised nobody is left to the
  later classes of the view when each of them compares or is
  `SessionAuthentication`, which admits only the named account's session. With
  one later class that does not compare it is refused. By the same
  rule `JWTCookieAuthentication` leaves a request to a later class of the
  host's own. Without `self` it is refused at once.
- It raises 409 or 400 as below, or `NotAuthenticated` when the class
  recognised nobody and the request carries a JWT or a Django session of the
  named account.
- An API key or service token class in the same chain makes the same call: a
  key names no account, so with the header it answers 409.
- `checks_expected_account` is a statement about the `authenticate` of the same
  class. A subclass with an `authenticate` of its own repeats it; a subclass of
  `JWTCookieAuthentication` that keeps `authenticate` needs nothing.
- With `JWTAuthMiddleware` installed the middleware compares first, with the
  account it resolves from the JWT or the session: a request signed in only by
  a credential of the host's own is 409 there. The call adds the comparison
  with the user the class signs in.
- A WebSocket middleware of the host's own calls
  `enforce_expected_account(scope, user)` and closes with `close_code` (4409 or
  4400) of the `ExpectedAccountRefused` it raises. A client reads the code only
  when the socket was accepted first; a close before accept is HTTP 403.

**What the flag says.** `true` says that the service understands the header, not
that every address compares. With `JWTAuthMiddleware` a request is compared with
the account the middleware resolves from the JWT or the session; with the
setting it is the host's own statement. The checks cannot judge a view that chooses its
authenticators itself, a plain Django view that identifies the caller itself,
a view with
`authentication_classes = []` that does the same, another URLconf
(`request.urlconf`), or sockets. A host keeps its own protection
for every address it has not tested with another account's id, and in any case
while a check names a class.

**When a client sends it:** on every request made for a signed-in person, reads
and logout too. Not on sign-in, token refresh or "who am I" calls.

**Logout with an expired access credential** answers 401 when it carries the
header. The client renews once, without the header, and repeats the logout with
it; when the renewal is refused as well, the session is over. The client does
not drop the header to get the logout through.

| | |
|---|---|
| Value | the `user_id` as the server gave it (the token's claim, `str(pk)` at the issuer). Comparison ignores case and surrounding space; a user model whose key is case-sensitive text keeps its case. A copy is looked up by that claim, so its primary key is the same id in every service |
| `409 error.409.account_mismatch` | the credential or the resolved user is another account's (a guest is an account of its own), or there is no verifiable identity: no token, a bad signature, an unreadable token, a service key alone, a session alone whose account is banned or deactivated. One status and body for every reason |
| Same account by a verifiable token that is expired, revoked or refused | no view runs, one open to anonymous callers included; the answer is what a view that requires authentication gives without the header (401 `error.401.unauthorized`, the usual cookie cleanup), without an `Allow` header and in the standard renderer; at the issuer the usual exchange of the refresh token comes first |
| `400 error.400.expected_account_invalid` | empty, over 255 characters, more than one value, or not an id of the user model (a UUID without dashes, a leading zero) |
| Caching | both refusals carry `Cache-Control: no-store` (in a DRF view when `REST_FRAMEWORK["EXCEPTION_HANDLER"]` is, or calls, `stapel_exception_handler`) |
| WebSocket | the header or the `expected_account` query parameter; close `4409` where HTTP answers 409, `4400` where it answers 400, `4401` for a refused token of the same account; after the origin gate (`4403`). A client that presented a token this fleet signed (an expired one counts) is accepted and then closed, so it receives `4409` or `4400`. Without such a token, and for `4401` and `4403`, the refusal precedes accept: HTTP 403, in a browser a failed connection without a code. After a failed open without a code a client re-checks who is signed in. A client that offers subprotocols offers `bearer` and the token as two values: to `bearer.<token>` alone no subprotocol can be answered, and a browser then drops the connection before the code |
| Capability | `capabilities.expected_account` in `GET <prefix>api/version/`, per service: `true` when `JWTAuthMiddleware` is installed, or when the host states it with `STAPEL_EXPECTED_ACCOUNT_CHECKED = True`; otherwise `false`. In code: `expected_account_enforced()` |
| System check (`stapel_expected_account`) | Info only; decides nothing, never raises. `stapel_core.jwt.I006`, without the middleware: the setting is off, or it is on and something does not compare. `stapel_core.jwt.I007`, beside the middleware: an authentication class does not compare. Both name what they see: classes, plain Django views under `api` (I006), and what is not possible to tell |
| CORS | `CORS_ALLOW_HEADERS` in `django/settings.py` carries the header (`security.cors.STAPEL_REQUEST_HEADERS`); a host with its own list adds it |

`JWTAuthMiddleware` decides, for DRF views, plain Django views and
`authentication_classes = []` alike. It first compares the account the
presented tokens claim, before validating, exchanging or syncing anything: a
token of another account reads no store and creates or updates no copy (a
session of another account costs the read of the session row). Then it compares
the user the usual steps resolved. When they resolved nobody and the request
carries a signed token of the named account, expired or revoked, `process_view`
answers instead of the view, whatever the view is. The one exception is a
delegated token that is admitted for this request (accepted, valid, in scope,
alone), on a DRF view that authenticates with `JWTCookieAuthentication`: only
that class admits it, so the view is reached. A subclass of the middleware that
overrides `process_view` calls `super()`. A session of another account beside a
token of the named one is a mismatch. `JWTCookieAuthentication` raises
`NotAuthenticated` where it would let a DRF view go on without a user, and
applies the same rule on a host without the middleware.

Not covered: a request answered by a middleware placed before
`JWTAuthMiddleware`, or, when a token of the named account is not valid, by a
later one that answers in its request step (a site-wide cache), since the 401
is made in `process_view`; a request whose user a view, or a host's own authenticator that does not call
`enforce_expected_account`, decides by itself (a signed link, a webhook signature: the header is compared
with the cookie, bearer or session account); a plain Django view on a path the
middleware skips (`/login/`, `/docs/`, …) when a valid token of one account and
a session of another are both present (the token is compared); what a
view does before it authenticates (its own `dispatch`, an `initial` that does
not call the base one, a decorator), for a valid delegated token of the named
account: it runs without a user; sockets not
behind `channels.JWTAuthMiddleware` or a middleware that makes the call, and a socket after its handshake. Neither
the header nor its two answers are in the OpenAPI schema: there is no seam that
declares a header on every operation.

### Delegated tokens — read-only access for a third-party resource server (`django/jwt/delegation.py`)

A delegated token is a JWT with `token_type: "delegated"`: short-lived,
read-only, scope-limited access on behalf of a user, held by a third-party
resource server that must never become the user.

| Piece | What |
|---|---|
| `jwt_provider.create_delegated_token(user_or_claims, *, scope, actor, session_id, lifetime=None, extra=None)` | mint: `scope`, `act: {"sub": actor}`, `sid`, `jti`; lifetime clamped to `MAX_LIFETIME_SECONDS`; a claims dict must state `is_staff`/`is_superuser`/`is_active` as bools and carry no `staff_roles`; `extra` may not set any registered, delegation, identity (`user_id`, the identifier field) or privilege claim (`ValueError`); the principal check runs on the merged claims; no refresh counterpart. `sid` is recorded, never checked: the minter records the `jti` against the session so the session's revocation blacklists it |
| `jwt_provider.validate_delegated_token(token)` | signature, expiry, jti blacklist, user ban; only type `delegated`; requires `exp`/`iat`/`jti`; returns the full payload |
| `jwt_provider.validate_token(token)` | unchanged: reaches `TokenManager.validate_access_token`, which refuses every type but `access` |
| `JWTCookieAuthentication` → `delegation.admit()` | the ONLY door. 401 unless `ACCEPT` is `True`; the token is in the `Authorization` header (scheme case-insensitive, any whitespace) with no JWT/session cookie beside it; claims `scope`/`act.sub`/`sid`/`user_id` are present; `exp - iat <= MAX_LIFETIME_SECONDS`; no `staff_roles` claim; every flag present is a real bool and none asserts staff/superuser/anonymous/inactive; and a local user row ALREADY exists that is none of those (plain lookup, plain truthiness) and whose `str(pk)` equals the `user_id` claim exactly (another spelling the primary key field would coerce is 401). A row under a reserved `shadow_<hex>` name is admitted like any other. The row is never written: no claim sync, no shadow-row creation (first contact is 401 in both modes), no re-key, no roles stamped on the request user. 403 `error.403.delegation_scope` unless the method is GET/HEAD and the path matches a scope rule. Success: `request.auth` is a `Delegation` |
| Schema | `error.403.delegation_scope` is attached to operations (403, every method of a JWT-authenticated operation) only when the schema is generated with `ACCEPT` on; otherwise it is absent unless a view declares it with `@raises` |
| `request_delegation(request)` / `is_read_only(request)` | readers for library code that must skip a write on a read path |
| `current_delegation()` / `is_delegated()` | the same answer without a request object, read from a scope of one top-level request. **Narrowing is sticky**: once anything is admitted delegated in a scope, the scope stays delegated until it ends; nested requests inherit it, a nested first-party request does not clear it, a nested delegated admission replaces the identity `current_delegation()` returns (most recent wins). A first-party view that dispatches a delegated sub-request (the test client, or a DRF view called on a request object of its own) is delegated for the rest of its own request. **Boundaries come from the signal sender, and a test-client end needs positive evidence**: `request_started` from a server handler (`WSGIHandler`, `ASGIHandler`, subclasses) opens a fresh scope and drops whatever the context held; that handler's `request_finished` ends it however many requests are open inside it (also after an exception, a client disconnect, a streaming body). A test-client start (`ClientHandler`, `AsyncClientHandler`, subclasses) nests into the open scope or opens one, and stamps the WSGI environ / ASGI scope of the request it builds (key `stapel.delegation.test_client`; no HTTP header maps to it). A bare `request_finished` (`sender=None`) is a test-client end only while a test-client start is open on this scope and `close_old_connections` is disconnected from `request_finished` (the test client does that around its own close); any other bare finish (an `HttpResponse.close()` of a response a view made, whether the host keeps that receiver connected or not) and any signal from an unknown sender change nothing. A scope a test-client start opened ends when its last test-client request closes, unless it is **pinned**: an admission of a request the test client did not build pins the scope, and a pinned scope ends only at a server-handler start or finish, or with its thread or task context, never at a test-client end. A test-client request whose answer is never consumed or closed leaves the scope narrowed until the next server-handler start. In a test, a view reached through the test client that dispatches a delegated DRF view on a request object of its own pins the test's scope: the rest of that test stays narrowed (the autouse fixture resets it between tests). **Never call a server handler in-process from inside a request** (`WSGIHandler()(environ, start_response)` in a view): its start resets the outer request's scope, and the outer request continues first-party. Dispatch in-process through the test client or a plain view call. **An admission outside any request** (the authenticator called from a worker thread or a task worker) opens a pinned scope that stays narrowed until the next server-handler start in that context, which in a process that serves no requests is the life of the thread; the first such admission in a process where no server handler has started a request logs one WARNING. Delegated tokens must not be authenticated outside a request; `delegated_context()` is for tests only. Under ASGI every request runs in its own task and context, which is the boundary there. On Django 5.2 the handler's (and the async test client's) start and finish receivers run in a copy of that context and cannot reach it: a server request's scope is opened by its admission, pinned, and bounded by the request's task; the async test client's request is recognized by its stamp, so its scope ends when the client closes its answer. **Background work spawned from a delegated request** (`asyncio.create_task`, `contextvars.copy_context().run(...)` in a thread) shares the scope and stays narrowed for its whole lifetime, also after the request ended. **Missing context means first-party**: before DRF authentication ran (middleware, `process_view`), in a thread the request started (`ThreadPoolExecutor`, `threading.Thread`, `run_in_executor`) unless it runs `contextvars.copy_context().run(...)` (`asyncio.to_thread` and child tasks do inherit), and outside a request. Tests: `stapel_core.testing.delegated_context()` and the autouse `delegation_context_clean` fixture (import it into conftest.py) |
| Workspace lookups | `stapel_core.django.workspaces` reads `current_delegation()`: a delegated verdict needs `connectors_allowed` from stapel-workspaces >= 0.42.0 (see "The workspace client answers three things") |
| `DelegationAccessMiddleware` (`stapel_core.django.jwt.delegation`) | after the response, one bus event per admitted delegated request and per scope refusal (403). A request answered 401 on its own publishes nothing; one answered 401 inside a scope that already admitted a delegation (a nested in-process call whose own token did not verify) is recorded under that scope's most recent admission. Ids only: see "Access records" below |
| `stapel_core.delegation.E001/E002/E003`, `W001/W002` | boot checks, all on the worker boot gate (`BOOT_GATE_TAGS`): `ACCEPT` with no usable rule; a rule that does not compile; malformed settings (also a malformed `ACCESS_TOPIC` / `ACCESS_QUERY_KEYS`); a rule that matches `/`, the empty path or any path (W001); a scope name with whitespace (W002). Security-critical (not silenceable) |
| `stapel_core.delegation.E004/E005`, `W003/W004` | ordinary checks: `ACCESS_TOPIC` set without the middleware (E004) or the middleware without a topic (E005); `ACCEPT` on with no `ACCESS_TOPIC` (W003: the host decides, silence it if the service keeps no record); a topic with no service name (W004) |

**Delegation in tests.** Every request the test client builds carries the
stamp `stapel.delegation.test_client` in its WSGI environ / ASGI scope, and a
scope ends at the test client's close only while every admission in it was of
a stamped request. An admission of an unstamped request **pins** the scope.
So, inside ONE test, the delegation stays in effect for the rest of that test
after: a delegated view called directly on a request from `RequestFactory` /
DRF's `APIRequestFactory` (or the authenticator called directly); a view
reached through the test client that dispatches a delegated view on a request
object of its own; a delegated streaming answer from the test client that is
never consumed or closed. The autouse `delegation_context_clean` fixture
clears the scope between tests, not within one. To run a later step of the
same test first-party, call `stapel_core.testing.reset_delegation_context()`
before it; `delegated_context()` restores the previous scope on exit by
itself.

```python
STAPEL_DELEGATION = {
    "ACCEPT": True,                     # default False
    "SCOPES": {"files.read": {"paths": [r"/api/files", r"/api/files/[0-9a-f-]{36}"]}},
    "MAX_LIFETIME_SECONDS": 300,        # default 300
    "ACCESS_TOPIC": "delegation.access",  # default None: no access records
    "ACCESS_QUERY_KEYS": ["workspace_id"],  # default []: no query values
}
MIDDLEWARE += ["stapel_core.django.jwt.delegation.DelegationAccessMiddleware"]
```

Path rules are matched with `re.fullmatch` against `request.path_info`, the
string Django's resolver routes on (no `SCRIPT_NAME`, no query string,
percent-decoded by the server). A path longer than 2048 characters, or with an
empty, `.` or `..` segment, a backslash, a literal `%` or a control character
is refused before any rule. Rules are **operator-trusted**: nothing detects a
catastrophically backtracking expression such as `/(a+)+b`; the 2048-character
cap bounds the input a token holder can feed one, and W001 flags rules that
match everything.
OPTIONS is not allowed: DRF's metadata answer lists the write actions the
principal may perform. A token whose scopes name no rule on this service is 403.

Never elsewhere: the JWT middleware (no `login()`, no session cookie), the
Django backend, channels, the claims reader and the session-status endpoint
refuse the type; `tests/test_delegation_sweep.py` classifies every verifier
call site in the package and fails on a new one.

Not guaranteed by the token: that an allowlisted GET never writes. That is a
property of each view; library code with a lazy write on a read path checks
`is_read_only(request)`.

**Access records.** With `ACCESS_TOPIC` set, `DelegationAccessMiddleware`
publishes with `stapel_core.bus.publish` (direct, not the outbox: a delegated
request writes nothing) an `Event(event_type="delegation.access",
key=<connection id>)` whose payload is:

```json
{"event_id": "<uuid4>", "occurred_at": "<iso8601 UTC>", "service": "<SERVICE_NAME>",
 "connection_id": "<sid>", "actor": "<act.sub>", "user_id": "<id>", "jti": "<jti>",
 "method": "GET", "route": "<resolver_match.view_name>",
 "path_params": {"item_id": "<uuid>", "part": 7}, "query": {"workspace_id": "<uuid>"},
 "status": 200}
```

`path_params` keeps URL kwargs whose value is a UUID or an integer (up to 18
digits); `query` keeps only keys in `ACCESS_QUERY_KEYS` with exactly one UUID or
integer value. Never a search text, a body or a header. A publish failure is
swallowed, counted as `stapel_delegation_access_total{outcome="dropped"}`
(successes as `outcome="published"`) and logged at WARNING at most once a
minute; the response is never changed. Delivery is at-most-once; consumers
deduplicate on `event_id`. `path_params` or `query` is `null` when that part of
the request cannot be read (a query string over
`DATA_UPLOAD_MAX_NUMBER_FIELDS` reaches the record unparsed when the view's
content negotiation reads no query); the record is published all the same.
**Publishing is synchronous**, inside the request, after the view and before
the response goes out: a stalled bus (a broker that blocks instead of failing)
stalls every delegated response for as long as its client blocks, and the
subscribers of an in-process bus run inside the request, under its delegation
context. There is no bounded queue between the request and the bus. A request
admitted only after the middleware returned (DRF's lazy authentication, the
user first read inside a streaming body) is recorded when its response is
closed, under its own admission only: the scope current at close time is never
consulted. A request that was not admitted itself but whose scope admitted a
sub-request on another request object is recorded, when the middleware returns,
under the scope's most recent admission. One record per request either way; a
nested in-process request served inside a delegated scope gets its own record
under that scope, also when it was answered 401 because its own token did not
verify. A request answered 401 outside a delegated scope publishes nothing.
The middleware is sync; under ASGI Django adapts it.

### OAuth providers & audience verification (`oauth.py`)

`OAuthProvider` is the registry seam every stapel OAuth integration builds on: subclass it, implement `get_user_data`, `register_provider(MyProvider())` from your `AppConfig.ready()`.

Since 0.42.0 the seam also answers the question that decides whether a caller-supplied token may be trusted at all — **which OAuth client was this token minted for?**

```python
from stapel_core.oauth import OAuthClientConfig, check_audience, fetch_user_data

reason = check_audience(provider, access_token, config)   # None == accepted
if reason:                                                 # refuse, every time
    return None
return fetch_user_data(provider, access_token, config)
```

- **`OAuthClientConfig(client_id, client_secret, accepted_audiences)`** — this deployment's own client, plus every client ID a caller-supplied token may legitimately carry. `accepted_audiences` is a tuple because one project routinely owns several clients: Google issues separate Web / iOS / Android client IDs for one project, so a native app's token carries a different `aud` than the web app's and both are the same deployment. A single-value check would refuse every mobile sign-in.
- **`OAuthProvider.verifies_audience`** (`False`) and **`OAuthProvider.verify_audience(access_token, config)`** (returns `False`) — the hook. **Both defaults refuse**, which is the only safe answer for a provider nobody has taught to introspect: an access token is a bearer credential scoped to the client it was issued to, so a token minted for *somebody else's* app against a victim's provider account would otherwise resolve to that victim's identity. Override the method with a real mechanism (the provider's tokeninfo/introspection endpoint) **and** set the flag; setting the flag without the mechanism is the one way to make this seam lie.
- **`check_audience`** returns `None` (accepted) or one of `AUDIENCE_UNVERIFIABLE` / `AUDIENCE_UNPINNED` / `AUDIENCE_MISMATCH` — all refusals. An exception inside a provider's verifier is logged and becomes `AUDIENCE_UNVERIFIABLE`: a verification step that fails open is not a verification step, and a provider outage must not open a door.
- **`fetch_user_data(provider, access_token, config=None)`** — call `get_user_data` through this. `get_user_data` gained an optional `config` parameter in 0.42.0; providers written against the old one-argument signature are detected and called with one argument, so third-party providers keep working untouched.

Only tokens this deployment did **not** mint need the check. A token obtained through your own authorization-code exchange (`exchange_code`, i.e. the `/authorize/` → `/callback/` flow) is yours by construction; a token handed to you in a request body is not.

### Privilege gateway — `STAPEL_GATEWAY` (`gateway/`)

The mechanism behind "the agent gets the *capability*, never the
*credentials*" (system-design §5.9). A **verb** = name + mandatory JSON
schema for its arguments + policy + handler; untrusted code in a project
container reaches one endpoint with the declared verbs and nothing else —
keys, passwords and scripts stay behind the gateway. Root export
`stapel_core.gateway` (lazy).

**Threat model (short).** The container is hostile (prompt-injected agent,
malicious dependency — S5). It cannot: call an undeclared verb
(deny-by-default registry; 404 without enumeration), pass unvalidated
input (schema check is mandatory and fails closed without a validator),
speak without a live project-scoped token (opaque, sha256-at-rest,
short-lived, instantly revocable), speak *about* another project (token
scope + optional body cross-check + network identity), outrun its quota
(per-`(verb, project)` rate limit), execute a destructive verb alone
(two-phase confirmation resolves only via the control-plane comm/Python
surface — never the container door), or act invisibly (every outcome —
executed/denied/pending/confirmed/rejected/expired — is one audit line;
sink failure fails closed and noisy). Residual risk: the default audit
sink buffers through the eventstore `WriteBuffer` — a strict deployment
sets `STAPEL_EVENTSTORE["BUFFER_SYNC"]` or plugs a synchronous
`AUDIT_SINK`. Confirmation and token issuance are control-plane APIs; the
`stapel_core.django.gateway` app is **opt-in** (not in
`COMMON_INSTALLED_APPS`) — mount the privilege surface deliberately.

Declaring and calling:

```python
from stapel_core import gateway

@gateway.verb("send_email", schema={...}, policy={
    "tiers": ["starter", "business"], "rate_limit": "30/h",
    "require_confirmation": False, "audit_stream": "audit"})
def send_email(args: dict, caller: gateway.CallerContext): ...

issued = gateway.issue_token("proj-1", container="c-1", network="10.0.7.4")
# containers: urls.py += gateway.get_gateway_urls()
#   POST api/_gateway/send_email/  Authorization: Bearer sgw_…  {"args": {...}}
# control plane: call("gateway.invoke", {...}) / call("gateway.confirm", {...})
# tokens: verify_token / rotate_token(grace=…) / revoke_token / purge_expired_tokens
```

| Key | Default | Semantics | What it customizes |
|---|---|---|---|
| `VERBS` | `{}` | **merge** over `register_verb()` | Per-verb patch (policy merges per key, schema/handler replace), settings-only verbs, or `None` to disable a verb (deny-by-default again) |
| `POLICY_ENGINE` | `…policy.DefaultPolicyEngine` | replace (dotted path) | Allow/deny brain; subclass, `super().check()`, add rules (budgets, freeze windows). Unresolvable tier on a restricted verb **denies** |
| `RATE_LIMITER` | `…ratelimit.CacheRateLimiter` | replace (dotted path) | Quota store; default Django-cache fixed window per `(verb, project)` |
| `AUDIT_SINK` | `…audit.eventstore_sink` | replace (dotted path) | `callable(stream, payload, *, project, container)`; failures propagate as `AuditFailure` |
| `AUDIT_STREAM` | `"audit"` | replace | Default eventstore stream (per-verb: `policy.audit_stream`) |
| `AUDIT_ARGS_MAXLEN` | `2048` | replace | Args longer than this (canonical JSON) become a sha256 fingerprint on the audit line |
| `TOKEN_TTL` | `3600` | replace | Scope-token lifetime (seconds) |
| `NETWORK_VERIFIER` | `…network.default_verifier` | replace (dotted path) | `callable(ip, token) -> bool`; default enforces the token's bound IP/CIDR from `REMOTE_ADDR` only (proxy trust = custom verifier) |
| `REQUIRE_NETWORK_BINDING` | `True` | replace | Refuses HTTP calls with tokens that carry no network binding. `False` accepts an unbound token from anywhere that can reach the door |
| `TIER_RESOLVER` | `None` | replace (dotted path) | `callable(project) -> tier` when the caller carries none |
| `CONFIRMATION_TTL` | `900` | replace | Pending (`require_confirmation`) actions expire after N seconds |

All trust-deciding keys are `no_env` — a stray same-named env var can never
swap the policy engine, the audit sink, or the network verifier.

### Staff mandate — `STAPEL_ACCESS` (`access/`)

Mandatory access control for staff/admin (docs/admin-suite.md §3, AS-1):
staff rights are a *computed function* of (model declaration × role
clearance), never rows accumulated in `auth_permission`. Clearances
`LOW < MID < HIGH`; superuser is outside the mandate (Django semantics),
non-staff never receives mandate grants.

```python
from stapel_core.access import access, Level

@access.standard      # business; view=LOW, add/change=MID, delete=HIGH — the
class Listing(...): … # implicit default of every undecorated model
@access.sensitive     # view=MID, mutations HIGH (PII, money)
@access.ops           # ops journal: view=HIGH, add/change/delete forbidden
@access.secret        # superuser-only, all operations
@access(view="mid", delete="high", category="business")   # full form

AUTHENTICATION_BACKENDS = [
    "stapel_core.access.backend.MandateBackend",        # MAC: declaration × clearance
    "stapel_core.access.backend.AuditedModelBackend",   # DAC overlay: manual grants,
]                                                       # escalation audited / STRICT-capped
```

| Key | Default | Semantics | What it customizes |
|---|---|---|---|
| `ROLES` | `{}` | **merge** over builtins `viewer`(LOW)/`editor`(MID)/`admin`(HIGH) | Role definitions: `{"accountant": {"clearance": "low", "apps": {"stapel_billing": "high"}}}`; `None` disables a builtin; `apps` = per-app clearance scope |
| `MODELS` | `{}` | **merge** over `@access` decorators | Host override per `"app_label.Model"`: patch dict (`{"delete": "mid"}`) or `None` (back to implicit standard) |
| `ROLE_SOURCES` | claim → user-field → `role:*` groups | replace (list of dotted paths/callables) | Where a user's roles come from: `(user) -> list[str] \| None`; first non-`None` is authoritative (empty list terminates — sync-down replace) |
| `STRICT` | `False` | replace | `False`: DAC grant above mandate allowed but logged + `dac_escalation` signal + `access_report` line (A4). `True`: mandate is a ceiling, escalation denied |
| `RUNTIME_ROLE_DEFINITIONS` | `False` | reserved | Runtime-editable role definitions (mini-design in `access/roles.py`, not implemented; W-check if set) |
| `STEP_UP` | `{}` → `{"ENFORCE": True, "LEVELS": ["high"], "SCOPE": "sensitive", "MAX_AGE": 900}` | merge over defaults | Step-up on HIGH admin operations (AS-6, Q8a — on by default). A gated op needs a fresh `stapel_core.verification` grant for `SCOPE` on top of the mandate; enforced in `StapelModelAdmin`. `ENFORCE=False` disables |
| `AUDIT_SINK` | `access.audit.eventstore_sink` | replace (dotted) | Where access events (`access.dac_escalation` / `access.step_up_denied`) land: `callable(stream, payload, *, project, container)`, gateway-shaped. Default appends to the eventstore |
| `AUDIT_STREAM` | `"audit"` | replace | Eventstore stream for access audit lines (env-readable) |
| `NOTIFY` | `None` | replace (dotted) | Optional alerting shim `callable(event, payload)` after the sink (e.g. push to notifications/SIEM); best-effort |

All keys `no_env` except `AUDIT_STREAM`. Feature is opt-in by the first role:
with no roles resolvable the backends behave like today's Django (checks
`stapel_core.access.E00x/W00x` flag misconfiguration).

**Step-up on HIGH (AS-6, §3.8).** `delete` in the standard preset (and any
operation declared HIGH) requires a fresh verification grant — the mandate
says a role *may* act, step-up says it was re-proven recently. The grant store
is `stapel_core.verification`'s, i.e. the *same* one stapel-auth's step-up flow
(and the legacy `/totp/step-up/` bridge, scope `sensitive`/max_age `900`) write
to (no auth hook). Only `StapelModelAdmin` enforces it (permission-layer deny
closes every mutation path; the add/change/delete views return an educational
403 — core has no web verification flow). **Degradation**: self-disables when
no verification factor is registered (a grant would be unobtainable) — `W005`
flags it; enforcement resumes once stapel-auth (or `register_factor`) is
present.

**The three channels the gate reads (0.45.0).** Until 0.44.2 there was
effectively one, and no admin browser could fill it: `has_fresh_step_up`
called `has_grant(user, scope)` with no `token=`, so the `X-Verification-Token`
fallback was unreachable from this gate (and a browser form POST cannot set a
header anyway), leaving a grant in *this process's* `django.core.cache.cache` —
namespaced per service. So the property this section used to claim, "completing
step-up anywhere satisfies the admin gate", held only inside one `KEY_PREFIX`,
and the 403 pointed operators at a cross-service flow that could not satisfy
the check. With `ENFORCE=True` by default, any process that registered a factor
but did not mint the grant refused every HIGH operation with instructions that
could not be followed. What the gate reads now, in order:

1. **The fleet-wide grant store** — `GRANT_NAMESPACE` above, keyed by the
   fleet-stable `user.pk`. This is what finally makes "completing step-up
   anywhere in the fleet counts here" true rather than documented.
2. **The session** — `request.session["stapel_step_up"] = {scope: granted_at}`,
   written by `record_step_up_in_session(request)`. The session cookie is the
   one credential the admin browser carries on every subsequent form POST, and
   this channel keeps working where the cache is not shared. Freshness is
   judged against the *current* `MAX_AGE`, so shortening the policy tightens
   live sessions immediately.
3. **A presented verification token** — `X-Verification-Token` (API clients) or
   the `verification_token` query parameter / form field (a browser returning
   from an auth-service step-up redirect). A token accepted at an admin *view*
   is pinned onto the session by `adopt_step_up_token`, because the confirm
   form that follows carries neither the query string nor a header. Pinning
   happens only in views: `step_up_blocks` stays side-effect free, since
   `has_*_permission` calls it during rendering.

Session-recorded proofs are bounded by `MAX_AGE` (900s by default) but are
**not** reached by `revoke_grants()`, which deletes from the shared store —
flushing the session (or the user's whole session store) is what ends one
early. Nor is a presented token: `revoke_grants()` returns a `DropReport` per
scope (0.46.0) and those reports describe grants only; killing a token takes
`drop_verification_token(token)`.

The `dac_escalation` / `step_up_denied` signals are forwarded to the eventstore
(`AUDIT_SINK`) + `NOTIFY` shim, **best-effort** (a sink failure never breaks
`has_perm`).

Audit surface: `manage.py access_report [--json]` — role × model × operation
matrix, DAC grants above mandate, undeclared models, and a `step_up` section
(gated models, grant-uptake aggregate). Role *assignment* transport (JWT claim
`staff_roles`, `StaffRole` in stapel-auth) is AS-2; admin visibility built on
the same declarations is AS-3.

#### Migrating an existing project to the mandate

**Day 1 is a no-op.** Upgrading core/auth changes nothing until you opt in:
`MandateBackend` grants nothing while no roles resolve, `@access` decorators
are passive class attributes (no migrations), the only schema change is the
additive `staff_roles` JSONField on `AbstractStapelUser`, and step-up
self-disables where no verification factor exists (`W005`). The legacy flat
`Staff` group (`ensure_staff_group_permissions`, `staff_group` command) keeps
working — it is deprecated by documentation, not by code.

Enable in five independent, reversible steps (live reference:
stapel-example-monolith — settings, `seed_demo_staff`, smoke matrix in
`svc-app/app/tests/test_admin_suite.py`):

1. **Backends** — swap the single `ModelBackend` for the
   MandateBackend + AuditedModelBackend pair (drop-in: existing manual grants
   keep working, escalations above the mandate become audited).
2. **Roles** — define custom roles in `STAPEL_ACCESS["ROLES"]` (same deploy
   config in every service; scope keys are **app labels** — `"billing"`, not
   package names); assign in the auth service only. A service hosting
   stapel-auth locally should put `stapel_auth.staff_roles.assignment_roles`
   first in `ROLE_SOURCES` so a revocation lands on the very next request.
3. **Declarations** — library models ship decorated (AS-5); your own
   business models usually need nothing (undecorated = `@access.standard`).
   Decorate the `sensitive`/`ops`/`secret` exceptions; host-override via the
   `MODELS` registries.
4. **`StapelModelAdmin`** — change the base class of your ModelAdmins to get
   ops read-only (even for a superuser), secret masking, and the step-up
   gate. A bare `ModelAdmin` keeps mandate *visibility* enforcement but does
   NOT gate step-up — a documented trade-off.
5. **Step-up** — already on by default (`LEVELS=["high"]`); it activates by
   itself once stapel-auth (or a host `register_factor`) is present. Tune or
   disable via `STAPEL_ACCESS["STEP_UP"]`.

AS-2 sync note for local staff accounts: `is_staff`/`is_superuser` keep the
legacy *upgrade-only* shadow-sync (locally promoted admins never lose the
flag from a token), while `staff_roles` is **replaced** from the claim on
every authentication (revocation must land — A3). A migration script must
therefore set `is_staff` first, then assign roles (`assign_staff_role`
refuses non-staff targets). Exit path from the legacy `Staff` group: assign
equivalent roles → `access_report` shows what the group still grants above
the mandate → empty the group → optionally `STRICT=True` to make the mandate
a ceiling. The `stapel_access`/`stapel_admin`/`stapel_nav` system checks are
the misconfiguration diagnostics (W001 backend missing, W002 unaudited DAC,
E003 STRICT unenforceable, W003/admin.W001 wrong app_label in a `MODELS`
key, E004/W005 step-up, nav.E001/E002 malformed registries, nav.E004 a split
deployment with no service registry).

### GDPR providers (`gdpr/`)

Subclass `GDPRProvider` (define `section`, implement `export` / `delete` /
`anonymize`) and either register with `gdpr_registry` (monolith) or ship a
management command subclassing `GDPRServiceConsumerCommand` with
`gdpr_service_name` matching an entry in `GDPR_COLLECTING_SERVICES`
(microservices).

### Data owners — `register_gdpr_owner` (`gdpr/owners.py`)

The stapel-gdpr 0.5.0 erasure protocol, implemented once. A library that
holds rows about a subject subscribes from its `AppConfig.ready()`:

```python
from stapel_core.gdpr import register_gdpr_owner

register_gdpr_owner(
    "recordings",                                  # its GDPRProvider.section
    ["account", "workspace", "meeting", "recording"],
    erase_subject,                                 # the library's own code
)
```

`erase(subject_type, subject_key, workspace_id) -> counts | None` is the
only part that is the library's: idempotent, counting what it removed,
`None` when the key names nothing of its own. Everything else is protocol
and comes from here:

- `gdpr.erasure.requested` → erase, then `gdpr.section.erased` with
  `counts` and a deterministic `receipt_id`
  (`<owner>:<subject_type>:<subject_key>:<correlation_id>`, so a redelivery
  mints the same receipt), **emitted inside the erase's transaction** — the
  receipt leaves iff the erasure committed.
- a subject type the owner does not claim → ignored silently (the
  orchestrator created no part for it, so a receipt would teach it nothing);
  a malformed payload → logged and dropped, never retried forever; a key
  `erase` cannot parse (`TypeError`/`ValueError`/`ValidationError`) → logged
  and **never receipted**. Any other exception propagates for redelivery.
- `gdpr.owner.probe` → `gdpr.owner.alive {owner, subject_types}` from the
  same module, which is the whole point of the probe: the answer is evidence
  that the erasure subscriber is *consumed*, not that a container is running.
  It reports the types registered here, not the host's declaration.
- `user.deleted` (the pre-0.5.0 account signal, `legacy_user_deleted=True`
  by default, and only when the owner claims `account`) → the same
  `erase("account", …)`, so the two paths cannot drift.

`pseudonymize(value, prefix="erased:")` is the fleet's one keyed-HMAC funnel
(HMAC-SHA256 under `SECRET_KEY`, 32 hex, `erased:`-prefixed and therefore
idempotent). A ledger-carrying owner erases the ids that NAME the person and
keeps the economics — the bill is the product's record, without the person.
A `SECRET_KEY` rotation splits pseudonyms; accepted fleet-wide.

**New owner libraries MUST use this helper** — not a copy of it. The nine
libraries that predate it (workspaces, profile, notifications, recordings,
agent, docs, media/cdn, billing, translations) carry the code verbatim and
migrate to `register_gdpr_owner` on their next minor: the migration is
deleting their `actions.py` GDPR handlers and their `_receipt_id` /
`_emit_receipt` / `pseudonymize` copies, and calling this from `ready()`.
Their core floor bumps to 0.35.0 when they do, which is why it is their
next minor rather than this release.

### Revision sync contract — `RevisionMixin` (`django/models.py`, `django/api/revision.py`)

Every model that participates in client sync inherits `RevisionMixin`
(`revision` + `deleted`, `get_changes_since`, DRF plumbing in
`django/api/revision.py`). The save contract (0.5.1):

- `save()` — content change: revision bumps to `MAX(revision)+1`.
- `save(update_fields=[...])` **without** `"revision"` — scoped non-synced
  write (drafts, counters): **no bump**. DB row, instance and post_save
  receivers all keep the current revision — never a phantom number.
- `save(update_fields=[..., "revision"])` — explicit opt-in: bump is issued
  and persisted with the listed fields.

Issuance is concurrency-safe: on PostgreSQL a transaction-scoped advisory
lock (`pg_advisory_xact_lock` keyed on the table) serializes issue→COMMIT
across processes (numbers are unique and commit-ordered — `get_changes_since`
never skips); on other backends (SQLite minimal profile) a process-local
mutex per (alias, table) serializes issue+commit. Caveat: outside PostgreSQL,
when the save is nested in a long outer `transaction.atomic` the mutex
releases before the outer COMMIT — multi-threaded writers there should use
PostgreSQL or SQLite `"transaction_mode": "IMMEDIATE"`.

### Copy-seam field partition — `FieldSpec` (`django/fieldspec.py`)

For a seam that materializes one row from another (series master →
occurrence, template → instance, draft → published). Declare on the model
which side of the seam every field falls on:

```python
FIELD_SPEC = FieldSpec(
    copy=("access_level", "admit_required", "pin_code"),   # carried verbatim
    recompute=("id", "code", "title", "created_by"),       # derived by the seam
    never=("created_at", "started_at"),                    # left at the default
)
```

`FIELD_SPEC.values(source)` builds the `copy` half as a dict (drop it into
`objects.create(...)` / `get_or_create(defaults=...)`) and validates the
partition first: every concrete field must appear in **exactly one** list, or
`FieldSpecError` names the offenders — unassigned fields, names that are not
fields, and names in two lists. `FIELD_SPEC.validate(Model)` is the same check
for a test.

Why: a hand-written "fields to carry" list is right exactly once, and the next
field added to the model is silently not carried. In a real product this lost
two of four settings fields on a meeting room, and both losses inverted the
host's intent (an "open" series slammed the door on the first join; a
PIN-protected series materialized rooms with no PIN). Adding a field now reds
until the author says which of the three it is.

**Boundary:** this enforces that a decision was made, not that it was right —
a field wrongly classified `never` passes green. What it removes is the field
nobody ever classified.

### CDN refs by construction — `CdnRefField` / `CdnRefListField` (`django/cdn/claims.py`)

A model that stores a stapel-cdn ref must claim it, or the CDN's collector
destroys the media `UNCLAIMED_TTL_HOURS` after upload. The claim belongs to
the field type, not to the code that writes it:

```python
from stapel_core.django.cdn import CdnClaim, CdnRefField, CdnRefListField

class Post(models.Model):
    images = CdnRefListField(blank=True)                 # list[str]; item_key="key" for dicts
    cover = CdnRefField(blank=True, default="")          # one ref, or a URL / named asset
    cdn_claim = CdnClaim(
        service="posts", entity_type="post",             # frozen identity: state it in a library
        live=lambda p: p.status != "deleted",            # non-live claims nothing (soft delete)
        watch=("status",),                               # non-ref fields live/extra_refs read
        proof="tests/test_cdn_claims.py::test_post_media_survives_sweep",
    )
```

- One claim per entity: the union of all `CdnRef*` fields (+ `extra_refs`),
  key `<service>/<entity_type>/<entity_id>`; defaults app label / model name /
  pk (`entity_id="user_id"` to keep an existing key). Only values shaped
  `<kind>/<64 hex>` (`claims.CDN_HASH_REF_RE`) claim; URLs and named assets
  are ignored, so a polymorphic column can be a ref field.
- Covered by construction: `save()` (reads the STORED row, one query,
  skipped for `update_fields` that touch no ref/`watch`/`entity_id` field),
  delete (instance, queryset, cascade), `bulk_create`, fixtures. Published
  after commit; a rollback publishes nothing; a failed publish never fails
  the write (`cdn_claim_publish_failures_total`).
- Every save RE-ASSERTS: it publishes `old = stored − new` and `new` = the
  full current set, not a diff. Two writers on stale baselines therefore
  cannot leave a held ref unclaimed: whoever commits last claims what its
  row holds (`tests/test_cdn_claims_race_postgres.py`).
- Refused: `QuerySet.update` / `bulk_update` of a ref field, of a `watch`
  field or of the `entity_id` field raise `UntrackedCdnRefWrite`
  (`STAPEL_CDN_CLAIMS["UNTRACKED_WRITE"]`) — a restore through `update()`
  would revive refs nobody claims. Use `claims.update(qs, **values)` /
  `claims.bulk_update(objs, fields)`. `watch`/`entity_id` fields are guarded
  by swapping the field instance's class for a same-named subclass, so
  `deconstruct()` and migrations are unchanged. Exception: any write
  to a relation made by a deletion's collector (`SET_NULL`, `SET_DEFAULT`,
  `SET(...)`) is allowed whatever the value — it cannot be routed elsewhere
  and can only leave a stale claim (a leak the reconcile re-asserts; named
  residual). A relation written by `update()` outside a deletion still raises.
  Unbound clones of the guarded fields pickle as the base class.
- Multi-table inheritance: a child of a holder is its own claim identity
  (`<app>/<child>/<pk>`), and a write through the parent model claims the
  same refs under the parent's key. Two keys hold the refs; dropping a ref
  through one leaves the other's claim — a leak, never a loss.
  A `watch` / `entity_id` field that lives on an MTI PARENT is reported by
  **E005**: the child's `.update()` of it writes the parent table through the
  parent's queryset, which the child's claim cannot guard. Declare the claim
  on the parent, or watch a field of the child (a primary key is fine).
- Not seen at runtime: `F()` updates, raw SQL, another process, historical
  models in data migrations (end those with `claims.resync(Model)`).
  `manage.py cdn_claims_sync` re-asserts claims additively and idempotently
  (measured `added` / `unresolved` through `cdn.refs_sync`; `--since 72h`,
  `--dry-run` (always unmeasured), `--json`).
  `cdn.tasks.get_cdn_claims_beat_schedule()` ships two entries: daily
  `--since 72h`, and a weekly full scan — `--since` filters on `auto_now`,
  which `F()` updates and raw SQL never bump. `stapel_core.cdn.W001` warns
  in a beat process with claim models when either entry is missing.
  `manage.py cdn_claims_audit [--sample 500]` finds refs held in other columns.
- Boot checks (non-silenceable, tag `stapel_cdn`): **E003** a column named in
  `claims.MEDIA_FIELD_NAMES` that is a plain Char/Text/JSON field — WARNING by
  default in this release, `STAPEL_CDN_CLAIMS["E003_LEVEL"] = "error"` to gate
  on it (exempt with
  `CDN_EXEMPT_FIELDS = {"image": "reason"}` on the model or
  `STAPEL_CDN_CLAIMS["EXEMPT_FIELDS"]`); **E004** two models with one claim
  identity; **E005** a broken `cdn_claim`; **E006** `Model.save_base` was
  replaced after the guard captured it (the guard reads that frame off the
  stack; a wrapped or patched `save_base` makes every save look untracked).
- Cost of the re-assert: one `cdn.refs_sync` event per save of a holder that
  has refs (not per field; a holder with none publishes nothing), plus the one
  stored-row read. In a monolith (the Function resolves in-process) the media
  side takes `SELECT ... FOR UPDATE` on the media rows it touches inside the
  event, so hot holders sharing media serialise on those rows briefly. Use
  `update_fields` that touch no ref/`watch`/`entity_id` field to skip both.
- Historical models (migrations) inherit the guarded field classes harmlessly:
  they are not registered, so nothing is guarded or published for them.
- `CdnImageField` / `CdnImageListField` are typed subclasses: they claim too,
  and keep E001/E002, their validation and their `deconstruct()`.
- Test suites import `stapel_core.testing.cdn_untracked_write_gate` (autouse)
  so the guard is `error` whatever the settings say.

### Signals (`signals.py`)

In-process seams for host projects (analytics, cache warm-up,
denormalization) — connect receivers, never fork. Same-process only, no
delivery guarantees; cross-module facts still go through comm Actions.

### Management commands (`django/**/management/commands/`)

| Command | Purpose |
|---|---|
| `dispatch_outbox [--once] [--interval] [--batch]` | Outbox relay: deliver pending Action events (loop or cron pass) |
| `sweep_outbox [--apply] [--batch N]` | Count (default) or delete delivered outbox rows past `OUTBOX_RETENTION_DAYS` |
| `redrive_outbox [ids… \| --topic T \| --all] [--discard ids…]` | List parked outbox rows, send them again, or discard them |
| `consume_actions [--topics ...] [--group ...]` | Bus→registry bridge: consume remote Actions into local `@on_action` handlers |
| `serve_functions` | NATS Function server: expose this service's registered Functions (queue group = service name) |
| `sweep_tasks` | Fail comm Tasks past their deadline (cron / celery beat) |
| `rebuild_projection <name> [--check] [--batch-size N]` | Re-derive a comm Projection read-model from its owner's `source_of_truth` Function (batched, all-or-nothing, progress); `--check` compares row counts without writing |
| `generate_flow_docs --out DIR [--lang X] [--llm] [--llm-cache FILE]` | Render flow markdown + `flows.json`; `--lang` resolves i18n keys, `--llm` machine-translates missing keys (content-hash cached) |
| `generate_error_keys --out FILE` | Emit `errors.json` (the error-key registry: `{code, status, params, remediation, en}`) — the backend codegen artifact the frontend error bundle is generated from |
| `generate_project_docs --out DIR [--languages …] [--llm]` | Bilingual flow doc trees, one per project language (`STAPEL_I18N["LOCALES"]`) |
| `translate_catalogs --domain D --lang X [--seed F] [--llm] [--app L \| --out DIR] [--approve … \| --approve-all]` | Generate/refresh `translations/D.X.json` + `.state.json` provenance (seed → translator seam, byte-stable, content-hash cached); the target dir must be one the catalog loader reads, else refused |
| `check_translation_catalogs --domain D [--languages …] [--app L \| --out DIR] [--strict]` | CI gate: catalogs cover the canon, are fresh, preserve `{params}` (E); counts unreviewed — anything no human approved (W) |
| `generate_error_docs [--lang X] [--out docs]` | Human-readable `docs/errors.<lang>.md` reference (i18n-shipping.md §4) |
| `check_flows [--allow SUBSTRING]` | CI gate: flow documentation completeness |
| `staff_group`, `reset_sequences` | Staff group fixture management; DB sequence reset |
| `cdn_claims_sync [--app L] [--model app.M] [--since 72h] [--limit N] [--dry-run] [--json] [--fail-on-unresolved]` | Re-assert every CDN claim additively (the reconcile and the backfill); measured through `cdn.refs_sync` when reachable |
| `cdn_claims_audit [--sample 500] [--json]` | Report CDN refs held in columns that are not `CdnRef*` fields; exit 1 on a hit |
| `run_seeds [--list]` | Run the idempotent seed commands named in `settings.STAPEL_SEEDS`, in order (0.95.0). Unknown names fail before any seed runs; a failing seed is named. The generated `bootstrap.sh` calls it as an `optional "seeds"` step |

### Common Django settings (`django/settings.py`)

`from stapel_core.django.settings import *` gives the shared baseline
(`REST_FRAMEWORK`, `COMMON_INSTALLED_APPS`, `COMMON_MIDDLEWARE`, `LOGGING`,
JWT/CORS/session env-driven config, `get_default_database()`,
`get_common_templates()`, `get_staticfiles_dirs()`, `setup_sentry()`).
Everything is a plain module-level name — a service overrides by assignment
after the star-import; env vars drive deployment differences.

**What a settings module may import.** `stapel_core.django` and
`stapel_core.django.openapi` export their names lazily, so importing either
package, or `settings`, `presets`, `prodguard`, `hosts`, `mounts`, `db` or
`openapi.swagger` from them, imports no Django REST Framework and does not read
`django.conf.settings`. Taking an exported name (`from stapel_core.django
import AnchorPagination`, `from stapel_core.django import *`) loads the module
that defines it: do that outside the settings module. A submodule is loaded by
importing it, not by `import stapel_core.django`.

System checks (tag `stapel_settings`, `django/settings_checks.py`), registered
without the core app too:

| Check | Level | Meaning |
|---|---|---|
| `stapel_core.settings.W001` | Warning | the settings module uses core's settings helpers (`stapel_core.django.settings`, or `openapi.swagger`, which reads it) and the core app (`stapel_core.django.apps.CommonDjangoConfig`) is not in `INSTALLED_APPS`, so its start-up refusals and checks do not run |
| `stapel_core.settings.E002` | Error | the settings module failed to import and Django is running on its defaults, because something in it used `django.conf.settings` first; carries the original error. Not registered when the module fails before importing anything from `stapel_core.django`; not seen by commands that run no checks (`shell`) |

A settings module that fails while Django keeps no settings object is no
finding: the command stops with the module's own error, whichever check runs
first, provided the settings module is the first to import `stapel_core.django`
(not the package `__init__` above it, nor `manage.py`). For that, such a
settings module makes the global app registry raise the settings error, if that
module failed, before "Models aren't loaded yet."; this includes `shell`.

#### Embedded-library static — `get_staticfiles_dirs()` / `stapel_core.staticfiles`

Django collects a library's assets by walking `INSTALLED_APPS`
(`AppDirectoriesFinder`). Half the fleet's libraries are **embedded**: imported
directly, no models, no `AppConfig`, therefore never listed. `stapel_attributes`
is the archetype — it ships the per-kind config editor
(`static/stapel_attributes/attributes-admin.js`) that both `stapel_categories`'
feature admin and `stapel_forms`' form builder mount on a `config` field.

Nothing walked it. `collectstatic` never copied the bundle, the widget emitted a
`<script>` pointing at a URL that 404s, and the admin page **rendered, saved and
published with the editor simply absent** — no traceback, no log line, no visual
gap. A select's options and an int's min/max could not be edited, and nothing
said so. The old answer was for each host to name each library's directory in
its own `STATICFILES_DIRS`; that is a rule enforced by memory, once per service
per library, and it had been forgotten everywhere but the one host where a user
noticed.

`get_staticfiles_dirs(BASE_DIR)` now **discovers** them:

```python
STATICFILES_DIRS = get_staticfiles_dirs(BASE_DIR)   # nothing else to name
```

Returned in precedence order — the service's own `static/` first (it still wins
any collision), then every installed `stapel_*` package that has a `static/`
directory, sorted by package name and de-duplicated by real path.
`include_embedded=False` opts a deployment out.

Discovery, not a registry, and the reason is the bug itself: an entry point or
an opt-in list has to be remembered at exactly the moment the `STATICFILES_DIRS`
line had to be remembered, so it moves the forgetting instead of removing it. A
walk cannot miss a library that is installed.

It is also cheap enough to sit in a settings module: `stapel_core.staticfiles`
**imports nothing** (a real library imports Django at module level, which at
settings time is a circular import, quite apart from the time). One
`os.scandir()` per `sys.path` directory picks up both shapes — packages on the
path (wheels, vendored checkouts) and `*.dist-info` directories (how an editable
install advertises code that lives elsewhere) — and the few matches resolve
through `importlib.util.find_spec`, which locates a top-level package without
executing it. Measured at ~0.7 ms cold on a 73-package environment, memoised per
`sys.path` thereafter.

| Symbol | Returns |
|---|---|
| `embedded_static_dirs()` | `static/` directories, ready for `STATICFILES_DIRS` |
| `embedded_static_packages()` | `(package_name, static_dir)` pairs |
| `reset_cache()` | drops the memoised walk (tests, `sys.path` mutation) |

**System check `stapel_core.static.W001`** (tag `staticfiles`,
`django/static_checks.py`) — a `stapel_*` package that is **not** an installed
app ships static files the finders cannot resolve. Registered because
`get_staticfiles_dirs()` is not the only way a host writes `STATICFILES_DIRS`
(a hand-rolled list, an overwrite instead of an append, a service older than
the mechanism), and the symptom is invisible in every one of those cases. One
finding per package, naming the package and up to three assets.

Warning and not Error by §3.7 — the service runs, one editor on one admin page
does not — so `manage.py check` prints it and `--fail-level WARNING` fails a
pipeline on it, without a stray uncollected CSS file refusing every deploy in
the fleet. It walks **shipped files**, deliberately, and not mounted widgets'
`Media`: `ConfigEditorWidget` declares no `Media` at all (it calls `static()`
inline and dynamic-imports the result from an ES module), so a `Media` crawl
would have returned a clean report on the very deployment that was broken.

**Boot gates (`django/boot.py`).** Django runs system checks for management
commands and `runserver` and **none at all** for `gunicorn
config.wsgi:application` — which is how every generated project boots, so the
E-gates guarded dev and CI and possibly production not at all.
`BootGateMiddleware` sits at index 0 of `COMMON_MIDDLEWARE`: its `__init__`
runs an allowlist of settings-only, DB-free check tags and raises
`ImproperlyConfigured` with **every** finding's id, message and hint verbatim,
then raises `MiddlewareNotUsed` so Django unhooks it and the per-request cost
is zero. `get_wsgi_application()` builds a `WSGIHandler`, whose `__init__`
calls `load_middleware()`, so the refusal lands at worker boot, before the
first request — the same moment `manage.py` refuses today. (`AppConfig.ready()`
is deliberately not used: it would crash `manage.py check` itself, so the tool
whose job is printing the diagnosis could never print it.)

| Setting | Default | Semantics |
|---|---|---|
| `STAPEL_BOOT_GATES` | `"enforce"` | `enforce` refuses the worker \| `warn` logs the same causes and serves \| `off` does not run the checks. Anything unrecognised means `enforce` — a typo must not open a gate. W-checked (`stapel_core.boot.W001`) whenever it is not `enforce`. |

`BOOT_GATE_TAGS` is an explicit allowlist, not "everything registered":
`stapel_auth_backends`, `stapel_cors`, `stapel_conf`, `stapel_comm`,
`stapel_bus`, `stapel_captcha`, `stapel_check_guard`, `stapel_prodguard`,
`stapel_storage`, `stapel_shadow_identity`, `stapel_delegation`. DB-touching and
URLconf-resolving checks stay in `stapel_preflight` — a boot gate that needs
the database up is a liveness probe, not a config gate. A project with a
hand-rolled `MIDDLEWARE` that never picked up the middleware gets
`stapel_core.boot.W002`.

**A library's own checks at boot: `register_boot_gate_tag(tag, owner=...)`.**
Call it from the library's `AppConfig.ready()`; the checks registered under
`tag` then run in `BootGateMiddleware` (and `run_boot_gates()`) after core's,
with the same enforce/warn/off semantics. The admission rule is core's:
settings-only and DB-free. The database half is enforced: each contributed
check runs with every connection refusing queries, and one that queries (even
if it swallows the error) is reported as `stapel_core.boot.E001` naming the
check, the tag and the owner, which refuses the worker under `enforce`. Not
seen: a connection opened without a query, cache or network calls, and a
raw DB-API cursor. A contribution only adds: `BOOT_GATE_TAGS` is a constant,
a core tag is a no-op, and a tag core keeps off on purpose
(`CORE_EXCLUDED_TAGS`) or a Django built-in tag raises `ValueError`. The same
tag from several owners is one entry. A check carrying both a core and a
contributed tag runs once. Readers: `boot_gate_tags()` (the whole roster) and
`contributed_boot_gate_tags()` (`{tag: owners}`).

```python
class AcmeAuthConfig(AppConfig):
    def ready(self):
        from stapel_core.django.boot import register_boot_gate_tag
        from . import checks  # registers @checks.register("acme_auth_boot")
        register_boot_gate_tag("acme_auth_boot", owner="acme-auth")
```

`stapel_config` is deliberately absent: it resolves manifest-required keys out
of `os.environ` alone (so a deployment whose secret arrives as
`DJANGO_SECRET_KEY`, with a valid `settings.SECRET_KEY`, is refused) and finds
its `CONFIG.MD` by walking up from `Path.cwd()` (so the verdict depends on the
launch directory). It stays registered for `manage.py check` and
`stapel_preflight`; it can rejoin once required keys are resolved against the
settings the process actually uses and manifest discovery is explicit.

### Is a comm seam wired? (`comm.function_unreachable_reason`)

`function_unreachable_reason(name) -> str | None` answers "can `call(name)`
reach this function in *this* deployment", asked of the configured transport
branch for branch: `inprocess` needs a provider in this process, `http` needs a
matching `FUNCTION_ROUTES` prefix **and ignores the registry** (because
`call()` does), `nats` and a dotted-path custom transport are wired by
construction, and anything else is a transport `call()` cannot dispatch at all.
Any check asking "is module X wired" must go through this. Reading
`FUNCTION_ROUTES` directly is the recurring bug it exists to end: that table is
http-only, so under NATS — where the subject *is* the function name — it
reported correctly wired fleets as unwired (`stapel_core.cdn.E002`, and twice
in stapel-workspaces before that). It is never a liveness probe: settings and
registry only, so a wired-but-down provider is still the runtime's problem.

### Walking a repo's own sources (`stapel_core.testing`)

`iter_own_sources(root, suffix=".py")` and the separately exposed predicate
`is_foreign_source(path, root)`. Gates that walk a source tree must not read
an installed sibling library and report it as this repo's violation — a gate
accusing the wrong file is worse than no gate. Foreignness is decided by
**marker, never by name-list**: a virtualenv is a directory containing
`pyvenv.cfg` whatever it is called, a `site-packages` component is installed
or vendored code, and `build`/`dist` are excluded only when they carry
packaging markers (`build/lib`, `*.egg-info`, `*.dist-info`) so a source
directory legitimately named `build` is not silently skipped. `__pycache__`,
`.git`, `node_modules`, `.tox` and `.mypy_cache` are never sources. The
predicate is exposed separately on purpose: in CI there is no in-repo venv,
so the exclusion must be assertable on synthetic paths or it is untested
exactly where it matters.

### URL mounting — `STAPEL_MOUNTS` (`django/mounts.py`)

Where modules live in *this* deployment, as a merge-over-builtins registry —
cross-module URL targets are **derived** from it, never hardcoded
root-relative. Two mount kinds: **local** (in this URLconf; resolved with
`reverse()` via the mount's URL namespace, so include-prefix mounting and
`SCRIPT_NAME`/`FORCE_SCRIPT_NAME` both work) and **external** (a sibling
service behind the same proxy; script-prefix + declared path prefix).

```python
# builtins: admin (local, namespace "admin"),
#           auth (external at f"{STAPEL_AUTH_SERVICE_PREFIX}/" when non-empty;
#                 default "auth" = historical microservices layout)
STAPEL_MOUNTS = {
    "auth": {"prefix": "sso/", "external": True},  # move the auth service
    "auth": None,                                   # monolith: no auth service
    "admin": {"prefix": "backoffice/admin/", "namespace": "admin"},
}
# derived (lazy, mount/script-prefix aware):
#   LOGIN_URL = LOGOUT_REDIRECT_URL = lazy_admin_login_url()   (the default)
#   admin_login_url() / admin_index_url() / mount_path(key, suffix)
#   mount_reverse(key, name)  — reverse inside a local mount's namespace
```

With default settings the derived `LOGIN_URL` evaluates to the historical
`"/auth/admin/login/"` — existing deploys are unchanged. A monolith sets
`STAPEL_AUTH_SERVICE_PREFIX = ""` and login derives to `reverse("admin:login")`,
which follows any prefix the project is mounted under. `AdminLoginRedirectMiddleware`,
`JWTCookieLoginView`, the admin/swagger service navigation and
`setup_centralized_admin_login()` all build their targets through this
mechanism. Mount labels (`name=`) are the feed for future `NAV_LINKS`.

System checks (tag `stapel_mounts`, `django/checks.py`):
`stapel_core.mounts.E001/E002` — `LOGIN_URL` / `LOGOUT_REDIRECT_URL` /
`LOGIN_REDIRECT_URL` pointing at a path this URLconf cannot `resolve()` (and
that matches no declared external mount) fails `manage.py check` at deploy
time instead of 404-ing users after redirect; `E003` — malformed
`STAPEL_MOUNTS`; `W001` — Django's untouched stock defaults
(`/accounts/login|profile/`) that this URLconf does not serve; `E004` — a
Stapel module's route outside its canonical sub-surfaces (no `api`,
`swagger`, `admin`, `schema`, `schema.json` segment anywhere in the full
path; the module is found by the view's `__module__`).

**Reading an axis — `axis_on(settings, flag)`.** `flags_on` and every
capabilities or view-level reader of a surface axis agree: `axis_on`
(built on `axis_value`) never uses `bool(value)`, and on an `AppSettings` the
flag is `fail_closed`, so `settings.FLAG` reads the same. Accepted: booleans,
`None`/blank (off), `0`/`1`, the true/false words; anything else reads as off.
On an `AppSettings` bool key it is E005/E004; on any other settings object or
key it is `stapel_core.surface.E002` (ERROR, names `<NAMESPACE>.<FLAG>` and
the value's type, never the value).

**Declared exemption from E004 — `outside_canon`.** A block whose paths a
protocol fixes (an OAuth 2.1 authorisation server's `/o/...` and
`/.well-known/oauth-authorization-server`, which may not sit under `/api/`)
declares it where it is mounted:

```python
urlpatterns = gated_urls(
    "oauth.server", ("OAUTH_SERVER",), server_patterns, settings=oauth_settings,
    outside_canon="OAuth 2.1 fixes /o/ and /.well-known/ at the root",
)
```

The reason is required and non-blank (`ValueError`; non-string `TypeError`)
and is stored as `SurfaceBlock.outside_canon` in `SURFACE_REGISTRY`. E004
skips exactly the leaf `URLPattern` objects of a **mounted** block that
declares it (`surface.outside_canon_patterns()`, keyed by object identity,
which survives `include()` and any prefix). The exemption is per pattern
object, wherever that object is mounted: re-mounting the same pattern objects
elsewhere stays exempt, and I001 names the declaring block. Every other route
of the module, including a different pattern object at the same path, is
still checked. Mind the reach: a block holding `include("<module>")` exempts
every leaf of that module, including another module's views inside it, so
declare `outside_canon` only on blocks whose leaves all belong to the
declaring library. Each exempted route is listed as
`stapel_core.mounts.I001` (INFO) with the module, the path, the block and the
reason; it never fails a check run at the default fail level or at
`--fail-level ERROR`/`WARNING`, while `--fail-level INFO` would fail on it.
An unmounted block exempts nothing and lists nothing. There is no view-level
marker: the exemption is declared on the block, not on the view.

**Module convention:** a stapel module never emits an absolute URL path —
only `reverse()` / URL names / this registry. Settings that hold URL targets
should be URL names (`LOGIN_REDIRECT_URL = "admin:index"`) or lazy
derivations, so the module works at the domain root, under a service prefix,
and in a monolith mounted under any sub-path.

### Sites registry — `STAPEL_SITES` (`sites.py`, `django/sites/`)

**One build, one backend, one user base, N hosts.** A deployment that serves
two brands from one image resolves host → brand at *runtime*, from one
registry — and everything host-shaped derives from that same registry instead
of from its own environment variable: `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`,
the WebSocket origin allowlist, the `return_to`/`redirect_after` allowlist in
stapel-auth, and the storefront's brand bootstrap. Four hand-maintained lists
that can disagree about one hostname is how a second brand ships unable to
log in, with every list looking correct on its own.

It is **deployment configuration, not a table**: every service in the fleet
needs it and only one of them could own a table, and nginx/certbot read the
same file before Django exists. (Moving it into an admin-owned table later
does not change the `site_for_request()` interface.)

```json
{"sites": [
  {"host": "example.com", "aliases": ["www.example.com"], "primary": true,
   "locale": "ru",
   "brand": {"key": "acme", "name": "Acme", "title": "Acme — classifieds",
             "logo": "/brand/acme/logo.svg", "theme": "acme",
             "legal": {"company": "…", "support_email": "hello@example.com",
                       "privacy_url": "/privacy", "terms_url": "/terms"}},
   "seo": {"index": true}},
  {"host": "example.org", "aliases": ["www.example.org"], "primary": false,
   "locale": "ru", "brand": {"key": "nord", "…": "…"}, "seo": {"index": true}}
]}
```

Sources, in order: the Django setting `STAPEL_SITES` (a project may assign it
after the star-import), the JSON file named by `STAPEL_SITES_FILE` (how the
fleet ships it — `/etc/stapel/sites.json`, read by nginx and certbot too), or
inline `STAPEL_SITES_JSON`. **Empty is the normal single-host case**: nothing
derives, `STAPEL_HOST` keeps deciding, `site_for_request()` answers `None` and
the bootstrap endpoint reports `matched: false` with a null brand — no service
has to grow a registry to keep working.

Rules, each a loud `SitesConfigError` (never a silently dropped site — a site
that vanishes is a host that stops being allowed): `host`/`aliases` unique
across the whole registry; exactly one `primary` once there is more than one
site; `brand.key` / `brand.theme` match `[a-z0-9-]+` (they become a CSS
selector, a directory name and a token scope); `logo` and every `*_url` in
`legal` is a relative `/path` or `https://`; a host is a bare hostname (no
scheme, no port, no path).

```python
# pure python, no Django — usable from a settings module or a deploy script
from stapel_core.sites import load_sites, registry_from_settings, reset_sites_cache
registry = registry_from_settings()          # parsed once per process
registry.for_host("WWW.Example.COM:8443")       # -> Site (port/case/alias)
registry.primary()                           # the fallback site
registry.hosts()                             # every host + alias
registry.origins()                           # ("https://example.com", …)
registry.is_site_origin(url)                 # the open-redirect gate

# Django side
from stapel_core.django.sites import site_for_request, site_frontend_url
site_for_request(request)                    # matched site, else primary, else None
site_frontend_url(request, default=FRONTEND_URL)   # only for a MATCHED host
```

`is_site_origin()` parses (`urlsplit`) and compares the netloc exactly — it
never `startswith`es. `https://example.com.attacker.test` is a different site,
`http://example.com` is the right host over the wrong scheme, and
`https://attacker.test/?x=example.com` merely mentions one; all three are refused.
`site_frontend_url()` deliberately does **not** take the primary fallback:
its value ends up in a magic link or a password-reset email, and a link is
only safe to mint for a host the registry recognises.

**`GET /<auth-prefix>/api/v1/site/`** — `SiteBootstrapView`, mounted through
`get_site_urls()` (stapel-auth splices it into `urls_v1`, so the address is
identical in every fleet). `AllowAny`, `authentication_classes = []` (a stale
cookie must not 401 the brand), `stapel_anonymous_access = ANONYMOUS_ALLOWED`,
`Cache-Control: public, max-age=300` — the answer depends on the `Host` and on
nothing about the visitor.

```json
{"host": "example.org", "matched": true, "primary": false, "locale": "ru",
 "brand": {"key": "nord", "name": "Nord", "title": "…",
           "logo": "/brand/nord/logo.svg", "theme": "nord", "legal": {…}},
 "seo": {"index": true, "canonical_host": "example.org"}}
```

An unknown host (registry non-empty) answers `matched: false` with the
**primary** site's brand — a deployment has a default brand and a blank page
is worse. An alias answers with its canonical host, so `www` and the apex are
one canonical and one cookie jurisdiction.

System checks (tag `stapel_sites`, `django/sites/checks.py`):
`stapel_core.sites.E001` — the registry does not parse (the `SitesConfigError`
message is the finding); `E002` — the primary rule; **`E003`** —
`JWT_COOKIE_DOMAIN` is set while the registry spans more than one registrable
domain (security-critical: no blanket `SILENCED_SYSTEM_CHECKS` line can mute
it); `W001` — `STAPEL_AUTH["FRONTEND_URL"]` names a host that is not in the
registry, so links minted outside a request land off-fleet.

**Two invariants this registry is built on.**

1. **Cookies stay host-only — `JWT_COOKIE_DOMAIN = None`** (the shipped
   default). Two brands are two registrable domains; a `Domain=` cookie
   cannot cover both (the browser will never send it to the other one), and
   scoping a session cookie to a domain instead of a host opens
   **cookie-tossing**: any subdomain of that domain can write a cookie the
   apex accepts as its own session. One user account still spans both hosts —
   the account is shared, the *session* is per-host. `E003` enforces this.
2. **No user-controlled subdomains under a registered host.** A registered
   host's subdomains inherit its cookie jurisdiction and its origin trust, so
   `<user>.example.com` would hand a visitor's page the ability to write cookies
   and open sockets as the brand. Regional subdomains (`msk.example.com`) are
   fine — they are ours, and they go through this same registry as ordinary
   sites.

### Redirect targets — `safe_redirect_path` (`django/redirects.py`)

The one validator for a destination that came from the request: `next`,
`return_to`, `redirect_after`, a stored return URL, a link in a notification.
Libraries call it instead of writing their own check.

```python
from stapel_core.django.redirects import is_safe_redirect_target, safe_redirect_path

target = safe_redirect_path(
    request.GET.get("next"),
    default=admin_index_url(),        # your own destination; returned as given
    request=request,                  # its host is allowed; https is required if it is secure
    allowed_hosts=["app.example"],    # optional extra hosts, exact host[:port]
)
return HttpResponseRedirect(target)   # not redirect(): that also resolves URL names

is_safe_redirect_target(value, request=request)   # the same rules, as a bool
```

The value comes back exactly as given, or the default does; nothing is trimmed
or rewritten, and no value raises.

| Accepted | Condition |
|---|---|
| A path | starts with one `/`; query and fragment are free |
| `http(s)://<host>/…` | the host is the request's own or in `allowed_hosts`; `https` only when the request is secure or there is no request |
| `https://<host>/…` | the host is a host or alias in `STAPEL_SITES`, on the default port |

Everything else gets the default: a non-`str`, an empty value, a relative name
without a leading `/`, `//host`, any other scheme, user info in the host part,
surrounding whitespace, a control character or a backslash anywhere, more than
2048 characters (8192 bytes once encoded).

The path is also percent-decoded **once**, for the check only. The decoded path
must pass the same rules and hold no `.` or `..` segment. A path that is still
percent-encoded after that, or is not UTF-8, gets the default; it is never
decoded again. The query and the fragment are not decoded: `?q=a%0Ab` is an
ordinary value.

`JWTCookieLoginView` (before and after the form) and
`setup_centralized_admin_login()` use it. To allow another host:

- a host this deployment serves belongs in `STAPEL_SITES`. That also feeds
  `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` and the WebSocket origins, so do not
  list somebody else's host there;
- any other host goes into `success_url_allowed_hosts` of your
  `JWTCookieLoginView` subclass (Django's own attribute), or into
  `allowed_hosts` of your own call.

### Sitemap aggregator — `STAPEL_SITEMAP` (`django/sitemap/`)

Site-scoped `sitemap.xml` (index) + `sitemap-<n>.xml` (pages) assembled from
every module that owns public URLs, with no import of any of them: a provider
is a comm Function name in a MERGE registry.

```python
# provider module, AppConfig.ready()
from stapel_core.django.sitemap import register_sitemap_provider
register_sitemap_provider("cms.sitemap_entries")          # name defaults to "cms"

# host settings — merged over code registrations; None removes one
STAPEL_SITEMAP = {"PROVIDERS": {"listings": "listings.sitemap_entries", "cms": None}}

# the URLconf that serves the site root
from stapel_core.django.sitemap.urls import get_sitemap_urls
urlpatterns += get_sitemap_urls()
```

**Provider contract** (`django/sitemap/build.py` docstring is the source):
request `{site, locale: null, cursor: str | null, limit: int}` → `{entries:
[{path | loc, lastmod?, locale?, alternates?: [{locale, path | loc}]}],
cursor: str | null}` (`next_cursor` accepted as a synonym). `site` is
`Site.key` (`brand.key`, else `host`; `""` with no registry). `path` is
site-relative (`/about`) and becomes `URL_TEMPLATE.format(origin, path,
locale)`; an absolute `loc` must be on the site's own host. Malformed entries,
foreign hosts and duplicates are dropped; unknown keys ignored. stapel-cms's
`cms.sitemap_entries` answers exactly this.

**Failure posture.** A provider that is unreachable, raises, times out
(`CALL_TIMEOUT`), answers without an `entries` list or repeats a cursor is
skipped for that build with one WARNING line; the partial set is cached for
`PARTIAL_CACHE_TTL` only. `MAX_URLS` per site stops the build and logs
`truncated at N`.

**Output.** Pages close at `PAGE_MAX_URLS` (50 000) or `PAGE_MAX_BYTES`
(50 MiB), the protocol's limits; `xhtml:link rel="alternate" hreflang` per
alternate; the index carries each page's newest `lastmod`. Cached per site
(`CACHE_ALIAS`, `CACHE_TTL`), `Cache-Control: public`; a site with
`seo.index: false` answers 404. `invalidate_sitemaps(site_key)` drops a site's
set (wire it to a publication fact); `build_sitemaps(site_key, origin)` warms
it from a beat task. With an empty registry the origin is `ORIGIN`, else the
request's own scheme and host.

| Key | Default | Meaning |
|---|---|---|
| `PROVIDERS` | `{}` | `{name: function}` merged over `register_sitemap_provider`; `None` removes |
| `CACHE_TTL` / `PARTIAL_CACHE_TTL` | `3600` / `300` | Seconds a complete / partial set is served |
| `CACHE_ALIAS` | `"default"` | Django cache alias |
| `PAGE_MAX_URLS` / `PAGE_MAX_BYTES` | `50000` / `52428800` | Per-file limits |
| `BATCH_LIMIT` | `1000` | `limit` sent per provider call |
| `MAX_URLS` | `1000000` | Per-site ceiling across providers |
| `CALL_TIMEOUT` | `5.0` | Seconds per provider call |
| `URL_TEMPLATE` | `"{origin}{path}"` | `{origin}`, `{path}`, `{locale}`; `"{origin}/{locale}{path}"` for locale-prefixed frontends |
| `ORIGIN` | `""` | Origin with no site registry; empty = the request's |

**Environment.** Every key is read from the environment only as
`STAPEL_SITEMAP_<KEY>` (`SitemapAppSettings.env_var_names`); the bare names
(`ORIGIN`, `CACHE_TTL`, …) are too generic to trust and are never read.
Blank means the default; numbers and the template follow the usual
`AppSettings` coercion and checks (W002 for an unparseable number);
`STAPEL_SITEMAP_PROVIDERS` is refused (E002) — the registry belongs in the
settings dict.

### Cross-service navigation — `STAPEL_SERVICES` + `NAV_LINKS` (`django/nav.py`)

The admin/Swagger "Services" menu is driven by two deploy-config registries
(admin-suite AS-4) — no service list or tool/monitoring link is hardcoded in
the framework.

- **`STAPEL_SERVICES`** — the sibling services of this deployment, an env-JSON
  (12-factor, read by both Python and the non-Django agent service), or a
  Django-setting list of the same shape. Written by the project generators
  (`stapel-create-project` seeds it, `stapel-new-service` appends a row — the
  same discipline as `STAPEL_BUS_ROUTES`). A monolith leaves it unset: one
  implicit service is derived from `URL_PREFIX` / `SERVICE_NAME` and the "All
  Services" section collapses.

  ```bash
  STAPEL_SERVICES='[{"name":"Auth","prefix":"auth"},{"name":"Billing","prefix":"billing"}]'
  ```

- **`STAPEL_ADMIN["NAV_LINKS"]`** — extra tool/monitoring/dashboard links, a
  two-channel merge-registry. Channel 1: a module registers its own dashboard
  in `AppConfig.ready()` (re-exported from `stapel_core.django.admin`).
  Channel 2: the project adds/patches/removes via the setting (partial dict
  patches a code link, full dict adds one, `None` removes). Sections
  (`tools`, `monitoring`, `dashboards`) are fixed by the mechanism; contents
  are policy. The framework ships **no** monitoring links.

  ```python
  # channel 1 — module code (ready()):
  from stapel_core.django.admin import register_nav_link
  register_nav_link("translate.dashboard", section="dashboards",
                    title="Translator Dashboard", url="/translate/dashboard/",
                    requires="staff",           # staff | superuser | low/mid/high
                    service_dashboard=True)     # see below

  # channel 2 — project settings (merge over code):
  STAPEL_ADMIN = {"NAV_LINKS": {
      "monitoring.grafana": {"section": "monitoring", "title": "Grafana",
                              "url": "/monitoring/grafana/", "external": True},
      "translate.dashboard": None,              # disable the built-in link
  }}
  ```

Every link is filtered by the viewer's admissibility (`requires`; the target
keeps its own perimeter — nginx `auth_request`, `IsStaffUserForSwagger`), and
the **Swagger links respect the introspection env-gate** — they render only
when this deployment mounts the schema (`get_dev_urls` mounts `/swagger/` for
`DJANGO_ENV in {local, dev}`). Both the admin `base_site.html` and the Swagger
UI inject render from these registries via the `stapel_services` context
processor. System checks (tag `stapel_nav`, `django/nav_checks.py`):
`stapel_core.nav.E001` malformed `STAPEL_SERVICES`, `E002` malformed
`STAPEL_ADMIN["NAV_LINKS"]` — the render layer fails soft (never 500s), the
check surfaces the misconfiguration at deploy time.

**`stapel_core.nav.E004` — a split deployment with no service registry.**
The fallback for "no `STAPEL_SERVICES`" is the *monolith* answer: one
implicit service derived from `URL_PREFIX`. That makes a split deployment
that was never seeded (one that predates the generators, or whose env was
rebuilt without the key) indistinguishable from a monolith — it boots, it
passes every other check, and the admin quietly loses every link to a
sibling service, because a one-entry list also collapses the "All Services"
section. E004 asks the deployment to be consistent with itself: when the
**mount** registry claims a sibling exists (an `external` mount that is not
this service — `sibling_prefixes()`), the **nav** registry has to know about
it too. A true monolith declares `STAPEL_AUTH_SERVICE_PREFIX = ""`, has no
external mount, and stays clean; a malformed registry defers to E001, and an
unparseable mount registry defers to `stapel_mounts`. `STAPEL_SERVICES=[]`
(what `stapel-create-project` seeds before the first `stapel-new-service`)
counts as undeclared — `services_declared()` is false for every empty shape.

**`current_dashboard_url` selection (§2 arbitration).** A `dashboards`/`tools`
link declares itself *the* current service's dashboard by setting
`service_dashboard=True` (`register_nav_link(..., service_dashboard=True)` or
the `NAV_LINKS` overlay). `current_dashboard_url(user)` picks the first
admissible flagged link, in registry order — explicit and deterministic, no
guessing from the URL shape. Only when **no** link carries the flag does it
fall back to the legacy heuristic (kept for backward compatibility with
pre-flag registrations): the first admissible `dashboards`/`tools` link whose
URL falls inside the current service's `URL_PREFIX` (a monolith with no
prefix accepts any local link). At most one link should carry the flag per
deployment; `stapel_core.nav.W003` warns (does not block) when more than one
does — the first one in registry order still wins, the rest are ignored.

### Adoption checks — silence is the error (`django/adoption_checks.py`)

A third genre of system check, next to the config checks (`stapel_nav`) and
the topology checks (`stapel_mounts`). Config and topology checks ask "is this
setting well-formed / is this mount where it belongs". An **adoption** check
asks the question `stapel-tools`' `adoption_lint` (ADO001) asks from outside
the process, from inside it:

> the project switched an axis on — did the code the axis affects actually
> take a position on it?

Same three parts every time, and they are the genre:
**derivable premise → derivable obligation → an explicit waiver instead of
silence.** The waiver is what keeps the check alive: a check that demands one
particular answer gets silenced wholesale the first time a product legitimately
needs the other one.

**The first one (tag `stapel_adoption`) — the anonymous axis.** Premise:
`stapel-auth`'s `AUTH_ANONYMOUS` is on, so guest sessions exist and a guest is
`request.user.is_authenticated`. Obligation: a view whose *whole* gate is a
bare `IsAuthenticated` therefore admits guests, and nothing in its source says
whether that was meant. Waiver: any of three explicit answers.

```python
from stapel_core.django.api.permissions import (
    ANONYMOUS_ALLOWED, ANONYMOUS_DENIED, IsNotAnonymousUser,
)

class CreateRoomView(APIView):                 # 1. keep guests out, enforced
    permission_classes = [IsAuthenticated, IsNotAnonymousUser]

class RoomInfoView(APIView):                   # 2. a more specific gate
    permission_classes = [IsAuthenticated, HasRoomAccess]

class JoinRoomView(APIView):                   # 3. guests are the product
    permission_classes = [IsAuthenticated]
    stapel_anonymous_access = ANONYMOUS_ALLOWED
```

Only the view that says nothing is red. `stapel_anonymous_access` takes exactly
`ANONYMOUS_ALLOWED` / `ANONYMOUS_DENIED` — a `stapel_`-prefixed name nothing in
Django or DRF carries (it cannot appear by accident) with a closed vocabulary
(a misspelled value is reported, never read as a declaration).

| id | level | meaning |
|---|---|---|
| `stapel_core.adoption.E001` | Error | a view **in this project's own source** gates on bare `IsAuthenticated` with no stance declared anywhere in its MRO |
| `stapel_core.adoption.E002` | Error | `stapel_anonymous_access` is set to something that is not a stance |
| `stapel_core.adoption.W001` | Warning | `DEFAULT_PERMISSION_CLASSES` is *itself* bare `IsAuthenticated` — reported once, at the setting, not once per view |
| `stapel_core.adoption.W002` | Warning | the same silence, but in a view that arrived in an installed `stapel_*` wheel |
| `stapel_core.adoption.W003` | Warning | the gate, **run**, refuses an unauthenticated caller and admits a guest — in a view the four above read as having taken a position |

**W003 — why route 2 above proves nothing.** "Any other permission class
alongside `IsAuthenticated` means the view took a position" is an inference
from a name in a list, and it is wrong whenever that class asks an *orthogonal*
question. Measured in stapel-gdpr, 2026-09-10: five user-facing views gated on
`[IsAuthenticated, AccountNotClosed]`. `AccountNotClosed` asks whether an
account is being erased — a guest passes it, and it says nothing about
identity. All five admitted guest sessions with E001/W002 silent, and the only
two views the check *did* report were the ones without a companion class.
Static inspection cannot tell an identity gate from a business gate: both are
bare names in a list.

So W003 asks the same question of the gate instead of its spelling. It builds
the view's whole permission stack and calls `has_permission` twice — once with
Django's `AnonymousUser`, once with a duck shaped like the stapel-auth guest
row (`is_authenticated=True` **and** `is_anonymous=True`) — and reports only
the genuinely ambiguous combination: **refused unauthenticated, admitted guest,
no stance declared.** A view that admits both is public and the axis says
nothing about it; a view that refuses both already keeps guests out. Views the
static check covers are left to it (bare `IsAuthenticated` → E001/W002; the DRF
project default → W001), so one view never draws two findings.

W-level for a reason of its own, not W002's: the verdict is *derived by running
code against a synthetic principal*, not read off the source. And a gate that
**raises** while being probed — it queries the database, calls a seam, reads a
request attribute the probe did not fake — yields no verdict at all: that view
is skipped in silence, never reported. A guess dressed as a finding is worse
than no finding.

Two deliberate asymmetries, both about keeping the check un-mutable:

- **views that never wrote a `permission_classes` line are not reported.** They
  inherit the project default; charging each of them for a decision made in
  `settings.py` is a flood, so W001 reports the decision once where it lives.
- **level follows who can act.** E-level findings become deploy blockers via
  `stapel_preflight`; blocking a deploy on a file that lives in someone else's
  wheel is how a whole tag ends up in `SILENCED_SYSTEM_CHECKS`. Library-side
  silence is the same finding at W-level (W002 names the package), to be fixed
  at the modules' release cadence.

Does **not** catch: authorization done inside the view body (report it with
`ANONYMOUS_DENIED`, which also makes it discoverable from the class header);
whether an `ANONYMOUS_ALLOWED` view is *correct* (it is a declaration of
intent, not a proof); non-DRF views gated by `login_required`, which has the
same guest ambiguity and is invisible here; a gate W003 cannot run (a
deliberate hole — the alternative is a check that reports whatever it failed to
evaluate); `has_object_permission`, since W003 asks only the question DRF asks
before dispatch.

**Shared surface survey (`django/urlsurvey.py`).** Every check that reasons
about the *actual HTTP surface* — §37 mount containment and this one — walks
the resolver through the same primitives (`iter_surface()`, `iter_url_patterns`,
`path_segments`, `callback_owner_app_label`). Written once they are a
mechanism; the `stapel_mounts` private names re-export from there unchanged.

### Contract checks — a route the schema cannot see (`django/contract_checks.py`)

The third user of the surface survey, and a check about **documents rather
than behaviour**. A service's `docs/schema.json` is emitted by drf-spectacular,
which describes DRF views; a plain Django `View` mounted under the API prefix
is skipped in silence. The route is live, clients poll it, and the document
every consumer generates against does not mention it — while the contract gate
passes, because a gate cannot notice the absence of something it was never told
about. The green tick is over a surface smaller than the one the service
serves.

Found on this library's own `JWTStatusView` (0.85.0): mounted by an installed
module at `…/api/v1/jwt/status/`, polled by the admin session-timeout widget on
every open admin tab, and absent from the consumer's schema for as long as it
existed. The view moved to DRF in the same release; the check is so the next
one is named at `manage.py check` time.

| id | level | meaning |
|---|---|---|
| `stapel_core.contract.W001` | Warning | a route with an `api` path segment whose view is not a DRF view and declares no exemption — drf-spectacular emits no path for it |
| `stapel_core.contract.W002` | Warning | `stapel_contract_exempt` is set to something that is not an exemption (a typo must not read as a declaration) |

The waiver keeps the genre's shape — **an explicit answer instead of silence**:

```python
from stapel_core.django.contract_checks import contract_exempt

@contract_exempt("Prometheus text exposition — a scrape target is not a client")
def prometheus_metrics(request):
    ...

class EventStreamView(View):
    stapel_contract_exempt = "SSE — DRF has no renderer for a live stream"
```

`True` is the bare marker; a string is better, because the reason is what a
reader of `docs/schema.json` will want six months later. Both answers are
green; only silence is the finding. This library's own probe surface
(`get_health_urls()` — health, readiness, liveness, metrics, version) is
declared this way: every service mounts it, so leaving it silent would have
made the check arrive as a five-finding flood.

W-level throughout, for the reason W002 is W-level in the adoption family: the
route is usually mounted from somebody else's wheel, and an Error there would
block deploys over a file the reader cannot edit. The package name is in the
message so the fix can be asked for where it belongs.

Does **not** catch: a DRF view drf-spectacular still cannot describe well
(being a DRF view is necessary, not sufficient — `stapel-tools`' schema lint
asks that question against the emitted document); an API served under a prefix
that is not the §37 `api` segment; whether the emitted operation is *correct*.

### Lifecycle-pair checks — a merge is not a delete (`comm/lifecycle_checks.py`)

The second adoption check, and the first whose **premise is a subscription
rather than a setting**: an app that told the action registry it cares about
`user.deleted` has, by that fact, opinions about the rest of an account's life
cycle — whether it wrote them down or not.

Premise: the app subscribes to `user.deleted`. Obligation: `user.merged`
(stapel-auth 0.30.0 — a guest account folded into a survivor on sign-in) is
the *opposite* instruction on the same tables, and it re-parents rows instead
of erasing them. Waiver: any handler at all, including a no-op that says there
is nothing to re-parent.

An app that answers only the delete half is not neutral about the merge half —
it has a silent wrong answer for it. The merged user's wallet, profile, prompt
log or listing keeps pointing at an id that can no longer sign in: invisible to
the survivor, and never erased, because no erasure was ever requested for it.
Nothing raises, nothing retries, nothing is logged; each library's own tests
pass, because the handler that is missing is the one nobody wrote a test for:
a seam defect, invisible to every isolated suite that straddles it.

| id | level | meaning |
|---|---|---|
| `stapel_core.lifecycle.E001` | Error | an app handles a lifecycle action whose companion action has no handler anywhere in that app (today: `user.deleted` without `user.merged`; `user.deletion_initiated` without `user.deletion_cancelled`, 0.94.0) |

```python
@on_action("user.merged")
def handle_user_merged(event):
    """No per-user rows here — nothing to re-parent."""
```

That is a green answer, and it is worth the check on its own: afterwards "this
module holds nothing that survives a merge" is a fact someone wrote down
instead of an absence a reader has to prove. The check never demands a merge
*policy* — summing two wallets, keeping the survivor's profile, re-pointing
rows or doing nothing are all the library's call — because a check that
demands one answer gets silenced the first time a product legitimately needs
another.

`LIFECYCLE_PAIRS` is the table (`{cause: companion}`), and the extension point:
a future `user.anonymized` pairs the same way.

**Attribution.** A handler is charged to the app whose `AppConfig.name` is the
longest prefix of its defining module; a handler from a module no installed app
claims is reported under its top-level package. Handlers core subscribes on a
library's behalf — the `user.deleted` closure built by
`stapel_core.gdpr.register_gdpr_owner` — carry a `stapel_handler_module` stamp
naming the library that asked for them (taken from the calling frame, i.e. that
library's `AppConfig.ready()`), so the finding says `stapel_calendar`, not
`stapel_core`. Without the stamp every gdpr owner in the fleet would have been
charged to core and the check would have named the one package that cannot fix
it.

**Does not catch:** a `user.merged` handler that is registered but wrong (it is
a declaration, not a proof); re-parenting done by a raw SQL migration or a
signal rather than an action subscriber; an app that holds per-user rows and
subscribes to *neither* event — nothing in the registry makes that app
discoverable, and inventing one would mean guessing which FK is "a user".

### Celery-optional jobs — `@background_task` (`background.py`)

A library's background job (thumbnails, exports, sweeps) is declared with
`@background_task(name=None, **options)`: a celery `shared_task` under
`<module>.<function>` (or *name*) when celery is importable, an `InlineTask`
whose `delay`/`apply_async` run the function in the calling process
otherwise. Libraries keep celery as an optional extra and never write their
own import shim; `bind=True` works in both faces (inline `self.retry(exc=)`
raises `exc`).

### A worker must consume its own default queue — `django/celery_consumer_guard.py`

`django/celery_checks.py` (`stapel_celery` E001/W002) closes the half of the
queue-ownership class a Django system check can see. This closes the half it
cannot see **by construction**: `manage.py check` runs in a process with no
worker in it and no command line to read, so nothing ever compared the queues a
worker consumes with the queue its own beat publishes to.

Measured on a client stand, 2026-09-09. A worker was started as
`celery -A core worker -Q cdn,thumbnails,previews,celery` while its settings
said `CELERY_TASK_DEFAULT_QUEUE = "stapel_cdn"`. **`-Q` replaces the consumed
set, it does not extend it** (`WorkController.setup_queues()` →
`app.amqp.queues.select()`, which overwrites `_consume_from`), so the default
queue was consumed by nobody: every beat entry and every unrouted task —
including this library's own `taskstore.sweep_tasks` — piled up unread,
**27,234 messages over months**, and because the sweep is what wakes a retry
held on `not_before`, every failed task in that service was "retrying" forever
and never retried. Nothing was red: the container was up, the four named queues
drained, the error rate was zero. Renaming the default queue moved the leak.

The guard hangs off Celery's `celeryd_after_setup` — the earliest point at
which `app.amqp.queues.consume_from` is the real consumed set (`-Q` has been
applied, no broker connection yet); Celery's own comment at that `send()` says
so. Installed by `stapel_core.django`'s `ready()` next to the observability
hook, so **no service opts in**; a project without that app installed writes
`from stapel_core.django.celery_consumer_guard import install; install(force=True)`
in `config/celery.py`.

| Consumed set | Result |
|---|---|
| contains `task_default_queue` | silent |
| does not | `PartialConsumerError` — the worker refuses to start |
| does not, and `STAPEL_CELERY_ALLOW_PARTIAL_CONSUMER = True` | warning, the worker starts |
| misses a queue named in `task_routes` | warning, per queue |

Fail-closed for E001's reason: a worker that leaves its own queue unconsumed is
a correct-looking process from every angle a monitor has, so a warning would
join the noise it exists to interrupt. The refusal names the missing queue, the
consumed set and both repairs (drop `-Q`, or include the default in it).

**Raising takes care, and this is the part to copy.** Celery's `Signal.send`
catches every `Exception` a receiver raises, logs it and carries on — a plain
`raise RuntimeError` in a Celery signal handler is *logged and ignored*.
`PartialConsumerError` derives from `SystemExit`, a `BaseException`, so it
escapes that `except`, escapes `Worker.on_start` and lands in
`WorkController.start`'s `except SystemExit: self.stop(exitcode=exc.code)`. The
message is the exit code, so it reaches stderr even where logging is not set up.

**Does not catch:** whether some *other* worker in the fleet consumes the queue
— this guard sees one process, which is why the routed-queue finding is a
warning and why a split-worker deployment that sets
`STAPEL_CELERY_ALLOW_PARTIAL_CONSUMER` must itself ensure some worker consumes
the default queue. `task_routes` given as a callable or a dotted path to a
router is not read at all: asking a router where a task goes means running host
code at worker startup.

### Deployment postures and their stage — `STAPEL_POSTURE` (`django/presets.py`)

A posture is the handful of settings that decide *what kind of installation
this is*: does a person off the street get an account, and does that account
get a mandate. `private_space(door=..., stage=...)` and
`public_space(stage=...)` return per-namespace dicts a settings module
**spreads** — values, not runtime indirection — and
`check_posture_coherence` (tag `stapel_presets`) re-derives the posture from
the `STAPEL_POSTURE` manifest and compares it with what the deployment
actually runs. The manifest records the preset NAME and OPTIONS only; a
manifest carrying values could be edited into agreement with a drifted
setting.

```python
from stapel_core.django.presets import private_space

_preset = private_space(door="requests", stage="live")
STAPEL_POSTURE = _preset["STAPEL_POSTURE"]
STAPEL_AUTH = {**STAPEL_AUTH, **_preset["STAPEL_AUTH"]}
STAPEL_WORKSPACES = {**STAPEL_WORKSPACES, **_preset["STAPEL_WORKSPACES"]}
```

**Stage — production, and not yet launched.** A stand can be run as
production (public host, real TLS, real data) while nobody has been told
about it. On such a stand a mock OTP channel is a decision, and the only way
to keep it used to be `SILENCED_SYSTEM_CHECKS`, which erases the finding and
records no intent. `stage` is that intent, admissible values `live` (the
default) and `prototype`:

| | `live` | `prototype` |
|---|---|---|
| `USE_MOCK_SMS_OTP` / `USE_MOCK_EMAIL_OTP` in the spread | pinned `False`, security-relevant (E001 on override) | **absent** — the deployment sets them, the check has nothing to compare |
| a library's Error about a stub channel | unchanged | Warning under the caller's own id, same text plus `PROTOTYPE_STAGE_NOTE` |
| everything else the posture says | identical | identical |

Two helpers, for the modules that own such checks:

```python
from stapel_core.django.presets import stage, stage_finding

stage()  # -> "live" | "prototype" | None  (None: no posture declared)

@checks.register("stapel_auth")
def check_mock_otp_disabled_in_production(app_configs=None, **kwargs):
    ...
    return [stage_finding(error, warning_id="stapel_auth.W011")]
```

`stage_finding(finding, *, warning_id)` returns *finding* unchanged when the
stage is `live` or undeclared. In the `prototype` stage it returns a
`checks.Warning` under `warning_id` with the same message, hint and object,
plus one sentence: *"Declared posture stage is prototype: this is expected
until launch. Flip the posture to stage="live" before the deployment is
advertised; the same finding is then an error."* The id mapping is the
caller's — the error id travels on the finding, the warning id is named at
the call site, so the pair is greppable in the module that owns both.

**W003 keeps the stage from outliving its reason.** A declared `prototype`
stage with no mock one-time-code channel on and a real email backend is a
warning: *either flip to live or say what is stubbed*. `DEBUG=False` and a
public `ALLOWED_HOSTS` are deliberately not part of it — a prototype IS
production, unadvertised.

| id | level | when |
|---|---|---|
| `stapel_core.presets.E001` | security-critical error (waiver only) | a security-relevant posture value is overridden |
| `stapel_core.presets.E002` | error | `STAPEL_POSTURE` malformed, unknown preset, or options the preset refuses |
| `stapel_core.presets.W001` | warning | a non-security posture value differs |
| `stapel_core.presets.W002` | warning | a declared `STAPEL_RETIRED_ENV` variable is still set here |
| `stapel_core.presets.W003` | warning | `prototype` stage declared and nothing prototypical is on |

**Is this host reachable? (`django/hosts.py`).** `looks_public(host)` is the
one classifier the checks that ask share — localhost/loopback, `.local`,
`.localhost` and the private IPv4 prefixes are local, everything else is
public. `"*"` is not a host name and is not classified here; a caller reading
`ALLOWED_HOSTS` decides what a wildcard means for its own finding.

## Anti-patterns

- **Do not sync an account-lifecycle flag from a token claim.** A token asserts the state of the moment it was minted for the rest of its life, so a claim that can write `is_active` can reactivate a row and then satisfy the gate that reads it. Lifecycle travels in the revocation namespace; the local column is a local decision.
- **Do not resolve an identity from a token you did not mint without checking its audience.** `OAuthProvider.get_user_data` answers "who is the holder of this token", never "may this token speak for that person here". Run `check_audience` first for any caller-supplied token, and leave `verifies_audience = False` on a provider you cannot actually introspect — a provider that looks verified but is not is worse than one that plainly refuses.
- **Do not import other stapel modules from core** (or from each other).
  Cross-module communication is comm Actions/Functions/Tasks by string name
  only. Core cannot even validate another module's registry (see
  `notifications/publish.py` — payload shape only, by design).
- **Do not bypass the outbox for side effects.** `emit()` inside
  `transaction.atomic()` guarantees the event exists iff the transaction
  committed. Calling `bus.publish()` directly from request code, or setting
  `OUTBOX_ENABLED = False` outside tests, breaks that guarantee.
- **Do not emit outside the mutating transaction, and never swallow an emit
  failure.** Use `mutate_and_emit()` (above); `save()`-then-`emit()` without
  a shared atomic block, `try/except` around `emit`, and `emit` inside
  `on_commit` callbacks are all flagged by the emit-check gate and the
  `EMIT_OUTSIDE_ATOMIC` runtime guard.
- **Do not leave a declared `emit_*` helper uncalled.** A schema'd
  `events.emit_foo` nobody in the package ever calls is a contract the
  consumer waits on forever (EMIT005); wire it or delete it, or suppress
  with a named reason if it is genuinely triggered only from outside the
  repo.
- **Do not hardcode transports in module code.** `ACTION_TRANSPORT`,
  `FUNCTION_TRANSPORT`, `TASK_DISPATCH`, `STAPEL_BUS_BACKEND` are deployment
  configuration; module code must work identically in monolith (inprocess)
  and microservices (bus/nats/http) modes.
- **Do not monkey-patch registries or core internals.** Every registry
  (`factor_registry`, `flow_registry`, `action_registry`,
  `function_registry`, error registry, `gdpr_registry`) has a public
  registration function — use it. `clear()` methods are tests-only.
- **Do not return bare DRF `Response` from views or invent error shapes.**
  Use `StapelResponse` / `StapelErrorResponse` and registered error keys —
  linters and clients depend on the envelope.
- **Do not swallow Function failures into fail-open defaults on
  security-relevant paths** (`comm.call` docstring); the verification policy
  module shows the correct fail-safe pattern.
- **A best-effort `try/except` around a network call is only correct paired
  with two other things**, never on its own
  (docs/pending/env-address-class-v2.md §3.6, motivated by a client's
  LiveKit twirp calls — host-kick and room-PIN wrapped every failure in
  `try/except` + `logger.warning` and then silently did nothing in
  production for as long as LiveKit was unreachable, with no signal anywhere
  an operator would look): (a) `logger.error`, not `.warning` — a warning
  that fires for days in production is invisible by construction, and (b) a
  `register_dependency_check(name, probe, critical=...)`
  (`django/monitoring/health.py`, next to `register_metrics_exporter`) on the
  same probe, so the first failed call lights up `checks{}` on
  `/api/health/` and `stapel_dependency_up{dependency=...}` on
  `/api/metrics/` instead of nowhere. `critical=False` (the default) keeps
  the process at HTTP 200/`degraded` — a downed non-essential dependency must
  not take the rest of the product's surface down with it (the same blast-
  radius argument as the nginx upstream gate, §2 of that document);
  `critical=True` is for a dependency this process cannot serve its purpose
  without, and flips readiness to 503 — but only on a **determined** failure.
- **Do not answer a question you could not ask.** A dependency probe has
  three answers: `True`, `False`, and `None` for "I could not ask". Returning
  a truthy sentinel for the third one is the defect that let a stand run
  twelve hours on an unmigrated schema while reporting healthy — `ok =
  bool(probe())` coerced "unknown" to "ok". An undetermined dependency is
  rendered as `"unknown"` in `checks{}` (distinct from `"error"`), **omits**
  its `stapel_dependency_up` sample rather than dropping it to `0` (a series
  falling to zero because nobody could ask is a false verdict an alert would
  fire on) while `stapel_dependency_probe_ok` goes to `0` so the silence is
  itself alertable, and does **not** take the process out of rotation: an
  inability to ask is not proof the dependency is down, and every replica
  loses the same probe at the same instant.
- **Do not supply a container-shaped setting from a bare environment
  variable.** `AppSettings` refuses it (`ImproperlyConfigured`, plus
  `stapel_core.conf.E002` at `manage.py check` time) for every key whose
  declared default is a `list`/`tuple`/`set`/`dict`. `DATA_OWNERS=auth,profiles`
  read as a string iterates character by character into a dozen owners named
  `a`, `u`, `t`, `h`, `,` — each of them a `str`, so every downstream type
  check passes and GDPR erasure gets certified against nonsense. The value's
  home is the `STAPEL_<MOD>` dict in the settings module. An empty or
  whitespace-only variable (`DATA_OWNERS=`) is unset: the default applies and
  nothing is reported.
- **Do not read `getattr(settings, ...)` ad hoc in a stapel package** — expose
  an `AppSettings` namespace so keys, defaults and dotted-path seams stay
  discoverable.
- **Do not hardcode root-relative URL paths** (`"/auth/admin/login/"`,
  `redirect("/admin/")`, `build_absolute_uri("/auth/api/...")`). Every such
  string silently assumes the module sits at the domain root and 404s the
  moment the deployment mounts the project under a prefix. Use `reverse()`,
  URL names in settings, or the mount registry (`django/mounts.py`).
- **Do not redirect to a value from the request unchecked**, and do not write
  another check for it: `safe_redirect_path()` (`django/redirects.py`).
- **Action subscribers must be idempotent** — delivery is at-least-once
  (outbox retries, broker redelivery).

## App-layer override vs upstream contribution

Rule of thumb:

- **Business/deployment-specific** → override in the app layer via the
  points above: settings namespaces and `import_strings` dotted paths,
  custom bus backend / comm transport / task executor dotted paths,
  `register_factor`, `register_service_errors`, `GDPRProvider`, captcha
  backend, signal receivers, spectacular hooks, `flows.py` in your app.
  If a behavior can only be changed by editing this package, that missing
  seam is itself an upstream issue.
- **Generic fix or gap** (bug, missing extension point, a backend/factor
  useful to every deployment) → upstream contribution to this repository:
  see [CONTRIBUTING.md](CONTRIBUTING.md). Keep the diff inside this module,
  free of business identifiers.
