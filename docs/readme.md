## Quick start for a new Django service

Add to `INSTALLED_APPS`:

```python
INSTALLED_APPS = [
    ...
    'stapel_core.django',
    'stapel_core.django.users',   # if using the shared User model
]
```

## Modules

### `stapel_core.captcha` — Pluggable captcha verification

Backend-agnostic captcha interface. Supports Cloudflare Turnstile, Google
reCAPTCHA v2, hCaptcha, and custom backends.

**Settings** (per service, in `settings/base.py`):

```python
STAPEL_CAPTCHA = {
    'BACKEND': env.str('CAPTCHA_BACKEND', 'turnstile'),
    'SECRET': env.str('CAPTCHA_SECRET', None),  # absent → disabled
}
```

**Auto-disable**: if the secret is `None` or empty, `build_verifier`
returns `NoopVerifier` regardless of backend. No separate toggle needed.

**DRF integration** (add mixin to any serializer):

```python
from stapel_core.django.captcha import CaptchaMixin

class MySerializer(CaptchaMixin, serializers.Serializer):
    captcha_token = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        self._require_captcha_if_configured(attrs)
        return attrs
```

**Custom backend** — subclass `CaptchaVerifier` and point to it via a dotted
import path:

```python
from stapel_core.captcha import CaptchaVerifier

class MyCaptchaVerifier(CaptchaVerifier):
    def verify(self, token: str, ip: str | None = None, *, level: str | None = None) -> bool:
        return my_service.check(token, self.secret)
```

```python
# settings.py
STAPEL_CAPTCHA = {'BACKEND': 'myapp.captcha.MyCaptchaVerifier', 'SECRET': 'my-secret'}
```

**Tiered challenge policy** — instead of a binary on/off, protect a view with
a strictness level derived from the client's network class (via
`stapel_core.netintel`):

```python
from stapel_core.django.captcha import captcha_protected

class RegisterView(APIView):
    @captcha_protected(action="register")
    def post(self, request): ...
```

Levels: `none < invisible < interactive < interactive+ratelimit < block`.
The default matrix (overridable via `STAPEL_CAPTCHA["CHALLENGE_MATRIX"]`,
merged over the defaults) maps residential/unknown → invisible,
datacenter/vpn → interactive, tor → interactive+ratelimit. Per-action
overrides: `STAPEL_CAPTCHA["ACTION_OVERRIDES"] = {"register": "+1"}` (bump one
level) or `{"payout": {"vpn": "block"}}`. The whole policy is swappable via
`STAPEL_CAPTCHA["CHALLENGE_POLICY"]` (dotted path to a `ChallengePolicy`).
`block` returns 403 `error.403.network_blocked`; rate limiting is not done
here — middleware reads `request.stapel_challenge_level`. With no netintel
provider configured every request classifies as `unknown` → behavior is
identical to the classic binary captcha.

---

### `stapel_core.netintel` — IP intelligence (network class + geo)

`classify_ip(ip) -> IpProfile{kind, asn, asn_org, country, confidence}` and
`country_of(ip)`. Kind vocabulary: `residential | datacenter | vpn | tor |
unknown`. Results are cached in the Django cache; provider errors fail open
to `unknown` and never raise.

```python
STAPEL_NETINTEL = {
    # dotted path / class / instance of a NetIntelProvider (replace seam)
    "PROVIDER": "stapel_core.netintel.providers.MaxMindProvider",
    "MAXMIND_ASN_DB": "/var/geoip/GeoLite2-ASN.mmdb",
    "MAXMIND_COUNTRY_DB": "/var/geoip/GeoLite2-Country.mmdb",
    "MAXMIND_ANONYMOUS_DB": "/var/geoip/GeoIP2-Anonymous-IP.mmdb",
}
```

Built-in providers: `NullProvider` (default — always `unknown`),
`MaxMindProvider` (offline mmdb, `pip install stapel-core[netintel-maxmind]`),
`HttpJsonProvider` (ipinfo/IPQS-style HTTP APIs via `HTTP_URL_TEMPLATE` /
`HTTP_API_KEY` / `HTTP_RESPONSE_MAPPER`). The client address itself comes
from `stapel_core.security.client_ip(request)`, which honors
`STAPEL_SECURITY["TRUSTED_PROXY_HEADER"]` (default: `REMOTE_ADDR` only —
proxy headers are spoofable unless your edge overwrites them).

`residential` is a claim that requires evidence, and `MaxMindProvider` has
exactly one source of it: the Anonymous-IP database consulted and not listing
the address. Configure `MAXMIND_ANONYMOUS_DB` or the kind stays `unknown`
with `confidence=None` — a known ASN is not evidence of a residence, and the
`HOSTING_ASNS` fallback list can promote an address to `datacenter` but never
demote one to `residential`. `asn`/`asn_org`/`country` still travel with an
`unknown` profile.

System checks (W-level, never blocking): `stapel_core.netintel.W001`
(`PROVIDER` unimportable), `W002` (not a `NetIntelProvider`), `W003` (the
seam is configured or depended on, but `PROVIDER` is still the default
`NullProvider`, so every rule keyed on network class is dead code).

---

### `stapel_core.verification` — Step-up verification

Attach an OTP/TOTP/passkey requirement to any endpoint without baking factor
logic into it. Without a fresh grant the request is refused with 403 and a
structured challenge envelope; any one of the listed factors completes it.

```python
from stapel_core.verification import requires_verification

class PayoutView(APIView):
    @requires_verification(scope="payout", factors=["otp_email", "totp"], max_age=300)
    def post(self, request): ...
```

Challenges, grants and stateless tokens live in a **fleet-wide** cache
namespace (`STAPEL_VERIFICATION["GRANT_NAMESPACE"]`), not the service's own
`KEY_PREFIX`, so a step-up completed in one service counts in the peer that
demanded it.

Every record has a public verb that removes it again — and each one **reports
what it did** instead of returning `None`:

| Verb | Removes | Returns |
|---|---|---|
| `drop_challenge(challenge_id)` | the challenge | `DropReport` |
| `drop_verification_token(token)` | one stateless verification token | `DropReport` |
| `revoke_grants(user_id, scopes)` | that user's grants | `list[DropReport]` |

```python
from stapel_core.verification import drop_challenge

assert drop_challenge(challenge["challenge_id"])          # truthy only if DROPPED
```

The report's `outcome` is `DROPPED`, `NOT_FOUND`, `STILL_PRESENT` or
`UNAVAILABLE`, and everything but `DROPPED` is logged with the namespace.
**Never delete these keys through `django.core.cache.cache`**: it computes a
different key, removes nothing, and cannot tell you so — the mistake that
killed a consumer release before 0.46.0. Note what that call actually returns
there: `False`, not `None`. It was never the absence of a return value that hid
the defect; the return was a truthful answer about a key the module never
writes, which is no evidence about the record you meant.

Since 0.47.0 **every removal in the package** speaks this one vocabulary
(`stapel_core.core.drop`), measured the same way — read, delete, read back:
`lift_tombstone`, `unblacklist_user`, `TokenBlacklist.remove_from_blacklist` /
`clear_all`, `OneTimeCodeStore.discard` / `unblock`,
`invalidate_mandate_cache`, `invalidate_policy_cache` and
`invalidate_membership_cache`. The four that returned `True` for "the call did
not raise" no longer do; the costliest of them, `lift_tombstone`, is called by
an operator restoring a wrongly deleted user.

---

### `stapel_core.django.jwt` — JWT authentication

Unified JWT provider (singleton). Supports HS256 and RS256.

```python
from stapel_core.django.jwt.provider import jwt_provider

access, refresh = jwt_provider.create_tokens(user)
payload = jwt_provider.validate_token(access_token)
```

**Settings**:

```python
JWT_ALGORITHM    = 'HS256'           # or 'RS256'
JWT_SECRET_KEY   = 'your-secret'     # HS256
JWT_PRIVATE_KEY  = '...'             # RS256
JWT_PUBLIC_KEY   = '...'             # RS256
JWT_ISSUER       = 'https://yourapp.com'
JWT_AUDIENCE     = None
JWT_ACCESS_TOKEN_LIFETIME  = 900     # seconds
JWT_REFRESH_TOKEN_LIFETIME = 604800  # seconds
```

---

### `stapel_core.django.jwt.authentication` — JWT cookie auth

`JWTCookieAuthentication` reads JWT from `access_token` cookie or
`Authorization: Bearer <token>` header.

```python
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'stapel_core.django.jwt.authentication.JWTCookieAuthentication',
    ],
}
```

---

### `stapel_core.django.api` — DRF utilities

| Symbol | Purpose |
|---|---|
| `StapelDataclassSerializer` | Serializer that maps `@dataclass` fields |
| `StapelResponse(serializer)` | Wraps `.data` automatically |
| `StapelErrorResponse(status, ERR_KEY)` | Structured error response |
| `StapelValidationError(ERR_KEY)` | Raises DRF validation error with error key |
| `register_service_errors(dict)` | Registers error messages for a service |
| `AnchorPagination` / `CreatedAtAnchorPagination` | Cursor-style paginators; timestamp anchors are tie-safe on `(value, pk)` |

---

### `stapel_core.bus` — Event bus

Transport-agnostic event bus: in-memory backend for tests/dev, Kafka, NATS
JetStream, or Redis Streams for production — pick one via
`STAPEL_BUS_BACKEND` (or bring your own `BusBackend` subclass).

**Publish** (sync, fire-and-forget):

```python
from stapel_core.bus import publish, Event

publish('user.created', Event(
    event_type='user.created',
    service='auth',
    payload={'user_id': '...'},
))
```

**Consume** by subclassing the management-command base:

```python
from stapel_core.bus import BaseBusConsumerCommand, Event

class ConsumeUsers(BaseBusConsumerCommand):
    topics = ['user.created']
    consumer_group = 'notifications'

    def handle_event(self, event: Event) -> None:
        ...
```

Backend is selected via the `STAPEL_BUS_BACKEND` env var or Django setting
(shorthand `memory` / `kafka` / `nats` / `redis_streams`, or any dotted
path). Default is `memory` (`stapel_core.bus.backends.memory.MemoryBus`);
production picks one of `stapel_core.bus.backends.kafka.KafkaBus`,
`stapel_core.bus.backends.nats.NatsJetStreamBus`, or
`stapel_core.bus.backends.redis_streams.RedisStreamsBus` (needs
`pip install 'stapel-core[kafka]'` / `[nats]` / `[redis-bus]` respectively —
see `MODULE.md` for connection settings and delivery semantics).

A NATS publish gives up after `STAPEL_BUS_CONNECT_TIMEOUT` (3 s, first
connection) or `STAPEL_BUS_PUBLISH_TIMEOUT` (3 s, ack), and for
`STAPEL_BUS_CONNECT_RETRY_SECONDS` (5 s) after a failed connect it does not wait
at all. With the outbox, `emit()` loses nothing by it: the row stays and
`manage.py dispatch_outbox` sends it. Several relays can run at once: with
`SKIP LOCKED` (PostgreSQL) no two send the same row at the same time, on SQLite
they can. Delivery is at least once either way.

---

### `stapel_core.notifications` — Push notifications

```python
from stapel_core.notifications import request_notification

request_notification(
    notification_type='welcome',
    user_id=str(user.id),
    email=user.email,
    variables={'name': user.username},
    source_service='auth',
)
```

---

### `stapel_core.oauth` — OAuth provider registry

Provider classes (`GoogleProvider`, `GitHubProvider`, etc.) and registry for
OAuth consumer flows (when your service accepts OAuth logins from external
providers).

---

### `stapel_core.gdpr` — GDPR utilities

Account closure requests, data export, re-registration hashes.

---

## Running tests

```bash
cd iron-common-python
pip install -e '.[dev]'
pytest stapel_core/tests/ -v
```
