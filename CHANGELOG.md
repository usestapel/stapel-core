# Changelog

## [0.109.7] - 2026-12-31

Patch: an authentication class of the host's own can import
`enforce_expected_account` at the top of its module.

### Upgrade

No migration, no new setting; the answers are those of 0.109.6. A host that
moved the import into `authenticate` can leave it there or move it back.

### Fixed

- A process did not start when a class in
  `REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"]` imported
  `stapel_core.django.jwt.expected_account` at the top of its module, as the
  example of 0.109.6 does. The same held for permission, throttle, renderer and
  parser classes, and for `stapel_core.django.api.errors`,
  `stapel_core.django.errors`, `stapel_core.django.captcha`,
  `stapel_core.django.jwt.delegation`, `stapel_core.django.jwt.delegation_access`,
  `stapel_core.verification.errors` and `stapel_core.gateway`. These modules no
  longer import the views of DRF. `ErrorKeysView`, `GatewayInvokeView` and
  `get_gateway_urls` are loaded at first use and are imported from where they
  were.
- ``APIView`` can no longer be imported from
  ``stapel_core.django.api.errors``: import it from ``rest_framework.views``.
  ``ErrorKeysView.__module__`` is now
  ``stapel_core.django.api.error_keys_view``; the public import path and pickles
  of 0.109.6 work as before.

  Modules made of views still belong in a method of such a class:
  `stapel_core.comm.http`, `stapel_core.gateway.http`,
  `stapel_core.django.api.revision`, `.api.routers`, `.api.views`,
  `stapel_core.django.jwt.views`, `stapel_core.django.openapi.schemas`,
  `stapel_core.django.sites.urls` and `.sites.views`.

### For client authors

- A logout with `X-Stapel-Expected-Account` and an expired access credential
  answers 401. The client renews once, without the header, and repeats the
  logout with it. When the renewal is refused as well, the session is over. The
  client does not drop the header to get the logout through.

## [0.109.6] - 2026-12-31

Patch: a host with an authentication class of its own can take part in
`X-Stapel-Expected-Account`.

### Upgrade

No migration. A host that changes nothing gets the same answers as from
0.109.5, `capabilities.expected_account` included.

**A host with an authentication class of its own** (one that is not
`JWTCookieAuthentication` or a subclass that keeps its `authenticate`) does
three things:

1. It makes one call in `authenticate`: the id first, the row after. `None`
   when the class recognises nobody.
2. It sets `checks_expected_account = True` on the class.
3. Without `JWTAuthMiddleware`, it sets `STAPEL_EXPECTED_ACCOUNT_CHECKED = True`
   (or the environment variable, with the shared settings).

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

`manage.py check` names the classes that do not compare. The third step makes
`capabilities.expected_account` in `GET <prefix>api/version/` `true`: clients
that read it then send the header, and across origins
`x-stapel-expected-account` belongs in `CORS_ALLOW_HEADERS`, as with the
middleware.

`true` says that the service understands the header, not that every address
compares. With `JWTAuthMiddleware` a request is compared with the account the
middleware resolves from the JWT or the session; with the setting it is the
host's own statement. The checks cannot judge a view that chooses its
authenticators itself, a plain Django view that identifies the caller itself,
a view with
`authentication_classes = []` that does the same, another URLconf
(`request.urlconf`), or sockets. A host keeps its own protection
for every address it has not tested with another account's id, and in any case
while a check names a class.

### Added

- `enforce_expected_account(request, account, authenticator=None)` in
  `stapel_core.django.jwt.expected_account`: the comparison and the answers of
  core's own class, for an authentication class of the host's. *account* is an
  id (a string, an integer, a UUID, or the type of the user key), an instance
  of the user model, or `None`; anything else names no account and answers 409. A WebSocket middleware of the host's own passes its
  ASGI scope and closes with `close_code` of the exception; a client reads the
  code only after accept, a close before it is HTTP 403.
- `checks_expected_account = True` on an authentication class states that its
  `authenticate` makes the call. The system checks read it.
- `STAPEL_EXPECTED_ACCOUNT_CHECKED`, default `False`: a service without
  `JWTAuthMiddleware` states that it checks the header.
- System checks, level Info (`check --fail-level WARNING` is unchanged):
  `stapel_core.jwt.I006` for a service without `JWTAuthMiddleware` that does not
  state it, or states it while something does not compare;
  `stapel_core.jwt.I007` for authentication classes beside the middleware that
  do not make the call.
- `StapelServiceError.response_headers`: headers a subclass adds to its answer.

### Changed

- 409 `error.409.account_mismatch` and 400
  `error.400.expected_account_invalid` carry `Cache-Control: no-store`; in a
  DRF view when `REST_FRAMEWORK["EXCEPTION_HANDLER"]` is, or calls,
  `stapel_exception_handler`.

### For client authors

- Send the header on every request made for a signed-in person, reads and
  logout too, not only on queued writes. Not on sign-in, token refresh or "who
  am I" calls.

## [0.109.5] - 2026-12-29

Patch: a WebSocket handshake that offers a credential is answered on that
credential alone.

### Upgrade

**On stapel-realtime 0.3.2, install this release at once; until it is
installed, web clients should not send the bearer token as a subprotocol.** No
migration and no new setting. HTTP authentication is unchanged.

A client sends one of these, and is answered exactly as in 0.109.4:

- `Authorization: Bearer <jwt>`;
- the subprotocol pair `["bearer", "<jwt>"]` (in place of `bearer` also
  `authorization`, `access_token`, `jwt`, `token`), or the single value
  `"bearer.<jwt>"`;
- `?token=<jwt>`, where `STAPEL_WS_ALLOW_QUERY_TOKEN` or the posture allows it;
- the JWT cookie from a listed origin, with none of the above.

Check these before you upgrade; each closes 4401 now, also with a valid cookie:

1. A client that opens cookie sockets with `Authorization: Bearer` or
   `["bearer"]` without a token, or with an empty `?token=` or
   `?access_token=`: send nothing instead.
2. A client that sends a JWT in a form that is not read and was signed in by the
   cookie: `Authorization: Token <jwt>`, the subprotocols `["<jwt>"]` or
   `["auth", "<jwt>"]`, `?access_token=<jwt>`. Send the token in one of the forms
   above, or only the cookie.
3. A socket URL with a `token` parameter while the query channel is off, whatever
   its value: send the token as a subprotocol pair, and give a parameter of your
   own another name.

### Changed

- `channels.JWTAuthMiddleware` reads the JWT cookie only when the handshake
  offers no other credential. If it offers one and no token can be read from
  it, the handshake is refused with 4401 before accept. Offered means: an
  `Authorization` header with the `Bearer` scheme, or one that contains a JWT
  (`Token <jwt>`, a bare JWT); a subprotocol that is one of
  the schemes above, at any position, or starts with one followed by `.`, `:`,
  `=` or a space; a subprotocol that contains a JWT; a `token` query
  parameter; an `access_token` query parameter that is empty or contains a JWT.
  If another channel holds a readable token, that token is
  used, as before.
- Such a handshake that also names an account is refused with 4409, or 4400 for
  a malformed name, like any handshake without a verifiable credential.

Unchanged next to a cookie: any other subprotocol (`graphql-ws`), any other
`Authorization` header (`Basic`, `Digest`, `Negotiate`, an empty value), an
`access_token` query parameter with another value. The
origin check of the cookie (4403) and its renewal from the refresh cookie are
unchanged too.

## [0.109.4] - 2026-12-26

0.109.3 was tagged but not published; this release carries its content unchanged. Upgrade from 0.109.2 directly to 0.109.4.

### Upgrade

No migration, no new required setting. **With `STAPEL_JWT_COOKIE_CSRF` off (the
default) only points 1 and 4 concern you; every response stays the same.**

1. New check `stapel_core.jwt.W005` (Warning): this service accepts JWT cookies
   and `STAPEL_JWT_COOKIE_CSRF` is off. Set it to `True` after reading points 2
   and 3, or keep it off on purpose: add `"stapel_core.jwt.W005"` to
   `SILENCED_SYSTEM_CHECKS` with the reason in a comment next to it.
   `STAPEL_SECURITY_CHECK_WAIVERS` is for security-critical ids and does not
   silence this one. The check never stops a process, but
   `manage.py check --fail-level WARNING` fails on it, and after silencing it
   fails on `stapel_core.check_guard.W001`, which lists the silenced ids. To
   keep such a build green with the setting off, silence both:
   `SILENCED_SYSTEM_CHECKS = ["stapel_core.jwt.W005", "stapel_core.check_guard.W001"]`.
   The second entry also ends the listing of any other id you silence.
2. With the check on, a write that does not prove its origin is no longer
   signed in from the refresh cookie; it is handled as a request without that
   cookie. A view that requires a user and gets none answers 401 where its
   first authenticator is `JWTCookieAuthentication` and no access cookie is
   sent, and 403 where the first authenticator is `SessionAuthentication` or an
   access cookie is sent too. The write gets no renewed access cookie either. A
   write is any method but GET, HEAD, OPTIONS and TRACE; the proof is
   `X-Requested-With: XMLHttpRequest`, or an `Origin` (absent one, a `Referer`)
   of this host or of `CSRF_TRUSTED_ORIGINS`. Browsers send `Origin` by
   themselves. Test clients that write with cookies and no `Origin` (request
   contexts of browser automation tools) and server-side callers that forward a
   user's cookies must send one of the headers. Behind a proxy that terminates
   TLS, the host's own `https` origin counts only when Django knows that the
   request is https (`SECURE_PROXY_SSL_HEADER`) or the origin is in
   `CSRF_TRUSTED_ORIGINS`. A refresh token sent in the body is not affected.
   Core's own refresh and logout views (`JWTRefreshView`, `JWTLogoutView` and
   the admin logout built on it) follow the same rule when the refresh token
   comes from the cookie: a write without the proof gets 403, and no token is
   issued or revoked. The one exception is in point 3. As before, on a
   service with `JWT_REFRESH_ALLOWED` the middleware removes the JWT cookies of
   a request that carries a revoked token or a token of a deactivated account,
   also when one of these views answers it 403; it skips paths that contain
   `/logout/`.

   The existing rules for a request authenticated by the access cookie are
   unchanged in this release: on `/api/`, a request that carries an
   `Authorization` or `X-API-Key` header, or a valid Django CSRF token, is
   handled as before. They are revisited in 0.110.0. Core's own refresh, logout
   and admin logout views are the exception: there a write that sends the
   refresh cookie needs the proof whatever else it carries (an access cookie, an
   `X-API-Key` header, a Django CSRF token), except a valid bearer header of the
   user whom all JWT cookies of the request name, see point 3.
3. With the check on, a client that sends both a bearer header and a JWT access
   cookie is authenticated by the cookie, also when the two name different
   users; without `Origin`, `Referer` or `X-Requested-With` its writes get 403
   from every view whose first authenticator is `JWTCookieAuthentication`. This
   is unchanged. Send one of the headers, or no cookie. A bearer header alone,
   or a valid one next to only a refresh cookie, needs no proof. At core's own
   refresh, logout and admin logout views a write that sends the refresh cookie
   needs no proof when it carries a valid bearer header and every JWT cookie it
   sends holds a valid token of the user the bearer names: the refresh cookie,
   and the access cookie if there is one. When the bearer or one of these
   cookies is invalid, expired, revoked or of another user, the proof is needed.
   Django's own CSRF check is separate and unchanged; it applies to the admin
   logout, which is not under `/api/`.
4. An empty or whitespace-only environment variable named like a list, tuple,
   set or dict setting (`DATA_OWNERS=`) counts as unset. Before, it was
   `stapel_core.conf.E002` and reading the key raised `ImproperlyConfigured`. A
   non-empty one is refused as before, and a value in the settings module wins
   as before. This is the rule for container keys only; all other keys are read
   as before.

### Added

- `stapel_core.jwt.W005`, see Upgrade.
- `enforce_cookie_origin(request)` in `stapel_core.django.jwt.authentication`:
  the origin rule for every HTTP method, for an endpoint that changes state on
  `GET`. `cookie_origin_proof_ok(request)` is the predicate without the
  exception. `enforce_cookie_csrf(request)` still lets safe methods pass.
- `withhold_token_cookies(request)` in `stapel_core.django.jwt.utils`: the
  response carries no renewed access cookie. It is the public name of the
  request attribute `_jwt_skip_cookie_update`, which keeps working.

### Changed

- With `STAPEL_JWT_COOKIE_CSRF` on, `JWTAuthMiddleware` leaves the refresh cookie
  of a write that does not prove its origin unused: no sign-in from it, no
  access token minted, no renewed access cookie. Reads, and writes that prove
  their origin, are signed in and renewed as before.

### Fixed

- An empty environment variable no longer fails `manage.py check` for a
  container-shaped setting (`stapel_core.conf.E002`).
- A broker that stays unreachable is reported as one issue per topic; the time
  until the next connection attempt is no longer part of the reported message.

### Known limits

- The `GET` form of core's logout view and of the admin logout is unchanged in
  this release. `JWTRefreshView` still has no `GET` form.

## [0.109.3] - 2026-12-26

Tagged, not published — see 0.109.4.

## [0.109.2] - 2026-12-25

0.109.1 was tagged but never published; 0.109.2 is the same change.

### Upgrade

**Required check for a NATS host with a slow broker link: a publish now waits
3 s for the ack (was 5 s) and 3 s for a first connection (was 30 s), and a
broker whose acks always take longer than that delivers nothing until
`STAPEL_BUS_PUBLISH_TIMEOUT` is raised. `STAPEL_BUS_CONNECT_TIMEOUT=30`,
`STAPEL_BUS_PUBLISH_TIMEOUT=5` and `STAPEL_BUS_CONNECT_RETRY_SECONDS=0` restore
the previous waiting.** Environment variables or Django settings of the same
name. No migration, no new required setting.

1. Measure how long your JetStream takes to ack, and set the timeout above it
   before the upgrade. A publish that is cut off may have been stored all the
   same. Its row stays unsent and the relay sends the event again with the same
   `Nats-Msg-Id`; JetStream drops the copy within the duplicate window of the
   stream (2 minutes unless configured). An event whose ack is always late is
   sent again on every retry until its row is parked, so subscribers can
   receive it many times.
2. Restart `dispatch_outbox` with the new code. Old and new relays can run next
   to each other. Several relays on PostgreSQL can now swap neighbouring
   events, also of one key; one relay still sends its due rows oldest first, and
   no two relays send the same row at the same time.
3. New check `stapel_core.bus.W003` (Warning): one of the three settings is not
   a usable number of seconds. The default is used; nothing refuses to start.

### Added

- `STAPEL_BUS_CONNECT_TIMEOUT` (3), `STAPEL_BUS_PUBLISH_TIMEOUT` (3) and
  `STAPEL_BUS_CONNECT_RETRY_SECONDS` (5) for publishing over NATS. After a
  failed connect, publishes of that process fail at once with
  `BrokerUnavailable` (a `ConnectionError`) for the last of them; then one
  publish tries again while the others keep failing at once.
- `BusBackend.broker_unavailable(exc)`: whether a failed publish means that the
  broker cannot be reached. NATS, Redis Streams and Kafka answer it; the default
  of a custom backend is `False`.
- `BusBackend.confirm(event_id, report, timeout)`: wait for the outcome of one
  event. The default calls `flush()`; Kafka returns on the report of that event,
  whatever else is queued, and NATS at once, because its publish waited already.
- `BusBackend.unacknowledged(timeout)`: how many messages of this process are
  still without an ack. The relay asks it after a row whose subscribers ran in its
  own process. The default calls `flush()`; NATS answers 0 at once, and
  `RoutingBus` adds up its backends. `flush()` itself is unchanged.

### Changed

- A relay pass locks, publishes and marks each row in a transaction of its own.
  Before, one transaction held every row of the batch until the last was sent.
- After a failure that means the broker cannot be reached, the pass leaves the
  other rows of that broker untouched for the next pass. Rows that go to another
  broker of a `RoutingBus`, or to in-process subscribers, are still tried, at any
  `--batch`: the one or two rows that showed the broker to be unreachable do not
  count towards it. Nor does a row another relay holds; a pass looks at no more
  than five times `--batch` rows to find its own. A message the broker refuses
  fails alone, as before.
- The next pass begins with the row that failed: a row whose broker cannot be
  reached counts the attempt and stays due instead of backing off, so one relay
  sends the rows that waited through an outage in their order. Two events can
  still be overtaken: one that timed out while no other row of its broker was
  waiting backs off, and a later event can be sent first; and an event committed
  after the broker is back is sent right after its commit, before the relay has
  sent the waiting ones. Parking is unchanged. A refused message backs off as
  before.
- A timeout on a working NATS or Redis connection can be the broker's fault or
  the event's own. The pass then tries the next due row of the same broker: if
  that one is taken, the first backs off as before and the pass goes on; if it
  fails too, both stay due and the rest wait. During an outage this costs at most
  one more timeout per broker and pass. `BusBackend.certainly_unavailable(exc)`
  tells a backend's certain answers (no connection; Kafka asks the cluster).
- The relay waits for the confirmation of every row, not once per batch. NATS and
  Redis Streams acknowledge inside the publish and pay nothing for the
  confirmation; the transaction per row costs under about 0.5 ms a row (300 rows
  on NATS: 0.09 → 0.20 s). On Kafka
  one relay sends fewer rows per second, on a mock broker with a round trip of
  1 / 5 / 20 ms about 3300 / 3000 / 2100 before and 450 / 140 / 40 now, not
  counting the pause between passes (`--batch` 100, `--interval` 1 s).
- A row waits for, and is judged by, the backend that carries it, not the queues
  of the others. Before, one silent broker of a `RoutingBus` left the rows of all
  others unmarked, and they were sent again. A row whose subscribers run in the
  relay's process (in-process transport, `MemoryBus`) is judged as before: it is
  marked only when nothing at all is left queued on the bus, because they can
  publish there themselves, and otherwise they run again. Such rows cost a pass
  at most one full `STAPEL_BUS_FLUSH_TIMEOUT` together; after any wait of the
  pass has run out they do not wait, they only look whether the queues are empty.
- On Kafka, a row that is not confirmed in time shortens the wait of the later
  rows of the pass to a tenth, also after an in-process row has waited in vain.
  While the cluster does not answer at all, the relay asks it before it queues
  another copy of an event that is still queued; other messages are queued as
  before. A pass over a silent Kafka cluster costs one flush wait plus the 2 s
  question to the cluster.
- The hint of `stapel_outbox.W004` also names an unreachable broker.
- `failed` in the relay's output counts the rows that were tried, not those left
  for the next pass.

### Fixed

- A row whose transaction is lost (on PostgreSQL, a subscriber that leaves it
  aborted) counts the attempt and backs off, and no longer takes the marks of
  the other rows with it.
- An `on_commit` callback that raises, registered by a subscriber the relay
  called, is logged; the pass goes on with the next row. Before, it ended the
  relay command.
- An unfinished first connect to NATS closes its socket when it is given up.

### Known limits

- A process that had a connection and lost it waits the publish timeout on every
  publish until nats-py has reconnected; the retry window covers failed first
  connects only.
- Redis Streams and Kafka do not read the new settings. Kafka is bounded by
  `STAPEL_BUS_FLUSH_TIMEOUT`; for Redis put `socket_connect_timeout` and
  `socket_timeout` into the query of `STAPEL_REDIS_BUS_URL`.
- A best-effort publish inside a subscriber (`request_notification()` returns
  `False` when it fails) is not retried by the outbox. With the new NATS defaults
  a slow ack fails sooner; a host with a slow broker link raises the timeouts.
- NATS and Redis: two events next to each other that both keep timing out look
  like an outage and hold back the later events of that broker.
- While a broker is away, a backlog can hold rows that no pass has reached yet;
  after `OUTBOX_STALLED_MINUTES` they are reported by `stapel_outbox.W004` and
  `checks.outbox` although a relay runs.

## [0.109.0] - 2026-12-24

### Upgrade

**What becomes visible without any change on your side.** No new check at
Warning level comes from a decision you have not made; the Warnings report a
fault.

| Check | Level | Meaning |
|---|---|---|
| `stapel_outbox.E001` | Error | one of the new outbox settings cannot be read |
| `stapel_outbox.I001` | Info | no retention chosen, and the beat schedule has no `sweep_outbox` |
| `stapel_outbox.I002` | Info | no retention chosen, and delivered rows older than 16 days exist |
| `stapel_outbox.W003` | Warning | parked rows exist |
| `stapel_outbox.W004` | Warning | rows wait for delivery longer than 15 minutes: no relay runs |
| `stapel_outbox.I005` | Info | a prefix kept for ever matches no topic |
| `stapel_eventstore.I004` | Info | streams that `STAPEL_EVENTSTORE["RETENTION"]` does not name |
| `stapel_eventstore.I005` | Info | events past a retention you did configure: the sweep does not run |
| `stapel_core.bus.E002` | Error | `STAPEL_BUS_NEW_GROUP_START` is neither value |

`stapel_outbox.I001` and `I002`, and `stapel_eventstore.I004` and `I005`, become
Warnings in the next minor release. An explicit choice, a number or `None`,
silences the first three now and then; the last ends when the sweep runs.

New series: `stapel_dependency_up` and `stapel_dependency_probe_ok` with
`dependency="outbox"`, and `bus_dlq_total` with `reason="outbox"`. An existing
alert on these metrics can fire. `/api/health/` has `checks.outbox`: rows that
wait too long make the status `degraded`, still with HTTP 200.

1. **Upgrading deletes nothing. Scheduling the new `sweep_outbox --apply`
   does:** it deletes delivered outbox rows older than 14 days. See what it
   would delete first: `manage.py sweep_outbox` only counts, per topic, and
   exits with 3 when there is something to delete.
2. A host that replays events from the outbox sets
   `STAPEL_COMM["OUTBOX_RETENTION_DAYS"]` to `None`, or keeps single streams
   with `OUTBOX_RETENTION_STREAMS = {"audit.": None}`, before step 5. The count
   names prefixes that match no topic.
3. Run `migrate` before the new code starts: `stapel_outbox.0002` adds two
   nullable columns and makes `next_attempt_at` nullable. No table rewrite.
   Restart `dispatch_outbox` with the new code. A rollback of the code does not
   need the migration reversed; reversing it fails while parked rows exist, so
   redrive or discard them first.
4. Rows whose delivery keeps failing are no longer retried for ever: after 7
   days and 20 attempts they are parked. Rows that fail today get the full 7
   days from the first attempt after the upgrade. `manage.py redrive_outbox`
   lists parked rows and sends them again. `OUTBOX_PARK_AFTER_DAYS: None`
   keeps the old behaviour.
5. Schedule the purge: `**get_outbox_beat_schedule()` from
   `stapel_core.django.outbox.beat`, or `sweep_outbox --apply` from cron.
6. The event store's `I004` cannot see a retention that a module applies by its
   own setting; name such a stream in `RETENTION` with `None`.
7. A WebSocket client that is signed in and names another account, or a
   malformed one, receives close code 4409 or 4400 instead of a failed
   connection. Without a genuine token the handshake fails without a code, as
   before, and so do 4401 and 4403. Clients keep re-checking the account after
   any failed open without a code.
8. Creating a user no longer lifts a deactivation record of the same id. After
   re-creating a deactivated id, save the user active once more or call
   `lift_deactivation(uid)`; see Known limits.

### Added

- Outbox retention: `sweep_outbox [--apply] [--batch N]`,
  `OUTBOX_RETENTION_DAYS` (14), `OUTBOX_RETENTION_STREAMS` (topic prefix →
  days or `None`), a beat entry. The count exits with 3 when rows are past
  their retention, `--apply` with 1 when it left some.
- Parked outbox rows: `OUTBOX_PARK_AFTER_DAYS` (7), `OUTBOX_PARK_MIN_ATTEMPTS`
  (20), `redrive_outbox`, `parked_at` in the admin.
- Undelivered rows that no relay picks up are reported by
  `stapel_outbox.W004` and `checks.outbox` after `OUTBOX_STALLED_MINUTES` (15).
- `stapel_eventstore.I004` names event-store streams that are kept for ever
  because `RETENTION` does not mention them; `{"stream": None}` states that it
  is intended. `I005`: events past their limit exist, the sweep does not run.
  `get_eventstore_beat_schedule()`. The defaults are unchanged.
- `STAPEL_BUS_NEW_GROUP_START`: `earliest` (default, as before) or `latest`,
  where a consumer group that does not exist yet starts. The creation of a
  group is logged as a WARNING with its name, start and retained entries.

### Changed

- `last_error` of an outbox row holds the exception class and a short message
  in which values of the event are replaced, not the full exception text. The
  relay's log line for a failed row is reduced in the same way.
- An update of a NATS durable repeats the start position it was created with.

### Fixed

- WebSocket close codes 4409 and 4400 reach a client that presented a token
  this fleet signed, expired or not. Before, the server answered the handshake
  with HTTP 403 and the code was lost. Everybody else still gets the 403.
- `jwt/status/` reports a revoked token, and a token of a banned, deleted,
  deactivated or unknown account, or one that names no account, as not valid.
- Creating a user no longer touches the revocation store inside the sign-up
  transaction. An id that was deactivated and is created again stays refused
  until it is saved active once more or `lift_deactivation(uid)` is called.
  Deactivating still takes effect at once.

### Service names and consumer groups

Changing `SERVICE_NAME` replays the retained stream through every handler
unless `STAPEL_COMM["SERVICE"]` or `consume_actions --group` pins the old
group. `STAPEL_SERVICE_NAME` does not affect the bus identity. This is not new;
the log line and the setting are.

### Known limits

- Undelivered and parked rows are never deleted by the sweep, so their payload
  stays until they are delivered or discarded with `redrive_outbox --discard`.
- `last_error` can still hold data of the event, verbatim: strings under 3
  characters, numbers under 4 digits, map keys that look like identifiers,
  URL-encoded or otherwise reformatted values, a part of a value, the first line
  of a value with several lines. Values written by earlier versions stay until
  the row's next attempt. Tracebacks of handlers go to the log as before.
- The sweep and `redrive_outbox --discard` send no `post_delete` signals.
- A host that set `OUTBOX_RETENTION_DAYS` to a number and never schedules the
  sweep is told nothing in this release. A check comes in the next minor.
- A re-created id stays refused by other services in two cases: its user was
  deactivated and deleted, created again, and only the tombstone was lifted; or
  the rows were removed without signals (raw SQL, a truncated table) and the
  same id was created or loaded again. Ways out: save the user active, call
  `stapel_core.django.jwt.deactivation.lift_deactivation(uid)`, or wait until
  the record expires: `STAPEL_JWT_TOMBSTONE_TTL`, by default the longer of
  `JWT_REFRESH_TOKEN_LIFETIME` (7 days) and `SESSION_COOKIE_AGE` (14 days).
- The purge and the checks look at the default database, where the outbox lives.
- `sweep_eventstore` deletes in one statement and has no dry run. I004 and I005
  look at the default table and the first 50 streams.
- With `latest`, Kafka and Redis Streams can skip the first events of a topic
  (on Kafka also a partition) added to a running service, and a Kafka group
  whose offset has expired or is out of range jumps to the end. A renamed group
  cannot be detected before it starts; no broker keeps the previous name.
- On Kafka the "new group" line is not logged for topics without retained
  entries. It costs one request for the offsets and one per partition (up to
  20) inside the first rebalance callback, each limited to 5 s.
- The start position was exercised on Redis Streams through fakeredis, and on
  NATS and Kafka through the client's config types and fakes. It was not
  measured on a real Redis, NATS or Kafka.
- Close codes were measured with `websockets` against uvicorn, not in a
  browser. A peer that ignores the close holds its connection until the
  server's close timeout (uvicorn: 10 s). A browser that offers only
  `bearer.<token>` as subprotocol still sees a failed connection.
- Saving an existing user active still lifts the record inside the transaction.
- Purge, measured on PostgreSQL 16, one local machine, payloads of about 1 KB:
  300,000 rows in 1.8 s and 1,000,000 in 6.2 s, the
  longest DELETE 18 ms.

## [0.108.0] - 2026-12-24

Minor.

### Added

- **`X-Stapel-Expected-Account`: lets a client make a request conditional on
  the account it believes it is acting as.** The value is the `user_id` as the
  server gave it; comparison ignores case. A request that carries another
  account's credential, or no verifiable one, is refused with 409
  `error.409.account_mismatch` before any view code, permission or throttle
  runs, and no user copy is created or updated. Status and body are
  the same for every reason. A view runs only for a currently valid identity of
  the named account: when a verifiable token is that account's but is expired,
  revoked or refused, no view runs, one open to anonymous callers included, and
  the answer is that of a view that requires authentication (401
  `error.401.unauthorized`). An empty
  value, more than one, or one that is not an account id is 400
  `error.400.expected_account_invalid`. All methods, DRF and plain Django
  views. Without the header nothing changes. The check has no setting.
- WebSocket handshakes through `channels.JWTAuthMiddleware`: the same header,
  or the `expected_account` query parameter. Close code 4409 for 409, 4400 for
  400; a refused token of the named account stays 4401.
- `GET <prefix>api/version/` has a `capabilities` object;
  `capabilities.expected_account` is `true` when the service checks the header.

### Changed

- The shared settings define `CORS_ALLOW_HEADERS`: the django-cors-headers
  defaults plus the new header.

### Upgrade

- Nothing to do with the shared CORS settings and `JWTAuthMiddleware` in
  `MIDDLEWARE`. There is no migration.
- A project with its own `CORS_ALLOW_HEADERS`, or a proxy that answers
  preflight requests, adds `x-stapel-expected-account` to its list first.
  Otherwise browsers do not send cross-origin requests that carry the header.
- Earlier versions ignore the header.

### For client authors

- **When to send it:** on writes queued on behalf of an account, to a service
  that reports `capabilities.expected_account`. Not on sign-in, token refresh
  or "who am I" calls. The value is the `user_id` as the server gave it.
- **401** means what it always did: refresh the token and repeat the request
  with the same header. With the header it also comes from views open to
  anonymous callers.
- **409 `error.409.account_mismatch`:** ask who is signed in, without the
  header (refreshing the token if that call answers 401). Repeat the request
  only if it is the same account; otherwise drop the queued write or hand it to
  the person. A browser drops the access cookie when it expires: where the
  refresh cookie is not sent to the service either (`JWT_REFRESH_COOKIE_PATH`),
  the request carries no credential and gets 409, not 401.
- **400 `error.400.expected_account_invalid`:** a defect in the client; do not
  repeat.
- **WebSocket:** `?expected_account=<user_id>`. 4409 is handled as 409, 4400 as
  400, 4401 as before. The handshake is refused before it is accepted, so a
  browser may report a failed connection without the code.
- `GET <prefix>api/version/` answers 404 to everyone but staff where
  `STAPEL_VERSION_ENDPOINT["PUBLIC"]` is `False`; a client cannot see the
  capability there.

### Known limits

- Without `JWTAuthMiddleware` only views that authenticate with
  `JWTCookieAuthentication` check the header, and the capability is `false`.
- Not checked: requests answered by an earlier middleware; the 401 for a token
  that is not valid is made after every middleware's request step, so a later
  middleware that answers by itself (a site-wide cache) comes first, though no
  view runs; the user that a view
  or a host's own authenticator decides by itself (signed links, webhooks);
  sockets not behind `channels.JWTAuthMiddleware`, and an open socket after its
  handshake. On paths the JWT middleware skips (`/login/`, `/docs/` and the
  like) a plain Django view reads the session user, while a token, if present,
  is what is compared.
- The 401 for a token of the named account that is not currently valid is made
  by the check, not by the view: it has no `Allow` header and uses the standard
  renderer, not the view's own.
- For requests that carry a delegated token the check covers views that
  authenticate through `JWTCookieAuthentication`. What a view does before that
  authentication (in its own `dispatch`, in an `initial` that does not call the
  base one, in a decorator) runs without a user for a valid delegated token of
  the named account.
- A request whose only credential is a Django session of the named account gets
  409, not 401, when that account is banned or deactivated. No view runs.
- A service that exchanges the refresh cookie in passing answers the first
  request to a `JWTCookieAuthentication` view with 401 and the new access
  cookie, as without the header; the repeated request is served. Other views
  are served at once.
- An expired token of the named account beside a Django session of another one
  is 409, also for a view that would not read the session.
- The header and its two answers are not in the OpenAPI schema.

## [0.107.6] - 2026-12-24

### Changed

Documentation only: no code, test, setting or migration changes. The upgrade
notes of 0.107.4 and 0.107.5 are corrected in place, and MODULE.md states the
upgrade order.

### Upgrade

**Upgrade order.** The issuer and the services with copies work together in
either order (measured with 0.105.3 and 0.107.5 in all four pairings); each
protection starts when the services it needs run 0.107.5 or later. Prefer the
services with copies first, or one deploy. Ending the sessions of a closed
account needs only the service with the copy. Keeping a lowered privilege
lowered needs both sides; until then an earlier token is believed as before.
Start repairing guest flags (steps 2–4 of 0.107.5) only when the issuer and all
services with copies run 0.107.5 or later.

**Services that keep copies and use stapel-auth:** on stapel-core 0.107.5 or
later they need stapel-auth 0.57.3 or later. Earlier stapel-auth releases do not
say that an account event is an event, so it is applied there under the token
rule: it cannot turn a registered copy back into a guest, and where
`STAPEL_JWT_TOKEN_MAY_RAISE_PRIVILEGES` is `False` it cannot raise privileges.

### Coming from before 0.107.0

Before the first service:

1. Run the key check from 0.107.1 in every service. With `DEBUG` off and
   outside the prototype stage of `STAPEL_POSTURE`, the app refuses to start on
   an empty `SECRET_KEY` or a placeholder shipped by stapel-core or
   stapel-tools, also in image-build commands. The shipped `change_me_…` and
   `django-insecure-` JWT key values start, but tokens fail.
2. Correct non-boolean values in boolean settings. `stapel_core.conf.E005`
   (`E004` for a value from the environment) blocks `check` and `migrate`, and
   the web worker where the boot gate is in `MIDDLEWARE`.
3. Make sure all services share one reachable revocation store that survives a
   restart: a store that loses recent writes on a crash loses recent
   revocations. With the store unreachable, session-only requests are refused
   too, unless `STAPEL_BLACKLIST_FAIL_OPEN = True`.
4. If a secrets provider is selected (`STAPEL_SECRETS_PROVIDER` or
   `STAPEL_SECRETS["PROVIDER"]`), it must hold the same `SECRET_KEY` and
   `JWT_SECRET_KEY` values that are in use now. Otherwise deploy all services
   together and expect users to sign in again; other data signed with the old
   keys stops validating too (0.107.1, "Upgrade").
5. Where the event store is installed, run `manage.py migrate
   stapel_eventstore` (one migration, `0002_eventidclaim`, a new empty table;
   "there is no migration" in 0.107.5 is about that release alone) and schedule
   `manage.py sweep_eventstore`.

Behaviour that changes without a setting: services with copies end the sessions
of closed accounts (after reactivation the person signs in again); `"false"` in
a boolean setting means `False`; `next` redirects stay on the same site unless
the host is listed in `STAPEL_SITES` or `success_url_allowed_hosts`; deletion,
deactivation and privilege records last 14 days by default.

This list does not replace the upgrade notes of the releases in between. A host
without the core app in `INSTALLED_APPS` should read 0.107.2 before upgrading.

### Not covered

Not measured: a Django admin session on a service after a privilege is lowered;
closing open websockets when an account is deactivated.

## [0.107.5] - 2026-12-24

### Upgrade

- **`is_anonymous` and `auth_type` are no longer overwritten by every token.**
  Where `JWT_CREATE_USERS_FROM_TOKEN` is not `True` (the issuer, a monolith),
  a token does not write them at all. In a service that holds copies, a token
  can record that a guest has signed up, and cannot make a guest of a
  registered account.
- **An event handler that applies `user.created` / `user.updated` through
  `get_or_create_user_from_jwt()` should pass `source="event"`.** Without it
  the token rule applies: the event still records a sign-up and still settles
  a copy whose status is not known, but cannot turn a registered copy back
  into a guest. stapel-auth passes it from 0.57.3; services with copies that
  use stapel-auth need 0.57.3 or later (corrected in 0.107.6). An older core
  does not accept the argument, so a release that passes it needs this one as
  its minimum.
- **A copy created without a guest flag now has an empty `auth_type`**, not
  `"email"`, until the first token or event that states it. Code that reads
  `auth_type` in a service with copies has to accept the empty value; the admin
  form asks for one when such a copy is saved by hand. There is no migration.
- The default username of a copy whose event has none is `user_` and 16 hex
  digits of its id, instead of 12. Existing names do not change.
- **A token issued before the issuer lowered `is_staff`, `is_superuser` or
  `staff_roles` no longer restores them** in a service that holds copies. It
  needs this release at the issuer and in that service, and the revocation
  store they already share. The issuer records it on `save()` of the user;
  at the issuer, stapel-auth 0.57.2 works unchanged for that (corrected in
  0.107.6). After a queryset `update()` call
  `stapel_core.django.jwt.privileges.publish_privileges(uid)`.
- **Cost of that.** In a request: one more cache read, only for a token that
  asserts a privilege. At the issuer: one query and one cache write after each
  `save()` of an existing user that names no `update_fields` or names a
  privilege; a privilege computed by a property adds whatever its getter costs.
- **Deletion, deactivation and privilege records are kept longer by default**:
  the longer of `JWT_REFRESH_TOKEN_LIFETIME` and `SESSION_COOKIE_AGE` of the
  service that writes them, so 14 days instead of 7 with the defaults. An
  explicit `STAPEL_JWT_TOMBSTONE_TTL` is used as before, and
  `stapel_core.revocation.W005` warns when it is shorter than
  `SESSION_COOKIE_AGE`. A consumer with longer sessions than the issuer still
  needs the explicit setting at the issuer.
- **`serialize_user_to_jwt_data()` and `load_user_by_uid()` omit `is_anonymous`
  and `auth_type` for a copy whose status is not known.** Code that reads
  these keys from the result must use `.get()`.
- **Cost of the rest.** No additional query. A request whose token disagrees with a
  registered row no longer writes: 1 query instead of 4. A copy created
  without the flag is written once when the flag first arrives.

### Added

- `stapel_core.django.users.guest_status(user)`: `True` for a guest, `False`
  for a registered account, `None` when this service has not been told. It
  reads the instance only.
- `get_or_create_user_from_jwt(..., source="token" | "event")`.
- `STAPEL_JWT_TOKEN_MAY_RAISE_PRIVILEGES` (default `True`). `False`: only
  events raise privileges on a copy. Turn it on only where the event handler
  passes `source="event"`; stapel-auth 0.57.2 does not, and its promotions
  would be ignored (0.57.3 does; corrected in 0.107.6). With `False`, a copy
  lowered by an older token, or by one
  failed read of the privileges record, is not raised by a newer token: it
  stays lowered until the next event for the account. The setting suits only
  a deployment where account events reach the service reliably.

### Fixed

- A token issued before a guest signed up no longer returns the account to
  guest status, at the issuer or in a copy, and no `user.updated` follows from
  such a request.
- Privileges removed at the issuer stay removed in the other services: an
  access token issued earlier no longer writes them back, and the request that
  carries it does not have them.
- A copy created from an event without the guest flag is no longer recorded as
  a registered account on that ground. `is_anonymous: null` counts as absent,
  and `auth_type: "anonymous"` without the flag creates a guest.

### What a host has to do

In this order:

1. Upgrade stapel-core at the issuer and in the services that hold copies.
   Either order works; prefer the services with copies first, or one deploy
   (corrected in 0.107.6, see "Upgrade order" under 0.107.6). Where code changes
   privileges with a queryset `update()`, add `publish_privileges()`. Start
   steps 2–4 only when the issuer and all services with copies run this release
   or later: until the issuer does, a repaired row can be changed back by a
   token issued before the sign-up. Services with copies that use stapel-auth
   need stapel-auth 0.57.3 or later.
2. At the issuer, count the accounts that are marked as guests and have
   evidence of a sign-up:

   ```python
   from django.db.models import Q

   User.objects.filter(is_active=True, is_anonymous=True).filter(
       Q(is_email_verified=True) | Q(is_phone_verified=True)
       | Q(oauth_id__gt="") | Q(password__regex=r"^[^!]")
   ).count()
   ```

   Look at a sample before changing anything: an address or a number that is
   present but not verified is not evidence.
3. Repair each of them with `save()`, not `update()`: set
   `is_anonymous = False` and the `auth_type` that matches the evidence.
   `save()` publishes `user.updated`, and that corrects the copies.
4. Then announce the accounts whose copies may differ for another reason: run
   `manage.py emit_user_projection` at the issuer, or call
   `stapel_auth.user_projection.replay(queryset)` for some of them. A `save()`
   that changes nothing publishes no event. A copy whose status is unknown takes
   the answer in either direction. A copy that wrongly reads "registered" and
   is not recognised as unknown becomes a guest only through a handler that
   passes `source="event"`, so do this step after the stapel-auth release that
   does (0.57.3; corrected in 0.107.6).
5. In every limit on money, quota or access, replace the test of
   `user.is_anonymous` with `guest_status(user) is not False`, background jobs
   and event handlers included.
6. In every handler that calls `ensure_shadow_user()`, pass the event's payload
   with `is_anonymous` in it. If the event does not carry the flag, add it at
   the publisher.

## [0.107.4] — 2026-12-23

### Upgrade

- **While the revocation store is unreachable, requests that carry only a
  Django session are refused**, at the issuer and in a monolith too, the Django
  admin included. Before, only requests with a token were. The sessions
  survive the outage. `STAPEL_BLACKLIST_FAIL_OPEN = True` admits both, as for
  every read of that store.
- **With stapel-auth older than 0.57.2**, a `user.updated` event for an
  inactive account always goes to retry and then to the dead-letter queue
  (before: only while the deactivation record was readable), and the copy keeps
  its old status. Upgrade stapel-auth to 0.57.2.
- **After a reactivation the user needs a new token.** One minted while the
  account was inactive stays refused, at the issuer too. The service that
  manages the JWT cookies (`JWT_REFRESH_ALLOWED`) clears both of them when it
  refuses the access cookie, so a browser that holds such a token has to sign
  in again.
- **Cost.** No additional database query for an active user. In a consumer a
  request with a token makes up to five more cache reads (measured: 6 to 10
  with the middleware alone, 12 to 17 with the middleware and DRF cookie
  authentication), a request with only a Django session up to three (0 to 3).
  At the issuer: up to three more with a token (4 to 6, 8 to 11), one with only
  a session.
- **How long the records are kept.** Deactivation and deletion records live for
  `STAPEL_JWT_TOMBSTONE_TTL`, by default the refresh token lifetime (7 days);
  Django's `SESSION_COOKIE_AGE` is 14 days by default. Set
  `STAPEL_JWT_TOMBSTONE_TTL` at the issuer to no less than the longest
  `SESSION_COOKIE_AGE` of the consumers. A ban record has its own lifetime, the
  `ttl` argument of `blacklist_user()` (2 hours by default), which
  `STAPEL_JWT_TOMBSTONE_TTL` does not extend.
- A consumer now refuses a token that says the account is inactive, whatever
  the cache holds, and a session in a consumer ends with the account. The
  issuer and the consumers can be upgraded in either order; prefer the
  consumers first, or one deploy (corrected in 0.107.6).
- `get_or_create_user_from_jwt()` returns `None` for claims with
  `is_active: false`; code that calls it with something other than a token has
  to handle that.

### Fixed

- A settings module that fails to import is reported with its own error
  whichever system check runs first, when that module is the first to import
  `stapel_core.django`. `makemigrations` could print "Models aren't loaded yet."
  instead. `manage.py shell` now stops with that
  error too, instead of opening without settings.
- `rekey_shadow_user` does not give the surviving account the username of an
  erased row.

### What a host has to do

- Keep deactivation and deletion records at least as long as any session or
  token of the account can live (`STAPEL_JWT_TOMBSTONE_TTL`), in a store that
  all services share and that is not flushed.
- Install `JWTAuthMiddleware` in every service that accepts Django sessions.
  Code that resolves a user in another way asks
  `stapel_core.django.jwt.guard.account_refusal(claims=..., user=...)` itself.
  `jwt_provider.validate_token()` verifies a token; it does not judge the
  account.
- Close open websockets of an account when you deactivate it.

### Account state in consumer services

- A token that states the account is inactive (`is_active` present and not
  true) is refused before a user row is read, created or updated: HTTP
  authentication, the JWT middleware, `JWTAuthBackend`, the websocket handshake
  and refresh. The answer no longer depends on the cache. A token without the
  claim is judged as before.
- A local user row that is inactive or was erased is not updated from a token.
  An erased row is one with the username an erasure writes, `deleted-` and 32
  hex digits; the e-mail decides only for a row without a username, or on a user
  model whose `username` returns the e-mail. For such a model a copy with an
  `@deleted.invalid` address is refused.
- The Django session of a consumer ends with the account. On every request that
  reads its user the session is checked against the same rules as a token; a
  banned, deleted, deactivated or inactive user is signed out and the session is
  flushed, with or without a token in the request. At the issuer only a ban does
  this; the row there stays with the session's own backend. An unreachable revocation
  store refuses the request and keeps the session.
- `load_user_by_uid()` and `jwt_provider.refresh_access_token()` apply the same
  rules, so a consumer with `JWT_REFRESH_ALLOWED` refuses a deactivated account.
- New module `stapel_core.django.jwt.guard`: `account_refusal()` is the one
  place these rules live.

## [0.107.3] — 2026-12-23

### Fixed

- Redirect targets are validated as same-site paths. `JWTCookieLoginView`, both
  for a user who is already signed in and after the form, and
  `setup_centralized_admin_login()` follow `next` only to a page of this
  deployment. Any other value leads to the default page of the view.

### Added

- `stapel_core.django.redirects`: `safe_redirect_path()` and
  `is_safe_redirect_target()`, the shared validator for a destination that comes
  from the request. The rules are in MODULE.md, "Redirect targets".

### Upgrade

- A host that deliberately redirected to another host after login must list that
  host: in `STAPEL_SITES` if this deployment serves it (`https` only), otherwise
  in `success_url_allowed_hosts` of its `JWTCookieLoginView` subclass. Until
  then the user lands on the default page. `setup_centralized_admin_login()`
  reads `STAPEL_SITES` only.
- `next` has to start with `/` or be a full URL. A URL name or a relative name
  in `next` leads to the default page.
- A `next` longer than 2048 characters, or whose path is percent-encoded twice,
  is not UTF-8, or holds a backslash, a control character or a dot segment,
  leads to the default page.

## [0.107.2] — 2026-12-23

### Upgrade

- **Access, on a host without the core app in `INSTALLED_APPS`.** The
  `REST_FRAMEWORK` and `SPECTACULAR_SETTINGS` such a host declares or takes
  from `stapel_core.django.settings` now take effect. Before, the defaults of
  Django REST Framework and drf-spectacular applied, so requests that passed
  can now be refused: an anonymous GET on an `APIView` without its own
  permissions goes from 200 to 401, and the schema view from `AllowAny` to the
  declared permission. Check both settings before upgrading. With the core app
  installed the declared values were already in force.
- **Gates.** `manage.py check`, `makemigrations --check` and `test` now fail
  when the settings module fails to import, and print its error. Where they
  were green with no installed apps, they turn red. If something in the module
  used `django.conf.settings` first, the error arrives as
  `stapel_core.settings.E002`.
- **New warning.** `stapel_core.settings.W001` appears when the settings module
  uses core's settings helpers and the core app is not installed. Add
  `stapel_core.django.apps.CommonDjangoConfig` to `INSTALLED_APPS`. It becomes
  an Error in the next minor release. A gate run as
  `check --fail-level WARNING` exits 1 on `stapel_core.settings.W001`, as for
  any warning.
  `EarlySettingsReadWarning` can also appear for a settings package whose
  `__init__.py` imports a layer that has a Django setting above its star-import
  of core's settings: leave that `__init__.py` empty.
- **Submodules.** `import stapel_core.django` no longer loads its submodules.
  Code that then used one as an attribute (`stapel_core.django.jwt.utils`) has
  to import the submodule it uses. Every exported name keeps its import path.

### Fixed

- Settings are no longer built during the import of the settings module; a
  failing settings module now fails `manage.py check`. `stapel_core.django` and
  `stapel_core.django.openapi` load their exported names on first use, so
  importing them, `stapel_core.django.settings` or
  `stapel_core.django.openapi.swagger` in a settings module no longer imports
  Django REST Framework.

### Added

- `stapel_core.settings.W001` (Warning): the settings module uses core's
  settings helpers and the core app is not in `INSTALLED_APPS`.
- `stapel_core.settings.E002` (Error): the settings module failed to import
  after something in it had used `django.conf.settings` (a direct import of
  Django REST Framework, for example), so Django runs on its defaults. The
  finding carries the original error.

## [0.107.1] — 2026-12-23

### This patch can stop a start, or requests that carry a token

**The start is refused** when

- `SECRET_KEY` is empty or one of the values stapel-core or stapel-tools ships,
  outside `DEBUG` and the prototype stage of `STAPEL_POSTURE`. The only way
  past it is a key of your own;
- a library setting read while the settings were loading differs from its final
  value. `STAPEL_CORE = {"EARLY_SETTINGS_READ": "warn"}` logs it and starts;
- `django.conf.settings` lacks names its settings module defines (Upgrade,
  item 2). The same `"warn"` logs it and starts;
- a selected secrets provider lacks a signing key (Upgrade, item 1).

**The service starts, but issuing or verifying a token fails** when `DEBUG` is
off and the key that signs HS256 JWTs is empty, starts with `django-insecure-`
(both as before), or is `change_me_to_a_long_random_string` or
`change_me_to_another_long_random_string` (new). The only way past it is a
`JWT_SECRET_KEY` of your own.

**Not stopped, only logged:** this release warns about, but does not stop, a
deployment that signs tokens with the public value generated projects ship for
their tests, `<project>-test-only-not-a-deployment-secret-0123456789`; anyone
can forge its tokens. A later release refuses this key. Set `JWT_SECRET_KEY` to
a value of its own. In test settings, replace the default for it with
`os.environ.setdefault("JWT_SECRET_KEY", os.urandom(48).hex())`. The line must
stand before the base settings are imported, which read the variable at import;
after it, it does nothing. Use it in test settings only: elsewhere each process
of a service (web, worker, consumer) would get a different key.

**Check the keys before upgrading**, on the release you run now: save this as
`check.py` and run `python manage.py shell < check.py` in a fresh process of
each service, with its production environment. It prints no key. With `DEBUG`
off, `True` in the first line stops the start (unless the prototype stage is
declared), `True` in the second stops tokens, and `True` in the third is only
logged. The check reads the keys in force before the upgrade: a service with a
secrets provider selected may get other keys after it (Upgrade, item 1).

```python
import re
from django.conf import settings as s
from django.core.exceptions import ImproperlyConfigured
P = [
    "django-insecure-auth-service-change-this-in-production",
    "django-insecure-change-this-in-production",
    "django-insecure-.+-change-this",
    "django-insecure-.+-dev-only",
    "django-insecure-dev-.+-committed-local-only-never-deploy",
    "django-insecure-dev-.+-jwt-committed-local-only",
    "django-insecure-boot-smoke-only",
    "django-insecure-codegen-only",
    ".+-test-only-not-a-deployment-secret-0123456789",
    "change_me_to_a_long_random_string",
    "change_me_to_another_long_random_string",
    "",
]
def key(name):
    try:
        return str(getattr(s, name) or "").strip()
    except ImproperlyConfigured:
        return ""
def shipped(value):
    return any(re.fullmatch(p, value) for p in P)
hs256 = getattr(s, "JWT_ALGORITHM", "HS256") != "RS256"
jwt = key("JWT_SECRET_KEY" if hasattr(s, "JWT_SECRET_KEY") else "SECRET_KEY")
insecure = jwt.startswith("django-insecure-")
test = not insecure and bool(
    re.fullmatch(".+-test-only-not-a-deployment-secret-0123456789", jwt))
print("SECRET_KEY empty or shipped:", shipped(key("SECRET_KEY")))
print("JWT key stops tokens:", hs256 and (insecure or shipped(jwt)) and not test)
print("JWT key is the public test value, only logged:", hs256 and test)
print("DEBUG:", bool(s.DEBUG))
```

### Upgrade

1. **Plan a key rotation if you select a secrets provider.** A deployment that
   sets `STAPEL_SECRETS_PROVIDER`, or sets `STAPEL_SECRETS["PROVIDER"]` above
   the star-import of the core settings, takes `SECRET_KEY` and
   `JWT_SECRET_KEY`, plus every secret its own settings modules read with
   `get_secret` or `get_config`, from that provider after the upgrade. This is
   intended. If the values differ from the ones in use, sessions, signed links
   and cookies, password-reset tokens, JWTs signed with the shared key and
   everything else signed with the old key stop validating.
   **The provider must hold both keys**, `JWT_SECRET_KEY` only when the final
   `JWT_ALGORITHM` is not `RS256`: a missing one stops the start with `SecretUnavailable`,
   naming the key. No default and no environment value stands in for it.
   A `STAPEL_SECRETS` dict below the star-import does not affect these two keys;
   it applies to secrets read after it, at runtime included. The environment
   variable applies at runtime too, unless the dict sets `PROVIDER`.
2. **Startup is refused when a settings-time read was not final.** This affects
   web, `manage.py`, celery worker and beat, and the outbox and consumer
   commands, if the settings modules call a library helper that reads a key
   whose final value differs from the one read: the key is set below the call,
   or a later settings layer changes it. Pass the value explicitly, or call the
   helper at the end of the module `DJANGO_SETTINGS_MODULE` names. It is also
   refused when `django.conf.settings` ended up without names the settings
   module defines, because the module was imported directly (import
   `django.conf.settings` instead) or the names were assigned on it after Django
   had loaded it (assign them in the module).
   `STAPEL_CORE = {"EARLY_SETTINGS_READ": "warn"}` logs both and starts. Keys
   the project does not set are not affected, and a dict or list edited in place
   after the read is only logged. A value written differently in a later layer
   counts as different: a tuple for a list, a `Path` for a string, `"5"` for
   `5`, a class for its import string, a lambda defined again.
3. **Startup is refused on an empty or shipped `SECRET_KEY`.** Outside `DEBUG`
   and the prototype stage of `STAPEL_POSTURE`, `SECRET_KEY` must be set and
   must not be a value stapel-core or stapel-tools ships. Set a randomly
   generated key; there is no other switch. The refusal includes `manage.py`
   commands run while building an image; a build step that only needs settings
   to load can pass a throwaway random `SECRET_KEY`.
   Logged and not refused:
   - the key that signs HS256 JWTs (`JWT_SECRET_KEY`, else `SECRET_KEY`) is a
     shipped value. From this release the JWT configuration refuses the two
     `change_me_…` values on first use, as it already did the
     `django-insecure-` ones: the service starts, and issuing or verifying a
     token fails until `JWT_SECRET_KEY` is set to a value of its own. This
     includes the prototype stage with `DEBUG` off, where the log line is not
     written. The start will be refused in a later release. The public value
     generated projects ship for their tests still signs tokens and is logged
     whenever `DEBUG` is off, in the prototype stage too; the replacement for
     test settings, and only for them, goes before the import of the base
     settings (see above). If a settings
     module assigns `SECRET_KEY` below the star-import of the core settings,
     assign `JWT_SECRET_KEY` as well, or set both in the environment or the
     provider: the core settings derive the second from the first when they are
     imported;
   - JWTs are signed with `SECRET_KEY` itself;
   - `SECRET_KEY` starts with `django-insecure-` or is shorter than 50
     characters;
   - `SECRET_KEY_FALLBACKS` has an empty or shipped entry.

### Known limits

- A settings package whose `__init__.py` imports `base`, with the settings
  module a separate file in it, is warned about when a library setting is read
  meanwhile, and not refused. When `base` star-imports the core settings there
  is no warning either. Leave that `__init__.py` empty.
- A settings layer in another top-level package than the settings module is not
  read early: a key it sets reads as the environment value or the default until
  the settings are final.
- The star-import of the core settings imports Django REST framework, which
  reads `django.conf.settings` while they load; code that reads
  `django.conf.settings` directly in a settings module sees only the names
  defined so far.
- Settings computed by properties of a class (django-configurations) are not
  seen by an early read.
- `get_config` and `resolve_settings_value` called while the settings load
  answer from the settings layers executing, but are not recorded, so a later
  change is not reported.

### Added

- `stapel_core.django.prodguard.verify_signing_keys`, run at startup, and
  `SHIPPED_SECRET_KEYS`, the list it refuses.
- `stapel_core.secrets.get_signing_secret(name, development_default)`: the
  default stands in only for the environment provider.

### Fixed

- **A library setting read while the host settings were loading no longer
  sticks.** A helper called from a settings module (a beat-schedule factory,
  say) read `AppSettings` while Django could only see the settings module as
  far as it had executed. In a layered layout (`stand.py` importing `base.py`)
  that module is still empty, so the read got the library default even when
  `base.py` had set the key above the call, and the default was cached for the
  life of the process. Such a read is now answered from the settings layers
  being executed and is never cached. It also no longer makes Django build
  `django.conf.settings` from a half-executed module.
- **Early reads are reported and checked.** `EarlySettingsReadWarning` names
  every call site that reads library settings this early. At startup each read
  is compared with the final value; a difference raises `ImproperlyConfigured`,
  naming the namespace, the key and the call, never the values.
- The secrets provider selectors (`STAPEL_SECRETS_PROVIDER`,
  `STAPEL_SECRETS["PROVIDER"]`) were not honoured in projects that star-import
  the core settings; they are now.
- The JWT configuration refuses the `change_me_…` keys shipped by stapel-tools,
  not only the `django-insecure-` ones, and a blank key like an empty one.
  `DEBUG` is exempt, as before.

## [0.107.0] — 2026-12-17

minor (0.107.0): additive — a new table (`stapel_eventstore.0002_eventidclaim`),
new facade functions, one new setting.

### Added

- **Write-time de-duplication in the event store.**
  `eventstore.append_unique(events, keys)` stores an event whose
  `(stream, source, event_id)` is already stored at most once and reports
  which batch indices were duplicates (`UniqueAppend.stored` /
  `.duplicates`); `claim_event_ids(stream, source, ids)` is the primitive
  and `prune_claims()` the retention. The keys live in a new unpartitioned
  table `EventIdClaim` (unique `(stream, source, event_id)`, index on
  `claimed_at`): a unique key on the `ts`-partitioned event table would
  have to include `ts`, which a re-send does not keep. One `INSERT … ON
  CONFLICT DO NOTHING RETURNING` per batch on PostgreSQL and SQLite; the
  claim and the write of the new events share one transaction (a crash in
  between leaves neither, so the re-send is stored). Keyless events take
  the buffered path unchanged.
- `STAPEL_EVENTSTORE["CLAIM_RETENTION_DAYS"]` (default 7):
  `sweep_eventstore` now also prunes claims older than that.
- `eventstore.claims_supported()` and three checks:
  `stapel_eventstore.W001` (the claim table's database cannot run claims:
  not PostgreSQL, or SQLite < 3.35), `W002` (`EventIdClaim` and
  `EventRecord` routed to different databases: claim and row no longer
  commit together), `W003` (claims older than twice the retention exist:
  nothing runs `sweep_eventstore`).
- Isolation: claims assume READ COMMITTED. Under REPEATABLE READ /
  SERIALIZABLE `append_unique` retries a serialization failure once when it
  owns the transaction; inside a caller's transaction the failure
  propagates.

### Fixed

- **Cursor paging no longer re-reads earlier pages on PostgreSQL.**
  `PostgresEventStore.query(after=…)` expressed the keyset condition only as
  `ts > c.ts OR (ts = c.ts AND id > c.id)`, which PostgreSQL applies as a
  filter over the `(stream, ts, id)` index scan, so page k re-read pages
  1..k-1. The query now also carries the plain bound `ts >= c.ts`
  (`ts <= c.ts` reversed), which becomes the index condition. Same rows,
  same order; walking 1 000 000 rows in pages of 1000 went from 31 s to
  4.3 s (PostgreSQL 16, local).

### Migration

- `0002_eventidclaim` creates an empty table and touches nothing else; no
  backfill — duplicates stored before it stay until retention removes them.
- Schedule `manage.py sweep_eventstore` (daily is enough) if it is not
  already: it now prunes the claim table, which otherwise grows without
  bound (`stapel_eventstore.W003`).

### Upgrade

1. Run `manage.py migrate stapel_eventstore` (applies `0002_eventidclaim`)
   before deploying any code that claims ids (`append_unique`,
   `claim_event_ids`, or a library that calls them): without the table
   every claim fails.
2. Schedule `manage.py sweep_eventstore`. `stapel_eventstore.W003` warns
   when claims older than twice `CLAIM_RETENTION_DAYS` exist, i.e. nothing
   is pruning them.
3. Claims need PostgreSQL, or SQLite ≥ 3.35, at READ COMMITTED
   (`stapel_eventstore.W001` otherwise). Under REPEATABLE READ or
   SERIALIZABLE only a transaction `append_unique` opened itself is retried
   once on a serialization failure; inside a caller's transaction the error
   reaches the caller.
4. The claim and the stored events commit in one transaction only while
   `EventIdClaim` and `EventRecord` route to the same database
   (`stapel_eventstore.W002` warns when a router splits them).

## [0.106.0] - 2026-12-17

minor (0.106.0): bool settings read strictly from every source; new blocking
checks `stapel_core.conf.E005` and `stapel_core.surface.E002`.

### Security

- **A bool setting written as a string reads as a bool.** `AppSettings`
  parsed a bool-declared key from the environment but handed a value from
  the `STAPEL_<MOD>` dict or a flat Django setting back as is, so a host
  forwarding an env var there (`"USE_MOCK_SMS_OTP": os.environ.get(...)`)
  passed `"false"`, truthy for every `bool(getattr(conf, KEY))` /
  `if conf.KEY:` reader. The rule now, for a key whose declared default is
  a bool:

  | Source | `True`/`False` | `0`/`1` | true/false words¹ | `None` | blank / whitespace | anything else |
  |---|---|---|---|---|---|---|
  | dict / flat setting | as is | bool | bool | `False` | `False` | declared default² + **E005** + one `logger.error` |
  | environment | — | bool | bool | — | unset → declared default | declared default² + **E004** + one `logger.error` |

  ¹ `1/true/yes/on`, `0/false/no/off`, case- and space-insensitive
  (`stapel_core.conf.strict_bool`). ² `False` instead for a surface axis
  (below). `None` and blank in the settings module read `False` exactly as
  `bool()` did in 0.105.x; only the environment treats blank as unset.
  `AppSettings.bool_rejected(key)` reports the rejection recorded when the
  value was read (cleared with the cache by `reload()`). E005 shows the
  value's type, and the value only when it is a number or a short word.
  `AppSettings(literal_bools=(...))` marks a trust hatch that opens only on
  a real `True` (any word is rejected); `STAPEL_DELEGATION["ACCEPT"]`
  declares it, so its rule is unchanged.
- **Surface axes fail closed, for every reader.** `flags_on` read flags
  with `bool(...)`; it now uses `axis_on(settings, flag)` / `axis_value`.
  A value that is no boolean answer reads as **off**. `gated_urls` declares
  every flag it registers `fail_closed` on the `AppSettings`
  (`mark_fail_closed`), so a plain `settings.FLAG` read in a view agrees
  with the URLconf; a package may also declare `fail_closed=(...)` itself
  for reads before its URLconf is imported. A non-`AppSettings` object or a
  key without a bool default is reported by **`stapel_core.surface.E002`**
  (type only, never the value). `gated_urls(enabled=...)` accepts only
  `True`, `False` or `None` (`TypeError` otherwise).

### Fixed

- `AppSettings` built before Django was importable (a conf module loaded as
  a pytest plugin, before the test settings) never connected
  `setting_changed` and kept serving its first values; it now retries at the
  next read. With stapel-auth installed beside core, `tests/test_presets.py`
  was order-dependent because of it.
- `stapel_core.django.presets`: the posture check reads a bool posture key
  from the raw dict by the same rule as `AppSettings` (and treats a rejected
  value as written drift), so its finding no longer depends on whether the
  owning library is installed in the process.

**Upgrade note.** Real booleans behave as before; `None`/blank in the
settings module are still `False`. A string in a bool setting now means what
it says (`"false"` is `False`, `"true"` is `True`). A value that is no
boolean answer, which used to be truthy, now runs the declared default (off
for a surface axis) and fails `manage.py check`, which blocks
`migrate`/`runserver`; processes that never run checks log it once at ERROR.
Fix the value, or parse the environment in the settings module with
`stapel_core.conf.env_bool`.

## [0.105.3] - 2026-12-17

### Fixed

- Shadow user rows: the loser of a first-sight race no longer sends an INSERT
  the server refuses. `create_shadow_row` / `ensure_shadow_user` and the JWT
  first-sight mirror (`get_or_create_user_from_jwt`, both identity-conflict
  modes, and the `rekey` delete-and-recreate) take a transaction-level
  advisory lock on the user id (PostgreSQL) and re-read the row inside the
  INSERT's savepoint; a concurrent writer of the same id waits, finds the row
  and takes the existing loser path (the event path returns the row
  untouched, the token path applies its claims; the `rekey` recreate stops
  before its DELETE). Two consumers of the same registration event therefore
  no longer log `duplicate key value violates unique constraint "users_pkey"`
  at ERROR. The token path locks, re-checks and re-reads on the alias the row
  is written to (`router.db_for_write`), never on a read replica.
  The row is still written by `Model.save()` rather than `INSERT ... ON
  CONFLICT DO NOTHING`, because a bulk INSERT would skip the overridden
  `AbstractStapelUser.save()` (phone normalisation, NULL instead of empty
  email/phone, unusable password and default username) and the `pre_save` /
  `post_save` receivers hosts add on the user model.
  Limits: other backends only get the re-check; a writer that does not take
  the lock still loses on the primary key, handled as before; under
  REPEATABLE READ or SERIALIZABLE the caller's snapshot predates the wait, so
  the loser still sends the refused INSERT (unchanged behaviour, pinned by a
  test).

## [0.105.2] — 2026-12-16

patch (0.105.2): `cdn_claims_sync --json` `totals` carries `measured`.

### Fixed

- `manage.py cdn_claims_sync --json`: `totals` now has `measured` (true only
  when every model run was measured, same value as the top-level key), so a
  consumer reading `totals` alone can tell `added: null` from `added: 0`.

## [0.105.1] — 2026-12-16

patch (0.105.1): CDN claim publishing never fails or raises from a write.

### Fixed

- `stapel_core.django.cdn.claims`: the on-commit claim publish ran in a
  non-robust `transaction.on_commit` hook, so a publisher exception left the
  write committed, propagated to the caller and made Django skip the remaining
  on-commit callbacks (e.g. outbox dispatch). It is now `robust=True`, and a
  raising publisher is counted in `cdn_claim_publish_failures_total` and
  logged at ERROR with the claim key (service/entity_type/pk); the claim is
  repaired by `cdn_claims_sync`.

## [0.105.0] — 2026-12-16

minor (0.105.0): CDN refs by construction. No migration in core; **behaviour change**
for any model declaring `CdnImageField` / `CdnImageListField` (they now claim
and are guarded), and new non-silenceable boot checks (E003 at WARNING in this
release, E004/E005 at ERROR).

### Added

- `CdnRefField` / `CdnRefListField` (`stapel_core.django.cdn`): fields that
  claim the CDN refs they hold on every ORM write path. All `CdnRef*` fields
  of a model form one claim per entity under
  `<service>/<entity_type>/<entity_id>` (defaults: app label, model name, pk),
  overridable with `cdn_claim = CdnClaim(service=…, entity_type=…,
  entity_id=…, live=…, watch=…, extra_refs=…, proof=…)`. Only values shaped
  `<kind>/<64 hex>` claim (`claims.CDN_HASH_REF_RE`). Kwargs `kinds`,
  `item_key`, `refs_from` are not schema (never in `deconstruct()`).
- `stapel_core.django.cdn.claims`: the registry (`registered_claims`,
  `claim_for`, `claim_refs`, `claim_key`), `UntrackedCdnRefWrite`, the
  sanctioned `update(queryset, **values)` / `bulk_update(objs, fields)`, and
  `resync(model_or_queryset)`; `MEDIA_FIELD_NAMES`.
- `manage.py cdn_claims_sync` (additive, idempotent reconcile and backfill;
  measured `added` / `unresolved` through `cdn.refs_sync`; a dry run is
  always unmeasured) and
  `manage.py cdn_claims_audit` (refs held outside a claiming field, in the
  data, sampling the most recent rows by `auto_now`/`auto_now_add`). Beat
  entries: `stapel_core.django.cdn.tasks.get_cdn_claims_beat_schedule()` —
  daily `--since 72h` and a weekly full scan.
- Boot checks `stapel_core.cdn.E003` (a media-named Char/Text/JSON column that
  is not a `CdnRef*` field), `E004` (claim identity collision), `E005`
  (broken `cdn_claim`). All three are security-critical in `check_guard`:
  `SILENCED_SYSTEM_CHECKS` does not mute them. E003 is staged:
  `STAPEL_CDN_CLAIMS["E003_LEVEL"]` is `"warn"` by default in this release, so
  a service whose holder libraries have not adopted the type yet still boots
  and lists the finding; a later release flips the default to `"error"`.
  E004/E005 are ERROR (they fire only on a broken declaration). Exempt a field with
  `CDN_EXEMPT_FIELDS = {"field": "reason"}` on the model, or
  `STAPEL_CDN_CLAIMS["EXEMPT_FIELDS"]` for a model the project cannot edit.
- `STAPEL_CDN_CLAIMS` settings (`UNTRACKED_WRITE`: `error` default / `warn`;
  `E003_LEVEL`: `warn` default / `error`; `EXEMPT_FIELDS`).
- Every save re-asserts the full claim (`old = stored − new`, `new` = the
  whole current set), so the last of two racing writers claims what its row
  holds. `QuerySet.update` / `bulk_update` of a `watch` or `entity_id` field
  are refused like ref fields (route through `claims.update`).
- `stapel_core.cdn.E006` (security-critical): `Model.save_base` was replaced
  after the guard captured it. `E005` also reports a `watch` / `entity_id`
  field that lives on a multi-table-inheritance parent (the child's `update()`
  of it escapes the guard); declare the claim on the parent.
- Cost: every save of a holder with refs publishes one `cdn.refs_sync` event
  (the full set, not a diff); in a monolith the media side takes
  `SELECT ... FOR UPDATE` on the media rows it touches. Historical models
  inherit the guarded field classes harmlessly (never registered).
- Writes to a relation made by a deletion's collector (`SET_NULL`,
  `SET_DEFAULT`, `SET(...)`) are not untracked writes, whatever the value
  (a named residual: the reconcile re-asserts the claim). `F()` / `Func`
  values on a ref or watched field save normally; unbound clones of guarded
  fields pickle.
- `stapel_core.cdn.W001`: a beat process with claim models whose schedule
  lacks the daily or the weekly full-scan reconcile entry.
- `stapel_core.testing.cdn_untracked_write_gate` (autouse when imported):
  untracked ref writes raise in a test suite whatever the settings say.
- Metric `cdn_claim_publish_failures_total{service,entity_type}`.

### Changed

- `CdnImageField` / `CdnImageListField` are subclasses of `CdnRefField` /
  `CdnRefListField`: they claim their refs, and `QuerySet.update()` /
  `bulk_update()` of them raises `UntrackedCdnRefWrite`. Their validation,
  widgets, `get_<name>_url`, E001/E002 and `deconstruct()` output are
  unchanged.
- Core's own transport and log models declare `CDN_EXEMPT_FIELDS` (outbox
  `event_json`, task `payload`/`result`/`checkpoints`, event `payload`,
  gateway `args`): copies of refs whose source entity holds the claim.

### Upgrade

- Run `manage.py check --tag stapel_cdn` before deploying: every plain field
  named like media (`images`, `cover`, `avatar`, `attachments`, …) is listed
  by E003 (a warning now, an error in a later release) until it becomes a
  `CdnRef*` field or is exempted with a reason. Set
  `STAPEL_CDN_CLAIMS["E003_LEVEL"] = "error"` to gate on it today.
- `UntrackedCdnRefWrite` applies only to `CdnRef*` fields, i.e. to models that
  declare one (including the typed `CdnImage*` subclasses); plain
  Char/JSON media columns are not guarded.
## [0.104.1] — 2026-12-16

patch (0.104.1): fix. No migration, no new error code.

- Fixed: `stapel_core.mounts.E004` ignored `gated_urls(..., outside_canon=...)`
  when its check ran before anything had imported the URLconf (Django does not
  fix the order of checks; observed on Python 3.14): the blocks register when
  the URLconf is imported, and the check read the registry first. A declared
  exemption was reported as an error in a fresh `manage.py check` / `migrate`.
  The check now walks the URLconf before reading the registry.

## [0.104.0] — 2026-12-12

minor: additive. No migration, no new error code; one new INFO check id.

### Added

- `gated_urls(..., outside_canon="<reason>")` (`stapel_core.django.surface`):
  declares a URL block whose routes cannot live under the module's
  `api/`/`swagger/`/`admin/`/`schema` sub-surfaces because a protocol fixes
  the path (an OAuth 2.1 authorisation server's `/o/...` and
  `/.well-known/oauth-authorization-server`). `stapel_core.mounts.E004`
  skips exactly the leaf patterns of a mounted block that declares it, per
  pattern object, wherever that object is mounted: re-mounting the same
  pattern objects elsewhere stays exempt, and I001 names the declaring block.
  Every other route of the same module is still checked. A block holding
  `include("<module>")` exempts every leaf of that module; declare it only on
  blocks whose leaves all belong to the declaring library. The reason is
  stored on `SurfaceBlock.outside_canon` in `SURFACE_REGISTRY`; a blank
  reason raises `ValueError`, a non-string one `TypeError`.
- `stapel_core.mounts.I001` (INFO; never fails a check run at the default
  fail level or `--fail-level ERROR`/`WARNING`, `--fail-level INFO` would
  fail on it): one line per exempted route, naming the module, the path, the
  block and its reason, so the exemption stays visible in every
  `manage.py check`.
- `stapel_core.django.surface.outside_canon_patterns()`: the exempt leaf
  patterns of mounted blocks, keyed by object identity (`include()` and a
  path prefix wrap patterns in resolvers but never copy them).

## [0.103.0] — 2026-12-09

Pre-1.0 minor. No migration, no new error code.

### Upgrading

1. **Delegated workspace reads need stapel-workspaces >= 0.42.0.** For a
   request admitted under a delegated token, `get_membership`, `require_role`,
   `require_capability` and the capability fallback now require the
   workspace's `connectors_allowed` in the workspaces answer. An older
   workspaces service does not send it, so those lookups **fail closed**:
   `WorkspaceLookupUnavailable` (`reason="connectors_field"`, a 503 in
   callers that map it) under `strict=True`, `None` otherwise. First-party
   requests are unchanged against any workspaces version. Upgrade the
   workspaces service before (or with) the services that accept delegated
   tokens.
2. **New check `stapel_core.delegation.W003`** when `STAPEL_DELEGATION["ACCEPT"]`
   is on and `ACCESS_TOPIC` is not set. It is a warning and silenceable; a
   deployment running `manage.py check --fail-level WARNING` sees it until it
   either wires access records or silences it. E004/E005 are errors when the
   topic and the middleware are configured without each other.

### Added

- `stapel_core.django.jwt.delegation.current_delegation()` and
  `is_delegated()`: the delegation the current request was admitted under,
  read from a context variable without a request object. It lives in a scope
  of one top-level request: a server handler's `request_started` opens it,
  that handler's `request_finished` ends it. Test-client requests nest into
  it and stamp the request they build; a bare `request_finished` ends one
  only while a test-client start is open on the scope (with
  `close_old_connections` disconnected, as the test client does), so a
  response closed inside a view never ends a scope, whatever the host did
  with that receiver. An admission of a request the test client did not
  build pins the scope: only a server-handler start or finish, or the end of
  its thread or task context, ends it. Narrowing is sticky: once a delegated
  admission happens in a scope, nothing inside it widens it again; nested
  requests inherit it, the most recent admission is the identity. A
  first-party view that dispatches a delegated sub-request is delegated for
  the rest of its request. Missing context is first-party: threads the
  request starts, code before DRF authentication. Limits, documented in
  MODULE.md: a server handler called in-process from a view resets the
  outer scope (dispatch through the test client or a view call instead); on
  Django 5.2 under ASGI the handler's signals cannot reach the request's
  context, so the scope is opened by the admission, pinned and bounded by the
  request's task; background work spawned from a delegated request stays
  narrowed for its lifetime; an admission outside any request (a worker
  thread, a task worker) stays narrowed until the next server-handler start
  in that context and logs one WARNING per process.
- `stapel_core.testing.delegated_context()` (run a block as a delegated
  scope) and the autouse `delegation_context_clean` fixture.
- `stapel_core.testing.reset_delegation_context()`: drop the delegation
  scope inside one test (the autouse fixture clears it only between tests).
- Delegated workspace verdicts (`connectors_allowed: false` → not a member;
  field absent → no verdict), cached under their own versioned keys
  (`workspaces:membership-delegated:v1:…`, `workspaces:capability-delegated:v1:…`)
  as `{"v": 1, "role": …}`; never shared with first-party verdicts.
- `DelegationAccessMiddleware` and `STAPEL_DELEGATION["ACCESS_TOPIC"]` /
  `["ACCESS_QUERY_KEYS"]`: one ids-only bus event per admitted delegated
  request and per scope refusal; failures are swallowed and counted
  (`stapel_delegation_access_total{outcome}`). `path_params` / `query` is
  `null` when that part of the request cannot be read; the record is still
  sent. A request admitted after the middleware returned (lazy authentication
  in a streaming body) is recorded at response close, under its own admission
  only; a sub-request admitted on another request object is recorded on the
  top-level request. A request answered 401 on its own publishes nothing; a
  nested in-process request inside a delegated scope is recorded under that
  scope, also when it was answered 401. Publishing
  is synchronous inside the request: a stalled bus stalls delegated
  responses. Checks E004, E005, W003, W004; E003 also covers the
  two new keys.
- `AnchorPagination.page_items`: the page just served, as a public property
  (`_items` keeps working).

### Security

- A comm schema refusal no longer repeats the offending value. jsonschema's
  own message quotes it (`482913 is not of type 'string', 'null'` for a
  one-time code), and `SchemaValidationError` carried that text, and the
  jsonschema error as its cause, into the caller's exception, the server's
  `logger.exception`, the error a function server sends back and the
  parked-delivery log line. The message is now the field path and the
  violated rule as the schema states it (`payload.code: expected type string
  or null`), with no chained exception; `SchemaValidationError.path` and
  `.rule` hold the two parts. The privilege gateway's `ArgsInvalid` is
  worded the same way (`args.<field>`). Code that matched the old jsonschema
  wording in a refusal's text needs the new one; a missing property still
  reads `'<name>' is a required property`. Property names the caller chose
  are treated as data too: only names the schema declares (`properties`,
  `required`, `dependentRequired`) are written, an undeclared key in a path
  reads `<key>`, properties `additionalProperties: false` refused are
  counted (`2 unexpected properties`), and names, patterns and deep paths
  are capped so the message stays a few hundred characters.

### Fixed

- The OpenAPI error-code walk (`contract.py`) remembered visited functions by
  code object, so of several functions wrapped by one `functools.wraps`
  decorator only the first was followed and the others' error codes were
  missing from the operation. It now keys by function object. Modules whose
  operations reach two such functions gain the missing codes on their next
  `make contract`.

## [0.102.0] — 2026-12-09

Pre-1.0 minor: two behaviour changes a caller can observe (a refused
`mutate_and_emit(using=...)` alias, and late Task outcomes no longer written).
No migration. Fixes from an external review.

### Fixed — the outbox marks only messages the broker accepted

`KafkaBus` dropped a delivery failure into the log, and `flush()` returns 0
after a terminal failure (librdkafka removes the message from its queue either
way), so the relay marked an event that never reached Kafka `dispatched_at`.
Each row now waits for its own delivery report: a report with an error or no
report at all leaves the row unsent for the relay to retry, and a batch
confirms only its delivered rows. New `stapel_core.bus.delivery`
(`track_delivery()`, `expect_delivery()`) carries per-message outcomes; custom
asynchronous backends register messages there. Synchronous backends need no
change.

### Fixed — Kafka DLQ parking is confirmed before the source offset moves

`_send_to_dlq` / `_send_raw_to_dlq` returned success right after handing the
copy to the producer, and the consumer committed the source offset on it. They
now return success only on a clean delivery report for the DLQ copy
(`bus_dlq_total` counts only confirmed parkings). On failure the partition is
rewound to that offset and the parking is retried after a backoff (capped at
30s) without re-running the handler; nothing later on the partition is
consumed or committed meanwhile.

What that costs, so nobody is surprised by it:

- **Duplicate DLQ copies are possible.** A copy whose report timed out may
  still have reached the broker; the retry writes another. DLQ consumers must
  treat parked events as at-least-once (dedupe on `event_id`).
- **The consume thread slows while parking fails.** Each attempt waits up to
  `STAPEL_BUS_FLUSH_TIMEOUT` for the report, then backs off 2, 4, 8 … 30s
  before the rewound offset is read again. Each failure logs at ERROR
  `KafkaBus: offset <topic>[<partition>]@<offset> could not be parked in the
  DLQ (attempt N) — holding the partition at it, retrying in Ns`, and the new
  gauge `bus_dlq_parking_outstanding{topic}` counts the offsets held; it
  returns to 0 when the copy is confirmed.

### Changed — a Task has exactly one terminal outcome

The worker's completion overwrote a deadline FAILED set by `sweep_tasks` and
announced `task.completed` after `task.failed`; a stale sweep could do the
reverse, and two sweeps could both fail a task. Every transition out of a
claimed run is now a conditional UPDATE on the claim `(state, attempts)`, in
the same transaction as its event, so one party decides. An attempt that
finishes after losing its claim is a late outcome: the row keeps the decided
outcome, nothing is announced, no callback runs, and it is logged at ERROR and
counted in `comm_task_late_outcome_total{kind, outcome}`. A stale handler
failure no longer moves a failed task back to PENDING, and an attempt that lost
its claim no longer writes checkpoints or call-ledger entries to the row
(`checkpoint()` logs a WARNING and carries on; it never raises).

The two cases a caller will meet:

- **Late DONE after a deadline FAILED keeps FAILED.** `status()` reports
  `failed` / `deadline_exceeded` with no result. The answer survives only as
  the replies the attempt stored under its call ledger in the overflow store,
  until their TTL; a re-run within it reads them instead of paying again.
- **Recovery race.** When the sweep recovers a task (a finished reply was
  waiting) while attempt N is still running, attempt N+1 owns the row. N's
  DONE is dropped as late and N+1 re-runs the handler: calls recorded in the
  ledger are read back from the store, but any paid work the handler does
  outside `call()` / `checkpoint()` is paid again.

### Changed — `mutate_and_emit(using=...)` refuses a non-default database

The outbox row, the atomic guard and the after-commit dispatch all run on the
default database, so a mutation on another alias committed or rolled back
independently of its event. Any alias other than `default` now raises
`stapel_core.comm.MultiDatabaseEmitError` before anything is written. No
library in the fleet passes `using`.

## [0.101.0] — 2026-12-07

Minor. No migration. Nothing here changes a deployment that does not opt in,
except two additions every project gets: the "no access" admin page and the
session-aware docs authentication.

### Added — config-gated URL surface (`stapel_core.django.surface`)

`gated_urls(name, flags, patterns, settings=…)` mounts a block of routes only
while its configuration flags are on; off, the routes do not exist (404, absent
from OpenAPI). One registry (`SURFACE_REGISTRY`) records the full surface
whether or not it is mounted. A block with no flags must say why it is always
on. Boot checks: `stapel_core.surface.E001` (unsilenceable) when a `sensitive`
block is mounted against its own flags, `W001` for any other. stapel-auth 0.55
is the first user.

### Added — session-auth admin for monoliths

`STAPEL_ADMIN["SESSION_AUTH"]` (env `STAPEL_ADMIN_SESSION_AUTH`, default
`False`): the admin signs in with Django's own session form instead of the
fleet JWT. `JWTAuthMiddleware` then ignores admin paths and sets the cookie's
user per request **without `login()`**, so a resident's cookies can neither log
into the admin nor displace an admin's session. `stapel_core.admin.E003`
(unsilenceable) refuses the combination with a separate auth service
(`STAPEL_AUTH_SERVICE_PREFIX` non-empty).

### Added — "no access" page for a signed-in non-staff user

`AdminAccessMiddleware` (in `COMMON_MIDDLEWARE`, after `AdminLoginRedirect`):
on an admin path, a signed-in account that is not staff gets a 403 page that
says so and offers to sign out, instead of a login form that accepts the
password and lands back on the same account. Both admin modes. Projects that
build their own `MIDDLEWARE` add `stapel_core.django.admin.access.AdminAccessMiddleware`.

### Added — `presets.space(methods, door, landing, create)`

Three independent axes, every one written out: how people sign in
(`methods`), who may register (`door`: `closed` / `requests` / `open`), where a
registrant lands (`landing`: `none` / `personal`). `door="requests"` needs
`landing="none"`. `private_space` and `public_space` take `methods=` and are
named shapes of it; without `methods` they are unchanged.

### Changed — docs views read the session too

`SPECTACULAR_SETTINGS["SERVE_AUTHENTICATION"]` defaults to the JWT cookie **and**
`SessionAuthentication` (a session-signed admin got 401 on Swagger). The
staff-only `SERVE_PERMISSIONS` is unchanged.

## [0.100.0] — 2026-12-02

Pre-1.0 minor: read this. Deployments in consumer mode change behaviour by
default (see the sections below). No migration.

### Upgrading to 0.100

1. **Validated access-token claims carry `exp` and `iat`** (integers, as
   signed) on every path through `jwt_provider.validate_token`, including
   `scope["stapel_claims"]` on a socket and `request_token_claims()`. Code
   that copies these claims into a new payload gets the old token's expiry
   unless it overwrites both (core's minting does).
2. **The token sync saves only the columns whose claim changed**
   (`update_fields`, plus `auto_now` columns), and does not save when nothing
   changed. `post_save` receivers of the user model see those `update_fields`;
   a receiver that expected a full save on every authenticated request no
   longer gets one.
3. **Shadow-row conflicts default to `keep_both`** (consumer mode). A token
   whose username another local row holds gets a second row named
   `shadow_<32 hex of its id>` instead of deleting that row; an email or phone
   held under a unique index is refused (401, nothing deleted). Operators see
   one `shadow_identity_conflict` log line per conflict (`other_id=` and the
   `manage.py rekey_shadow_user` hint) and
   `jwt_shadow_identity_conflict_total{mode,outcome}`. `"rekey"` restores the
   old delete-and-recreate. Before upgrading, look for rows already holding a
   reserved-shaped name that is not their own (PostgreSQL, core's `users`
   table) and rename them:
   `SELECT id, username FROM users WHERE username ~* '^shadow_[0-9a-f]{32}$'
   AND lower(substr(username, 8)) <> replace(id::text, '-', '');`
4. **Delegated tokens are off** unless a service sets
   `STAPEL_DELEGATION = {"ACCEPT": True, "SCOPES": {...}}`. Until then a
   delegated token is 401 everywhere; nothing changes for access/refresh
   tokens.
5. **New checks that can refuse a gunicorn/uvicorn worker** (under
   `STAPEL_BOOT_GATES="enforce"`, the default; `manage.py check` and
   `stapel_preflight` report the same):
   - `stapel_core.jwt.E003` — `STAPEL_JWT_SHADOW_IDENTITY_CONFLICT` is set to
     anything but `"keep_both"` or `"rekey"` (an empty string included). Unset
     refuses nothing.
   - `stapel_core.delegation.E001` — `ACCEPT` is `True` and no scope has a
     usable path rule.
   - `stapel_core.delegation.E002` / `E003` — `STAPEL_DELEGATION` is set and a
     path rule is not a string or does not compile (E002), or `SCOPES` or
     `MAX_LIFETIME_SECONDS` has the wrong shape (E003); these fire whether or
     not `ACCEPT` is on. Unset refuses nothing.
   - `stapel_core.boot.E001` — only when an installed library contributed a
     boot-gate tag (`register_boot_gate_tag`) and one of its checks queried
     the database.
   The delegation and `jwt.E003` checks are security-critical: a
   `SILENCED_SYSTEM_CHECKS` entry does not mute them. Logged once per worker,
   never refusing: `stapel_core.jwt.W003` (`"rekey"` active, ERROR) and
   `stapel_core.jwt.W004` (consumer mode on a `DummyCache` default, WARNING).

### Operator notes (consumer mode)

1. **A second row named `shadow_<32 hex of the id>`.** When an account's
   username is held by another local row, the account's row is created under
   that reserved name instead of replacing the other row. The other row is
   never deleted or modified.
2. **Refusals.** An account whose email or phone another row holds under a
   host unique index is not mirrored: the token authenticates nobody (reason
   `shadow row creation failed (ShadowUserConflict)`), the event handler gets
   `None`. Nothing is deleted. An existing row that a token's email or phone
   collides with keeps its stored value and still authenticates.
3. **One log line per conflict**, key `shadow_identity_conflict`, with the
   field names, `other_id=<the holding row's id>` and the repair command
   (`manage.py rekey_shadow_user ...`); never an email, username or phone.
4. **Refusal memory.** A refused id is remembered per service and path for
   `STAPEL_JWT_SHADOW_REFUSAL_TTL` seconds (default 60; 0 turns it off; a
   value that is not a finite number of seconds up to a week gives the
   default). The key carries `STAPEL_SERVICE_NAME`, else `SERVICE_NAME`, else
   a hash of the default database and the user table, whatever the cache
   `KEY_PREFIX`. A retry is refused without an INSERT or an ERROR line while
   the recorded holder still holds the value (one primary-key query), and
   proceeds as soon as it does not; a cache entry this module did not write is
   ignored. With a `DummyCache` default the memory is inert and
   `stapel_core.jwt.W004` says so (once per worker at WARNING).
5. **`ensure_shadow_user` only inserts.** An event handler never syncs,
   demotes or deletes a user row.
6. **The token sync writes only the concrete columns whose claim changed**
   (a phone compared in its stored E.164 form). A demotion always lands: when
   the email or phone cannot be written (held by another row, or too long for
   its column) the staff flags and roles are written alone; a value too long
   still refuses the token, as before.
7. **`manage.py rekey_shadow_user OLD NEW`** repairs a restored database. The
   default is a dry run that lists every reason `--apply` would refuse
   (`--apply refuses: ...`). It moves every foreign key, one-to-one and
   many-to-many row that references OLD in this database, plus what
   registered re-pointers move, with one UPDATE per relation: `save()` is not
   called and `pre_save`/`post_save` are not sent. Rows of a `RevisionMixin`
   model get new revisions (sync clients receive them), and
   `stapel_core.signals.post_repoint` is sent per relation after commit for
   caches and search indexes. User ids stored without a foreign key are listed
   under "not moved — check by hand", with counts.
8. **Privileges and lifecycle.** A merge (NEW has a row) keeps NEW's flags,
   staff roles, password, `is_active`, email, phone, groups and permissions
   and takes OLD's username; a fresh move creates NEW without privileges,
   groups, permissions or a usable password. `--carry-privileges` and
   `--carry-password` opt in; an inactive OLD on a fresh move needs
   `--keep-inactive` or `--activate`. A reserved-shaped OLD username is never
   carried: a merge keeps NEW's, a fresh move gets NEW's own reserved name.
9. **Locks.** On PostgreSQL the move waits at most `--lock-timeout` seconds
   (default 10) for a row lock. A lock timeout, deadlock or serialization
   failure changes nothing and says a re-run is safe.
10. **Boot refusal.** A mistyped or empty `STAPEL_JWT_SHADOW_IDENTITY_CONFLICT`
    (`stapel_core.jwt.E003`) refuses the gunicorn/uvicorn worker; `"rekey"`
    is logged once per worker at ERROR.
11. **Reserved username shape.** `shadow_` followed by 32 hex digits, in any
    letter case and after NFKC normalisation (what the row stores), is
    refused by `StapelUsernameValidator`, and a mirrored row never takes
    another id's reserved name. Before upgrading, check for existing rows
    whose username has the reserved shape but whose hex is not their own id
    (PostgreSQL, core's `users` table):
    `SELECT id, username FROM users WHERE username ~* '^shadow_[0-9a-f]{32}$'
    AND lower(substr(username, 8)) <> replace(id::text, '-', '');`
    Such a row holds another account's reserved name; rename it.
12. **`exp` and `iat` in claims.** Validated access-token claims (and
    `scope["stapel_claims"]`) carry them as integers.

### Fixed — validated access-token claims carry `exp` and `iat`

`jwt_provider.validate_token` stripped `exp` and `iat` from the claims it
returned. As a result `scope["stapel_claims"]` had no expiry, and a socket
consumer that closes on `stapel_claims["exp"]` never closed. stapel-realtime
treats a missing `exp` as "not expired". The claims now carry both, as the
integers in the verified payload, on every path through `validate_token`:
HTTP middleware, the DRF class, the auth backend, the Channels handshake and
`request_token_claims()`. No existing key changes, and `jti`/`token_type`
stay stripped. A token minted from these claims gets fresh `exp`/`iat`,
because minting overwrites both. Refresh-token validation is unchanged.

### Changed — the token seam never deletes another account's row (`STAPEL_JWT_SHADOW_IDENTITY_CONFLICT`)

When a mirrored row's INSERT collided with another local id's username,
email or phone, `get_or_create_user_from_jwt` took that row to be the same
person under an old id. It deleted the row, with everything that cascades
from it, and re-created it under the token's id. A username is not an
identity: issuers rename accounts (`anon_` to `user_` on signup), consumers
never sync usernames, and the deleted row could belong to somebody else.
Event projections that apply issuer claims through this function inherited
the same behaviour.

New setting `STAPEL_JWT_SHADOW_IDENTITY_CONFLICT`:

- `"keep_both"` (**default**) never deletes or modifies the other row.
  - A username collision (compared after NFKC normalisation, as stored)
    creates the token's account under the reserved name
    `shadow_<32 hex of the id>`, guests included. The request authenticates
    as the token's id, and later requests are plain primary-key hits.
  - An email or phone collision (under a host unique index), or a reserved
    name another id holds, is refused: the seam returns `None` with the
    reason `shadow row creation failed (ShadowUserConflict)`, so the request
    is unauthenticated, not a 500. Every claim, the phone included, is
    inserted in one savepoint, so a refusal leaves no row behind and the
    caller's transaction stays usable.
  - The row under the token's id is re-read before any refusal: if a
    concurrent writer (an event handler, a parallel request) inserted it
    meanwhile, it is synced and returned like any primary-key hit.
- `"rekey"` keeps the previous delete-and-recreate, unchanged, including its
  order (the phone is written after the INSERT).
- `stapel_core.jwt.E003` (an unknown value; the seam runs `keep_both`) and
  `stapel_core.jwt.W003` (`"rekey"` is active) are security-critical, so
  `SILENCED_SYSTEM_CHECKS` does not mute them, and run at worker boot (tag
  `stapel_shadow_identity`, on the boot roster): E003 refuses a
  gunicorn/uvicorn worker; W003 is logged once per worker at ERROR with the
  key `shadow_identity_rekey_active`. `manage.py check` reports both.

Each collision logs one line with the stable key `shadow_identity_conflict`
(ERROR when refused, WARNING when the reserved name is used), with the field
names, `other_id=<holding row's pk>` and a hint naming
`manage.py rekey_shadow_user`. No line carries an email, username or phone,
and a conflict is logged without a traceback. Each increments
`jwt_shadow_identity_conflict_total{mode,outcome}`.

A refused id is remembered in the default cache, per path, for
`STAPEL_JWT_SHADOW_REFUSAL_TTL` seconds (default 60; 0 or less turns the
memory off). The entry records which fields were held and by which id. A
retry inside the window re-checks that with one primary-key query: while the
holder still holds the value the retry is refused without an INSERT or a log
line above DEBUG (`outcome=refused_cached`); once it does not (the conflict
was resolved by hand, or the token now carries another value), the entry is
dropped and the retry proceeds. The memory is read only when no row exists.
`stapel_core.jwt.W004` (tag `stapel_shadow_identity`, an ordinary warning)
names a consumer deployment whose default cache is `DummyCache`, where the
memory is inert and every retry logs; it is logged once per worker at
WARNING with the key `shadow_refusal_memory_inert`.

A token for an EXISTING row whose email or phone another row holds under a
host unique index no longer breaks the request: the save runs in a
savepoint, the row keeps its stored value for the held column, every other
claim (staff flags included) is written, and the request authenticates
(`outcome=kept_local_value path=sync`, one WARNING per id per refusal
window). The sync writes only the columns it changed (see below).

`StapelUsernameValidator` refuses `shadow_` followed by 32 hex digits (any
letter case), so an issuer that validates usernames with it cannot register
the reserved name. Existing rows are unaffected: validators run on forms and
serializers, not on save. The pattern exported to OpenAPI schemas spells the
case-insensitivity as character classes
(`^(?![sS][hH][aA][dD][oO][wW]_[0-9a-fA-F]{32}$)...`), so it compiles in
ECMAScript engines without flags; the NFKC refusal runs in Python only. Independently of the issuer, a username of that
shape arriving at the token seam or the event path that is not the caller's
OWN reserved name is treated as a held username: the row is created under
the caller's own reserved name (WARNING line with
`reason=reserved_for_another_id other_id=<the owning id>`). No id can hold
another id's reserved name locally, so its owner is never refused for it.
Under `rekey` the token seam is unchanged and the event path refuses it.

What a consumer deployment may notice:

- An account whose username matches an existing local row now gets a second
  row under `shadow_<hex>` instead of replacing that row.
- An account whose email or phone matches another row under a unique index
  is refused at this service until the conflict is resolved.
- **A restored service database** (the person is here under an old id OLD,
  the issuer now says NEW): the person's first request creates an empty
  second row under NEW, and the log line names OLD as `other_id`. Run
  `manage.py rekey_shadow_user OLD NEW` (dry run), then
  `manage.py rekey_shadow_user OLD NEW --apply --merge-into-existing`, in
  every service that holds OLD. **Never delete the new row by hand:**
  deleting a user row publishes a deletion tombstone, and the live account
  is then refused in every service.

The event path follows the same setting, without ever deleting. Under
`keep_both`, `ensure_shadow_user` and `create_shadow_row` create the row
under the same reserved name when the payload's username, or the default
`user_<hex12>`/`anon_<hex12>` a payload without one gets, belongs to another
id. They log the same `shadow_identity_conflict` line and increment the same
counter. A taken reserved name, or an email or phone collision, is still
`None`; a row that appears while the call runs is returned, never refused.
Under `rekey` the event path refuses a username collision (`None`), as in the
section below.

### Added — `manage.py rekey_shadow_user <old_id> <new_id>`

The explicit repair for a restored service database in which one person has
an old local id OLD and the issuer now uses NEW. It moves DATA, in one
transaction:

- OLD's and NEW's rows are locked (`SELECT ... FOR UPDATE`, primary-key
  order). On PostgreSQL a row another connection writes for OLD meanwhile
  waits for the move and then fails its foreign key; it is never cascaded
  away or nulled.
- Every foreign key, one-to-one and many-to-many row in this database that
  references OLD (CASCADE, PROTECT, SET_NULL, DO_NOTHING alike) is updated
  to reference NEW, then every registered re-pointer runs.
- The deletion collector, plus a check of every relation, must find nothing
  left on OLD but its own group and permission links; otherwise the move
  aborts with nothing changed, naming the model. OLD is then deleted without
  cascading, inside `shadow_rekey`, so no tombstone is written.

Column rules:

| | MERGE (NEW has a row; `--merge-into-existing`) | FRESH (NEW has no row) |
|---|---|---|
| `username` | taken from OLD; kept from NEW when OLD's has the reserved shape | taken from OLD; NEW's own reserved name when OLD's has the reserved shape |
| `email`, `phone`, every other column | kept from NEW | taken from OLD |
| first/last name, avatar, bio | OLD's where NEW's is empty | taken from OLD |
| `date_joined` / `last_login` | the earlier / the later | OLD's |
| `is_staff`, `is_superuser` | kept from NEW (`--carry-privileges`: OR of both) | false (`--carry-privileges`: OLD's) |
| staff roles, groups, permissions | kept from NEW; OLD's dropped (`--carry-privileges`: union) | none (`--carry-privileges`: OLD's) |
| password | kept from NEW (never carried) | unusable (`--carry-password`: OLD's hash) |
| `is_active` | kept from NEW (never carried) | true; an inactive OLD refuses until `--keep-inactive` or `--activate` |

- The fresh copy is inserted with every nullable column NULL and the unique
  text columns (from the model and the database's own unique indexes)
  parked, so it never collides with OLD; it gets its values once OLD is gone.
- It aborts with nothing changed when OLD and NEW hold the same unique slot
  of a related table (table, constraint and counts listed), and when a
  relation does not target the user's primary key (unsupported).
- The default is a dry run that writes nothing. It prints OLD and NEW side by
  side (username, masked email, `is_active`, `is_staff`, `is_superuser`,
  staff roles, usable password, groups, permission count) with the outcome
  per column, the rows each relation re-points, the registered re-pointers
  with counts, collisions, unsupported relations, and "not moved — check by
  hand": generic relations and non-foreign-key columns named like a user id
  (`user_id`, `owner_id`, `author_id`, `created_by*`, `*_user_id`; a
  heuristic) with the number of rows holding OLD's id, followed by a fixed
  LIMITS paragraph. `--apply` executes and prints the same report.
- New seam `stapel_core.django.users.rekey`: `register_user_repointer(name,
  count=, repoint=)`, `register_user_id_column(model, field)` and
  `register_generic_user_relation(model, ct_field, fk_field)`, called from a
  host's or library's `AppConfig.ready()`, run inside the transaction and
  are shown in the dry run.
- It refuses issuer mode, invalid ids, the same id twice, a missing OLD, an
  existing NEW without `--merge-into-existing`, the fresh-only flags on a
  merge, and a NEW that is tombstoned, deactivated at the issuer or inactive
  here unless `--force-lifecycle`. A database failure names the constraint
  and table, never the values. Every refusal is a `CommandError`.
- It re-points rows in THIS service's database only; each service runs it.
  It clears the refusal memory for both ids.
- One UPDATE per relation: no `save()`, no `pre_save`/`post_save`. A
  `RevisionMixin` model's moved rows get distinct new revisions
  (`MAX+1..MAX+n` under the table's revision lock), so
  `get_changes_since(cursor)` returns them. New signal
  `stapel_core.signals.post_repoint` (sender: the model; `label`, `field`,
  `old_id`, `new_id`, `rows`, `using`), once per relation after commit, never
  on a dry run or an aborted move; `move_rows(queryset, field, new_value)` is
  the revision-aware writer, for custom re-pointers.
- The dry run lists every reason `--apply` would refuse
  (`--apply refuses: ...`), and its "after" column is what `--apply` stores
  (the merged permission count included). A unique index's INCLUDE columns
  do not decide how the fresh copy is parked; its parking name is random and
  retried once on a collision.
- `--lock-timeout SECONDS` (default 10, PostgreSQL). A lock timeout, deadlock
  or serialization failure is a `CommandError` that says a re-run is safe.
- A registered re-pointer whose `count` or `repoint` raises is a
  `CommandError` naming it; nothing changes. `register_user_id_column` and
  `register_generic_user_relation` called again for the same model and field
  under the same name return the existing entry. A char column registered
  with `register_user_id_column` matches the dashed and the 32-hex form of the
  id, and a moved row keeps its form.

### Fixed — the token sync writes only the columns it changed

`_sync_user_from_jwt` saved the whole row from the instance it read at the
start of the request, so a merge by `rekey_shadow_user` or an admin edit
written in between was reverted by any request whose claims changed one
column. It now saves `update_fields` = the changed columns plus the model's
`auto_now` columns, and does not save when nothing changed. The collision
fallback writes only the remaining changed columns. The query count per
request is unchanged. In issuer mode a sync save no longer re-announces
`is_active` (the deactivation receiver skips saves whose `update_fields`
leave it out), because the sync never changes it. `update_fields` carries
concrete columns only (a host model exposing a claim as a property is not
refused). The phone claim is compared in the stored form
(`User.normalize_phone`, E.164), so an unchanged number is not rewritten.
When the identity columns cannot be written (a held value, or a value too
long for its column), the staff flags and roles the claims changed are
written alone; a database error other than a collision still refuses the
token.

### Fixed — an event handler no longer demotes or deletes user rows

`ensure_shadow_user` delegated the INSERT to `get_or_create_user_from_jwt`,
which is a sync and a re-key as well as a create. That caused two defects:

- **A lost race demoted the winner.** If the row appeared between the
  handler's existence check and its INSERT (for example, the account's first
  authenticated request), the token seam synced the event's privilege-free
  payload onto it. In consumer mode that cleared `is_staff` and
  `is_superuser` and overwrote `email`. This was reproduced on Postgres with
  two concurrent transactions.
- **A collision deleted another account.** An event whose username (or email
  under a unique index) belonged to a different local id made the seam
  delete that row and re-create it under the event's id.

`ensure_shadow_user` now writes through a new insert-only primitive,
`stapel_core.django.users.shadow.create_shadow_row`:

- It does one INSERT in a savepoint and never issues an UPDATE or DELETE.
- The new row has `is_staff`, `is_superuser` and `staff_roles` cleared and
  `is_active=True`, whatever the payload carries.
- If the id already exists after a lost race, that row is returned untouched.
- Any other uniqueness collision raises `ShadowUserConflict` naming the
  colliding fields. `ensure_shadow_user` returns `None` for it and logs it
  once at ERROR (key `shadow_identity_conflict`, payload keys only), which is
  its documented contract for "creation failed".

Behaviour change for callers: an event whose username, email or phone
belongs to another account no longer re-keys that account's row. A username
collision gets the reserved name under `keep_both` (see above); anything else
yields `None`.

The token seam's non-pk collisions are covered in the section above.

### Added — delegated tokens

- Short-lived, read-only, scope-limited access on behalf of a user for a
  third-party resource server. `jwt_provider.create_delegated_token(...)`
  signs `token_type: "delegated"` with `scope`, `act.sub`, `sid`, `jti`; the
  lifetime is clamped to `STAPEL_DELEGATION["MAX_LIFETIME_SECONDS"]` (300).
  No refresh counterpart.
- `jwt_provider.validate_delegated_token(token)` runs the same signature,
  expiry, jti-blacklist and user-ban checks as `validate_token`, accepting only
  the new type. `validate_token` is unchanged and keeps refusing it, so the
  middleware, the Django backend, channels and the claims reader refuse it too.
- Admitted only by `JWTCookieAuthentication`, from the `Authorization` header,
  on a service with `STAPEL_DELEGATION["ACCEPT"] = True`, for GET/HEAD on a
  path matching a scope rule (`re.fullmatch` on `request.path_info`). Out of
  scope: 403 `error.403.delegation_scope` (remediation `bug`, ru/es shipped).
  The code is always in the error catalogue; a contract-profile-2 schema
  attaches it (a 403 on every JWT-authenticated operation, writes included,
  since the method rule raises the same code) only when generated under
  `ACCEPT = True`, so a service that does not accept delegation publishes
  no delegation 403.
  Not opted in, cookie-borne, beside a first-party cookie, privileged
  principal, missing claims or over-long lifetime: 401. `request.auth` carries
  a `Delegation`; readers `request_delegation(request)`, `is_read_only(request)`
  in `stapel_core.django.jwt.delegation`.
- The delegated path never writes a user row: the principal is a plain lookup
  of an existing row, refused (401) when that row is staff, superuser,
  anonymous or inactive. No claim sync, no shadow-row creation (no row is 401
  in both modes), no re-key. A `staff_roles` claim or a non-bool privilege
  flag is 401.
- Minting: a claims dict must state `is_staff`, `is_superuser` and
  `is_active`; `extra` may not set identity, privilege or registered claims;
  the principal check runs on the merged claims. `sid` is recorded, not
  checked: the minter records the `jti` against the session for revocation.
- The Authorization scheme is read case-insensitively with any whitespace, so
  no spelling routes a delegated token past its path to a later
  authenticator. Paths over 2048 characters are 403.
- Boot checks `stapel_core.delegation.E001` (accepting with no usable rule),
  `E002` (a rule that does not compile), `E003` (malformed settings), `W001`
  (a rule that matches any path), `W002` (a scope name with whitespace);
  `stapel_delegation` is on the worker boot gate.

### Fixed — the session-status endpoint checks the token type

- `JWTStatusView` reported any validly signed token as a valid access token.
  Each slot now requires its own `token_type` (`access`, `refresh`); the
  response shape is unchanged.

### Changed — a delegated token is admitted only for its row's canonical id

- `delegation.admit()` refuses (401) when `str(user.pk)` of the row it found
  differs from the token's `user_id` claim, so a spelling the primary key
  field coerces (no dashes, upper case, braces, `urn:uuid:`) does not resolve
  to the row. A row stored under its own reserved `shadow_<hex>` name is
  admitted like any other; a delegated request never creates, syncs or
  re-keys a row and never touches the shadow-row refusal memory, in
  `keep_both` and `rekey` alike.

### Added — public page state on the anchor paginator

- `AnchorPagination.has_next`/`has_prev` (properties), `next_anchor()`,
  `prev_anchor()` and `page_state()` (an `AnchorPageState`) give a view that
  answers in its own envelope what `paginate_queryset` decided, exactly as
  `get_paginated_response` sends it. Hosts stop reading `_has_next` and
  calling `_anchor_of`; both keep working.

### Added — libraries contribute check tags to the worker boot roster

- `stapel_core.django.boot.register_boot_gate_tag(tag, owner=...)`, called
  from an app's `AppConfig.ready()`, runs that tag's checks in
  `BootGateMiddleware` after core's roster. Contributions only add; tags core
  keeps off on purpose (`CORE_EXCLUDED_TAGS`) and Django's own tags raise
  `ValueError`. Contributed checks must be settings-only and DB-free: each runs
  with every connection refusing queries, and one that queries is
  `stapel_core.boot.E001`. Readers `boot_gate_tags()`,
  `contributed_boot_gate_tags()`.

## [0.99.8] — 2026-12-02

Patch. No migration.

Deployments can notice: anchors of the created_at/updated_at paginators are now opaque strings of the form `value~pk` (old anchors are still accepted), and a malformed anchor is a 400.

### Fixed — host `SPECTACULAR_SETTINGS` keys survive the import-order repair

- `_unpoison_spectacular_settings` restored only `TITLE`, `VERSION`, `DESCRIPTION` and `SERVE_PERMISSIONS`; every other key a project declared (`ENUM_NAME_OVERRIDES`, `COMPONENT_SPLIT_REQUEST`, custom hooks, ...) was dropped. All declared keys are now restored; `PREPROCESSING_HOOKS`/`POSTPROCESSING_HOOKS` merge as host hooks first, then core's required hooks the host did not list, without duplicates.

### Fixed — anchor pages no longer skip or repeat rows that share an anchor value

- `AnchorPagination` compared the anchor with a strict `<`/`>` on one column,
  so rows sharing a `created_at` (a bulk import) were skipped or repeated at
  a page boundary. A tie-safe paginator now orders and compares on
  `(anchor_field, tiebreak_field)` — `pk` by default — in `next`, `prev` and
  `center`, and emits `<value>~<tiebreak>` anchors.
- New class attributes `tie_safe` (default `False`), `tiebreak_field`
  (`"pk"`), `anchor_separator` (`"~"`). On by default for
  `CreatedAtAnchorPagination` and `UpdatedAtAnchorPagination`; their anchors
  change from `<iso timestamp>` to `<iso timestamp>~<pk>`. A single-value
  anchor is still accepted and pages exactly as before. Paginators on the base
  class (ids, sequences) are unchanged on the wire.
- Schema: a tie-safe paginator declares `next_anchor`/`prev_anchor` as an
  opaque `string` (not `string | integer`, and whatever `anchor_type` says),
  and its `anchor` query parameter as an opaque anchor from a previous page.
  Hosts that publish a schema from a `CreatedAt`/`UpdatedAt` paginator see
  this as contract drift on regeneration.
- A malformed anchor is a 400 on `anchor` (`error.400.field.invalid`) instead
  of a 500 from the database layer (integer anchors) or a bare Django
  `ValidationError` (timestamps).

## [0.99.7] — 2026-11-30

Patch. No migration.

### Fixed — the guarded fetcher's Host header carries a non-default port

- `stapel_core.net.fetch_bytes` sent `Host: <name>` without the port. A
  presigned URL (SigV4) signs `host:port`, so every signed URL on a
  non-default port came back 403 from the object store. The header now carries
  the port unless it is the scheme's default (RFC 9110 §7.2); IPv6 literals are
  bracketed.

## [0.99.6] — 2026-11-30

Patch. No migration.

### Added — prototype hosts for the guarded fetcher

- `STAPEL_SECURITY["SAFE_FETCH_PROTOTYPE_HOSTS"]`: exact host names
  `stapel_core.net.fetch_bytes` may reach over plain http and at a private or
  loopback address, so a local stack can fetch from its own object store
  (`http://s3:8333`). A recording uploaded on a laptop could not be
  transcribed there: the fetch was refused with `scheme_not_https`.
- Honoured only while the posture stage is `"prototype"`. Link-local (cloud
  metadata), multicast, reserved and unspecified addresses stay refused, and
  every other guard is unchanged. A redirect off the listed host is judged
  afresh.
- `stapel_core.presets.E004` (security-critical): the list is non-empty and
  the stage is not prototype. The fetcher ignores the list there.
  `W004` reports the list at every boot in the prototype stage, and a
  non-empty list counts as prototypical for `W003`.
- Not an environment variable: the list is a settings value, like the stage
  that gates it.

## [0.99.5] — 2026-11-20

Patch. No migration.

### Added — credentials an operation checks in its own body

- `stapel_core.django.openapi.contract.accepts_credentials(*Credential,
  session=True, anonymous=False)` and `Credential(name, scheme)`. A view open
  at the DRF layer that checks a credential in its body (a refresh cookie, a
  service key, a single-purpose token) used to be emitted as public (`{}`) or
  as session-only, so a generated client sent nothing, or the wrong thing.
  The declaration rewrites the operation's `security` in every profile — the
  session alternatives unless `session=False`, one requirement per
  credential, `{}` only with `anonymous=True` — and registers each scheme in
  `components.securitySchemes`. Operations without it are unchanged. A
  scheme may be a callable resolved at emission (a cookie name the
  deployment configures).

## [0.99.4] — 2026-11-20

Patch. No migration.

### Added — the session claim (`sid`) and a reader for any service

- `stapel_core.core.jwt_handler.SESSION_CLAIM = "sid"`: the issuer's session
  id, signed into a token pair like every other claim (stapel-auth mints it
  from 0.54.0). Absent from tokens minted outside a session and from tokens
  issued before the claim existed; those keep working unchanged.
- Mint-from-refresh keeps it. `refresh_access_token` re-reads the account's
  claims from the database (`load_user_by_uid` or the caller's loader), which
  knows nothing of sessions, so `sid` used to vanish on every middleware,
  channels or core-view refresh. It is now copied from the verified refresh
  token; a loader cannot name a session, and a refresh token without the
  claim mints an access token without one.
- `stapel_core.django.jwt.claims.request_session_id(request)` and
  `request_token_claims(request)`: the verified claims of the access token
  `request.user` came from (the presented token, or the one the middleware
  re-minted on this request). Verification is `jwt_provider.validate_token`
  (signature, expiry, revocation, user ban) and the token's `user_id` must be
  `request.user`; otherwise `None`. A brick binds rows to the caller's
  session through it without importing stapel-auth and without trusting a
  client-sent session id — on the auth service and on a consumer service
  with mirrored users alike.

## [0.99.3] — 2026-11-20

Patch. No migration.

### Added — `stapel_core.background`: celery optional for a library's jobs

- `@background_task(name=None, **options)` declares a background job once:
  `celery.shared_task(name=..., **options)` when celery is importable, an
  `InlineTask` otherwise, whose `delay`/`apply_async`/call run the function
  in the calling process and return its result. The default name is
  `<module>.<function>`, the name celery gives the task, so adopting the
  decorator renames nothing. Inline, routing and retry options are ignored;
  `bind=True` passes the `InlineTask` as `self` and `self.retry(exc=...)`
  raises `exc` to the caller. Bricks drop their own copies of this shim.

### Fixed — profile 2 binds `error.404.not_found` on the generic lookup

- The error-code walker does not read DRF, so an operation that reaches
  `GenericAPIView.get_object` (retrieve, update, partial update, destroy, a
  detail action calling `self.get_object()`, an override calling
  `super().get_object()`) or `get_object_or_404` had no 404 in its contract
  unless the module declared `@raises(ERR_404_NOT_FOUND)` by hand. Reaching
  one of those framework callables now binds `error.404.not_found`, the code
  core's exception handler answers `Http404` with; collection operations
  stay unbound. Profile-2 schemas of modules with detail views gain the 404 —
  regenerate committed `schema.v2.json`.

## [0.99.2] — 2026-11-20

Patch. No migration.

### Fixed — a paginated list's example documents a page

- Every envelope property of `AnchorPagination` (`next_anchor`,
  `prev_anchor`, `has_next`, `has_prev`, `count`) and `RevisionPagination`
  (`pagination.*`, `revisions.*`) carries an `example`. drf-spectacular wraps
  an item example of a paginated list into the envelope only when it can read
  one per property; without them it fell back to the bare item, and the
  operation documented a page that failed its own schema. A subclass that
  adds an envelope property gives it an `example` too. `Paginated*`
  components gain these examples — regenerate committed schemas.

## [0.99.1] — 2026-11-20

Patch. No migration.

### Added — `error.400.too_many_ids` is a core key

- A bounded id list on a batch request is generic, so core owns the key:
  `ERR_400_TOO_MANY_IDS`, en "Too many ids: {requested} requested, at most
  {limit} per batch request", params `requested`/`limit` typed `integer`,
  remediation `fix_input`, ru/es shipped. Two packages registered it with
  different texts, and an instance installing both failed the stale gate.
  Packages raise core's key with both numbers and do not re-register it; a
  package repeating this exact text is not an override.

## [0.99.0] — 2026-11-20

Minor (pre-1.0: read the Changed list). No migration. Found by a native
client's end-to-end run against a scaffolded backend.

### Added — declared error params reach `errors.json`

- `register_service_errors(..., param_types={code: {param: type}})`, types
  `integer | number | string | boolean`. Declared names the en template does
  not print are appended to the entry's `params`; the entry gains
  `"param_types"` (only when declared — every other entry is byte-identical).
  stapel-kmp's codegen already reads that field to type `params`.
- `error.429.rate_limit` declares the three params `error_429_rate_limit`
  builds: `retry_after` (integer seconds), `retry_after_display` (`M:SS`),
  `retry_after_minutes` (integer, rounded up). `RETRY_PARAM_TYPES`,
  `error_param_types()`.
- `remediation` and `param_types` may name an already-registered key — a
  hint for another package's key no longer needs a copy of its text.

### Changed — the 429 template names all three params

- `error.429.rate_limit` en is now "Too many attempts. Try again in
  {retry_after_display} ({retry_after} s, about {retry_after_minutes} min).",
  ru and es retranslated. A package that re-registered it with this wording
  (stapel-auth 0.53.0) now repeats core's text exactly.

### Fixed — a reworded key can no longer leave its owner's translations behind

- Re-registering another package's key with a different en, without claiming
  it, served the new en next to translations made from the old one, and no
  gate saw it: the owner's catalog gate runs where only the owner's text is
  registered, the rewording package's gate checks only the keys it owns.
  `check_registry_catalog_pairing` (run by `generate_error_keys` at every
  emission) now compares each owner's `.state.json` source hash with the en
  the instance declares: **E `stale`**, naming the package that reworded it
  (`error_text_overrides()`). A library that rewords a core key without
  claiming it now fails its own contract emission — move the wording to the
  owner, or claim the key (`owner=`) and translate it.
- New `stapel_core.i18n.owner_source_hashes(owner, domain, language)`.

### Fixed — falsy docstring examples reach the schema

- `Example: 0`, `Example: false`, `Example: ""` in a DTO's `Attributes:`
  section were dropped (a truthiness test) from both the field `example` and
  the component's attached example, so contract examples missed required
  fields. Presence now decides. `tests/test_docstring_falsy_examples.py`.

## [0.98.1] — 2026-11-19

Patch. No consumer edit.

### Changed — shutting a registration door the posture opens is W001, not E001

- `stapel_core.presets.E001` fired on ANY difference from a security-relevant
  posture value, including a public deployment that shuts a registration door
  `public_space` opens (`AUTH_SSO_REGISTRATION: False` on a phone-only
  project). Shutting a door weakens nothing, so that difference is now
  `stapel_core.presets.W001`: still visible, no longer a deploy blocker and no
  waiver needed.
- `PresetValue` gains `narrower` — the values that move a security-relevant
  key toward safety. Only the registration doors a posture opens carry one
  (`(False,)`). Opening a door the posture shuts, a non-bool value, mock OTP
  on a live stage and the street mandate stay E001.

## [0.98.0] — 2026-11-19

Minor. No migration, no consumer edit: every old import path and settings
key keeps working.

### Changed — the client-IP seam lives in `stapel_core.security`

- `client_ip(request)` and its configuration move from netintel to the
  security namespace: `stapel_core.security.client_ip`, key
  `STAPEL_SECURITY["TRUSTED_PROXY_HEADER"]` (`no_env`, as before).
  `stapel_core.netintel.client_ip` is the same function object, re-exported.
- `STAPEL_NETINTEL["TRUSTED_PROXY_HEADER"]` is still honoured when the new key
  is absent; resolution is `STAPEL_SECURITY` → `STAPEL_NETINTEL` → flat
  `TRUSTED_PROXY_HEADER` → `None`, so a configuration that only used the old
  key trusts exactly the header it trusted before.
  `netintel_settings.TRUSTED_PROXY_HEADER` answers with the effective header.
- New W-level checks: `stapel_core.security.W001` (the legacy key is set —
  move it) and `W002` (both keys set and different — `STAPEL_SECURITY` wins).
- **`stapel_core.netintel.W003` no longer counts `TRUSTED_PROXY_HEADER` as a
  request for IP classification.** A project that set only the proxy header
  stops getting W003 and can drop that `SILENCED_SYSTEM_CHECKS` entry; MaxMind
  paths, HTTP provider keys, `EXTRA_DATACENTER_ASNS` and network-class captcha
  rules still raise it.

### Added

- `stapel_core.security.parse_rate` / `InvalidRate` (a `ValueError`): the
  rate-string parser (`"30/m"` → `(30, 60)`) is kernel.
  `stapel_core.gateway.ratelimit.parse_rate` delegates to it and keeps its
  contract (`GatewayConfigError`, same message).
- Layer gate `tests/test_layering.py` (L0 base / L1 kernel / L2 optional;
  module-level imports may not point upward, lazy ones only through a
  reasoned allow-list; every unit must have a layer) and hard-dependency
  budget `tests/test_dependency_budget.py`. `make layering` runs both. Layers
  are documented in `MODULE.md`.

## [0.97.0] — 2026-11-19

Minor, additive. No migration. Nothing changes for a schema emitted the way
every module emits today (contract profile 1, `stapel_tools.codegen`
defaults): that output is byte-identical.

### Added — contract profile 2 (`stapel_core.django.openapi.contract`)

The per-operation facts a generated native client needs, read only inside
`contract_profile(2)` (stapel-tools' `emit_schema(..., contract_profile=2)`
opens it):

- **Bearer next to the cookie.** The JWT cookie extension declares
  `JWTBearerAuth` (`http`/`bearer`/`JWT`) as a second scheme and every
  secured operation lists both as alternatives. The authenticator has always
  accepted `Authorization: Bearer`; the schema now says so.
- **Public operations from the running gate.** The anonymous alternative
  `{}` is added when the operation's permission stack, run on a request with
  `AnonymousUser` and no token, lets it through (`admits_anonymous`) and the
  handler does not answer `error.401.unauthorized` itself. drf-spectacular
  only recognises `AllowAny` by class, so a gate like stapel-auth's
  `DenyEnrollOnly` read as auth-required. A gate that raises while probed is a
  refusal.
- **Error codes per operation.** `responses.<status>["x-stapel-errors"]` from
  a static walk (`collect_error_codes`): the authenticators, the permission
  stack, the handler through its decorators, closures, function-body imports,
  `self.` methods, service classes and module functions in stapel packages and
  the view's own package, and the request serializer's validators. Only
  registered codes are bound; a status the declaration lacked is added with the
  `StapelError` body (the step-up 403 keeps its challenge schema). New
  `@raises("error.409.x", ...)` declares what the walk cannot see; an
  unregistered declared code refuses the emission.
- **Captcha.** `x-stapel-captcha: {action, token}` on operations guarded by
  `@captcha_protected` (which now marks its wrapper) or taking a
  `CaptchaMixin` request serializer.

### Fixed

- `stapel_postprocessing_hook` (`x-stapel-flows` / `x-stapel-verification`)
  never ran `autodiscover_flows()`, so flows attached post-hoc in a module's
  `flows.py` were invisible to it; it now also reads the flow registry, and
  matches router (regex) routes and renamed path parameters (`pk` → `id`).
- `GET …/site/` declares its body (`SiteBootstrapSerializer`); it was a
  schema-less 200.

## [0.96.0] — 2026-11-13

Minor (pre-1.0: may break a deployment whose environment spells a boolean
with a word outside the list below). No migration. Combines what was proposed
separately as 0.95.4 (workspaces no-verdict logging), 0.95.5 (sitemap) and
0.96.0 (access observer, blank-env booleans, fact-schema ownership).

### Breaking — check before upgrading a deployment

- **A boolean env value outside `1/true/yes/on/0/false/no/off` now fails
  `manage.py check` with the ERROR `stapel_core.conf.E004`** (under the boot
  gate this refuses to boot). It was the warning `W002`.
- **A blank env value (`KEY=`) on a bool/int/float key now means the declared
  default**, not False/0. Default-on gates a template left blank switch back
  on (for example `STRICT_CHECKOUT_RECONCILIATION`, `REQUIRE_DECODER`,
  `APPEAL_REQUIRES_DIFFERENT_ACTOR`).
- **`JWT_COOKIE_SECURE`, `JWT_COOKIE_HTTPONLY`, `SESSION_COOKIE_SECURE`,
  `CSRF_COOKIE_SECURE` are on unless set to a false word.** A plain-http host
  that relied on a blank value or `1` must set `false` explicitly.
- **Default-off hatches now open on `1` / `yes` / `on`**, not only `true`
  (list in the Security upgrade note).
- **A consumer's `on_action(schema=)` no longer writes the emit registry**;
  only a fact's owner does. stapel-orders 0.1.0 with `PAYMENT="mock"` next to
  stapel-billing refuses every checkout on this core: upgrade stapel-orders
  to 0.2.0 first or together.
- **Core's own facts (`gdpr.section.erased`, `gdpr.owner.alive`,
  `notification.requested`) are validated at emit**;
  `stapel_core.gdpr.owners.ERASURE_REQUESTED_SCHEMA` and
  `OWNER_PROBE_SCHEMA` are removed.
- **An access observer that raises withholds the refreshed access token.**
  Only when one is registered (stapel-auth 0.51.0 does): a session-store
  outage turns refreshes into re-logins.

### Security

#### A blank environment value no longer turns a default-on gate off

Since 0.93.0, `AppSettings` read an empty environment variable on a key with a
`bool` default as False. `KEY=` is the line an env-file template leaves, so a
gate documented as default-on (`STAPEL_BILLING["STRICT_CHECKOUT_RECONCILIATION"]`,
`STAPEL_CDN["REQUIRE_DECODER"]`, `STAPEL_MODERATION["APPEAL_REQUIRES_DIFFERENT_ACTOR"]`, …)
ran switched off. The shipped `stapel_core.django.settings` had the same class
in its own reads: `JWT_COOKIE_HTTPONLY` (since the first release) and
`JWT_COOKIE_SECURE`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE` (default-on
since 0.24.0) accepted only the word `true`,
so a blank value, `1`, `yes` or `on` sent the cookie without `Secure` /
`HttpOnly`.

* A blank or whitespace-only value on a `bool`/`int`/`float` key is "unset":
  the declared default applies. String keys are unchanged.
* A `bool` key changes only for `1/true/yes/on` or `0/false/no/off`
  (case- and space-insensitive). Any other word keeps the declared default and
  fails `manage.py check` with the new error `stapel_core.conf.E004` (it was
  the warning `W002`, and the library received the bare string). `W002` now
  covers int/float only.
* New `stapel_core.conf.env_bool(name, default)`: the same rules for a
  boolean read straight from the environment in a settings module; E004
  covers those reads too. `parse_bool_word` is the shared parser.
* `stapel_core.django.settings` reads every boolean through `env_bool`.
* New `stapel_core.conf.env_number(name, default)`: the numeric twin of
  `env_bool` (blank or unset → default; a value that does not parse →
  default and `stapel_core.conf.W002`, never an exception at import).
  `WORKSPACES_NO_VERDICT_LOG_WINDOW_SECONDS` reads through it.

**Upgrade note.** The four cookie flags above are now on unless set to a false
word. These default-off settings now also accept `1` / `yes` / `on` as true,
where only `true` did before: `CORS_ALLOW_ALL_ORIGINS`,
`STAPEL_TRUST_PROXY_SSL_HEADER`, `STAPEL_PUBLIC_API_SCHEMA`,
`JWT_REFRESH_ALLOWED`, `JWT_AUTO_REFRESH_ENABLED`, `STAPEL_JWT_COOKIE_CSRF`,
`SENTRY_SEND_DEFAULT_PII`. **Before upgrading, check that none of them is set
to `1`, `yes` or `on` in an environment where you did not mean it.**
`STAPEL_WS_ALLOW_QUERY_TOKEN` stays tri-state: unset defers to the posture, a
blank or unrecognised value keeps the query-string token off.

### Added

#### The session authority sees every access token a refresh mints

`stapel_core.django.jwt.provider.register_access_observer(observer)`:
`observer(refresh_payload, access_token)` runs after
`JWTProvider.refresh_access_token` mints from a verified refresh token — the
path the JWT middleware (expired-token and proactive refresh), the channels
re-auth and core's refresh view share. A session authority (stapel-auth
0.51.0) records the access jti on the refresh token's session, so a
per-device revoke reaches tokens minted here; before, they were unknown to the
session and stayed valid until they expired. An observer that raises withholds
the token (`None`), so an access token its session could not record is never
handed out. No observer registered: behaviour unchanged.

#### A site-scoped sitemap aggregator (`stapel_core.django.sitemap`)

`sitemap.xml` and `sitemap-<n>.xml` for the request's site, assembled from
`<module>.sitemap_entries` comm Functions registered by name
(`register_sitemap_provider`, `STAPEL_SITEMAP["PROVIDERS"]` merged over it,
`None` removes). Pages close at 50 000 URLs or 50 MiB; alternates render as
`xhtml:link hreflang`; the set is cached per site. A provider that does not
answer is skipped with one warning and the partial set is cached for
`PARTIAL_CACHE_TTL` only. `Site.key` (`brand.key`, else `host`) is the site
key the providers receive.
Environment: every key is read only as `STAPEL_SITEMAP_<KEY>`
(`STAPEL_SITEMAP_ORIGIN`, `STAPEL_SITEMAP_CACHE_TTL`, …); bare names such as
`ORIGIN` or `CACHE_TTL` are never read. Blank means the default;
`STAPEL_SITEMAP_PROVIDERS` is refused (`stapel_core.conf.E002`).

### Changed

#### A workspaces outage is one WARNING per window, not one per request

`get_membership` and `require_capability` logged a WARNING on every lookup
that reached no verdict, so a workspaces peer outage produced one line per
request. They now log the first occurrence per `(peer, reason)` at WARNING
with its context, count repeats within the window (DEBUG), report the count
on the next WARNING, and log one INFO with the hidden total when the peer
answers again. Per process, bounded to 64 keys, no cache involved.
`WORKSPACES_NO_VERDICT_LOG_WINDOW_SECONDS` (env, default 60; `0` disables;
blank or unparseable = 60, see `env_number`).
`WorkspaceLookupUnavailable` gains a `reason` attribute (`transport`,
`path_skew`, `status_<code>`, `capability_call`, default `unknown`) —
additive; raising and strict semantics are unchanged.
Tests: `tests/test_workspaces_no_verdict_log.py`.

### Fixed

#### A consumer can no longer overwrite the emitter's fact schema

`@on_action(name, schema=...)` wrote the consumer's schema into the one
per-name registry `emit()` validates against, so installing a module that
consumed a fact with its own copy of the shape could refuse the OWNER's
emits. Measured: a module subscribing to `payment.completed` with its own
`{reference_type, reference_key, ...}` copy made the payment module's real
payments fail with `'reference_type' is a required property` whenever its
`ready()` ran after the `schemas/emits/` autoload (the normal layout).

- The emit registry is written only by a fact's declared owner: the
  `schemas/emits/` autoload (attributed to the app shipping the file) and
  `action_registry.register_schema(name, schema, owner=None)` (owner
  defaults to the calling package).
- `on_action(schema=)` / `subscribe_action(schema=)` keep their signatures;
  the schema is stored per subscription and checked before THAT handler
  runs. A refusal is parked for that handler only
  (`bus_dlq_total{reason="consumer_schema"}`, ERROR log naming the handler;
  `STAPEL_COMM["UNPROCESSABLE_PAYLOAD"] = "raise"` reports it as the
  handler's failure instead). A consumer schema stricter than the owner's
  filters that consumer and nobody else.
  An event without an `event_type` (built by hand for
  `deliver_to_subscribers()`) has no subscription schema to look up and
  reaches its handlers unchecked, as before.
- New check `stapel_core.comm.E011`: two packages declare one fact's emit
  schema and the schemas validate differently (both named; the first stays
  in force instead of last-writer-wins). `W011`: they validate identically.
- New `stapel_core.testing.assert_module_registers_only_own_emit_schemas(package)`:
  fails when a package passes `schema=` for a fact it does not ship in its
  own `schemas/emits/`, or declares a fact another package also declares.

Observable change: an emit of a fact whose ONLY schema came from a consumer
in the same process is no longer validated at the emitter; a payload that
consumer's schema refuses is now parked for that consumer instead of
refusing the emit. A consumer's `schema=` is no longer visible in
`action_registry._schemas`.

#### Core's own facts are validated at emit in every process

Core ships emit schemas for `gdpr.section.erased`, `gdpr.owner.alive` and
`notification.requested`, but core is not an app with a `schemas/`
directory, so the per-app autoload never read them: a receipt core emitted
was validated only where a consumer happened to register an identical copy,
and under the ownership model above it was not validated at all.

- `stapel_core.comm.schemas.register_core_emit_schemas()` declares every
  `schemas/emits/*.json` core ships with `owner="stapel_core"`. It runs from
  core's `AppConfig.ready()` and first thing in the taskstore's
  `autoload_schemas()`, so core is the first declared owner of its facts in
  either INSTALLED_APPS order. `stapel_core.comm.schema_ownership.CORE_OWNED_ACTIONS`
  is derived from the same files (it now includes `notification.requested`).
- Every payload core emits passes its schema (receipts from
  `register_gdpr_owner`, the provider bridge and the legacy `user.deleted`
  path; the probe answer; `request_notification`). No payload or schema
  changed.
- Core's own subscriptions to stapel-gdpr's facts (`register_gdpr_owner`,
  the provider bridge) no longer pass `schema=` copies of
  `gdpr.erasure.requested` / `gdpr.owner.probe`; the handlers drop a
  mistyped payload themselves (logged `malformed`, nothing erased, no
  receipt). `stapel_core.gdpr.owners.ERASURE_REQUESTED_SCHEMA` and
  `OWNER_PROBE_SCHEMA` are removed.
  `assert_module_registers_only_own_emit_schemas("stapel_core")` passes.

**Upgrade note.** A hand-written emit of `gdpr.section.erased` or
`gdpr.owner.alive` (outside `register_gdpr_owner`) with a field the schema
does not list, or a non-string id, now raises `SchemaValidationError` at the
emitter — inside an erasure's transaction that rolls the erasure back, which
is the intent: fix the payload. A package that ships its own
`schemas/emits/` copy of one of the three facts is now also reported by
`stapel_core.comm.E011` (differs) / `W011` (identical) besides `E010` /
`W010`. Code importing `ERASURE_REQUESTED_SCHEMA` / `OWNER_PROBE_SCHEMA`
reads the payload defensively instead.

## [0.95.3] — 2026-11-05

### Added — `request_notification` takes an optional dedup key

`request_notification(..., dedup_key=None, dedup_ttl=None)`. The key (and
the window in seconds, 1..30 days) ride the `notification.requested`
payload only when set, and stapel-notifications delivers at most one
request per `(notification_type, dedup_key)` within the window, so a
reminder or a debounced reaction no longer hand-rolls its own claim.
Malformed values raise `ValueError` before anything is published; calls
without a key publish the payload they always did.

## [0.95.2] — 2026-11-04

### Changed — discarding a code that is not there logs at INFO

`OneTimeCodeStore.discard()` finding no pending code is the ordinary case
(an erasure of a user with no code in flight) and logged a WARNING on every
such erasure. It now logs at INFO; `unblock()` and other drops keep their
WARNING. `measured_drop()` takes an explicit `absence_level`.

## [0.95.1] — 2026-10-29

### Fixed — the identity mirror confirms an erasure of a user it never saw

`gdpr.identity.erase_subject` returned `None` for an account this service
had never mirrored. The mirror claims every `account`, so the orchestrator
opened a part for it and waited; `None` receipts nothing, and the part was
swept to TIMEOUT — every erasure of a person who never touched one of the
mirroring services ended incomplete. It now answers
`{"identity_mirror": 0}`: nothing of that person is stored here, which is
the post-condition.

### Fixed — share-link tokens no longer reach the process's own logs

A share link is a bearer token in the path, and the WSGI access log (request
line and referer) and Django's `Not Found: <path>` warning are written by the
service itself, after any proxy that masks it. `observability.url_secrets`
replaces the segment after each name in
`STAPEL_OBSERVABILITY["SECRET_PATH_SEGMENTS"]` (default `["share",
"shares"]`) with `<redacted>`; core's AppConfig attaches its filter to
`gunicorn.access`, `django.request`, `django.server` and `uvicorn.access`.

## [0.95.0] — 2026-10-23

### Added — `manage.py run_seeds` runs the seeds a project declares

A project names its seed commands in `settings.STAPEL_SEEDS` (a list of
management command names, default empty) and `python manage.py run_seeds`
runs them in order with `call_command`. Every seed must be idempotent: the
generated `bootstrap.sh` runs it on every start as an `optional "seeds"` step,
so a failure degrades the boot and names the seed instead of stopping the
service. Every name is checked before anything runs (an unknown name fails
listing the missing commands); a failing seed stops the run and is named;
`--list` prints the declared seeds. Library seeds keep their own bootstrap
steps; this is the place for a project's own data.

## [0.94.0] — 2026-10-22

### Added — in-process bus subscriptions that survive a bus reset

`stapel_core.bus.subscribe_in_process(topic, handler)` is the public way for a
library to consume a topic in this process when the bus is in-process (no
consumer command can run there). The registry outlives `reset_bus()` and
`MemoryBus.clear()`; `MemoryBus.publish` delivers to it, and a `RoutingBus`
delivers through the backend that owns the topic. `carries_in_process(topic)`
and the public `BusBackend.backend_for(topic)` (`RoutingBus`: the route's
backend) answer whether a topic is delivered in-process; a routing bus with a
`memory` route used to be read as "not in-process" by `sync_cdn_refs`, and the
claim was lost. `sync_cdn_refs` now relies on stapel-cdn's subscription (cdn
0.30.0) and calls `cdn.refs_sync` only when nothing in-process consumes the
topic (an older stapel-cdn).

### Added — `user.deletion_initiated` pairs with `user.deletion_cancelled`

`stapel_core.lifecycle.E001` now also reports an app that handles
`user.deletion_initiated` and registers no `user.deletion_cancelled` handler:
the grace period is cancellable, and what was paused at its start stayed paused.
An explicit no-op handler is a green answer. stapel-cdn < 0.30.0 is reported.

### Fixed — two owners' required config rows of one name are both checked

The CONFIG.MD manifest kept one row per key name, so when two libraries each
declared a required knob of the same name only the later was checked by
`stapel_core.config.E001/E002`. Rows are now keyed by `(owner, key)`:
`parse_config_rows()` / `load_manifest_rows()`, and `get_config(key,
owner=...)` reads a named owner's row. `parse_config_md()` / `load_manifest()`
keep their key view (the later row of a name, as before). One environment
variable declared by two owners is reported once.

## [0.93.1] — 2026-10-22

### Fixed — an unanswered function call no longer fails a single-attempt Task

A Task whose handler's `call()` found no responder (`FunctionNotRegistered`:
the serving worker was restarting, nobody received the request) was treated
like any failure, so a priced kind running with `max_attempts=1` parked on
the first try and failed its caller for good — a few seconds of a rolling
deploy were enough to fail a pipeline run. Such a failure now gets up to
`STAPEL_COMM["TASK_UNANSWERED_RETRIES"]` (default 3) attempts on top of
`max_attempts`, on the ordinary backoff and sweep. The grace applies only to
the unanswered call: any other failure past `max_attempts` still parks, so a
provider is never called more often than `max_attempts` allows. `0` restores
the old behaviour.

## [0.93.0] — 2026-10-22

### Changed — an environment value arrives in its default's type

`AppSettings` returned an environment variable as the raw string, so
`MAX_IMAGE_SIZE=5242880` compared a str with an int (a 500 on every upload)
and `REQUIRE_DECODER=False` stayed truthy. A key with a `bool`/`int`/`float`
default is now read from the environment in that type. A value that does not
parse passes through unchanged and is reported by the new warning
`stapel_core.conf.W002`; `AppSettings(..., env_raw=("KEY",))` declares a key
whose library parses the string itself. Settings-dict and flat-setting values
are untouched.

### Fixed — `config.E001` ignored the settings the process runs on

An `env`/`vault` row resolved only from `os.environ` and the secrets provider,
so a `SECRET_KEY` written in `dev.py` (or core's own `get_secret` fallback)
still failed `manage.py check`. A required key defined in Django settings with
a non-empty value now passes; whether it is a placeholder stays
`stapel_prodguard`'s question.

### Added — a provider's `LookupError` survives `call()`

In-process `call()` wrapped every provider exception in a bare
`FunctionCallError`, so a caller written against a provider's documented
`LookupError` (`categories.features` for an unknown category) never caught it
and answered 500. The new `comm.FunctionLookupError` is both a
`FunctionCallError` and a `LookupError`; the remote function view answers it
as `422 {"kind": "lookup"}` and the HTTP transport re-raises it.

### Fixed — CDN ref claims were dropped on the in-process bus

`sync_cdn_refs` only published on the bus. On the shipped default
(`MemoryBus`) no consumer process can exist, so listing, profile and chat media
stayed unclaimed and `sweep_unclaimed` deleted it after `UNCLAIMED_TTL_HOURS`.
On an in-process bus the claim is now also applied through the `cdn.refs_sync`
comm Function; a failure returns `ok=False` with a warning naming the sweep.
`BaseBusConsumerCommand.get_topics()` resolves a consumer's topics at start,
so a consumer can read the same setting its producer reads.

## [0.92.4] — 2026-10-22

### Fixed — a module's nav link pointed at its own idea of its mount

A module registered its admin-menu link as a literal path
(`/translate/admin/dashboard/`), so a host that mounted it elsewhere — under
`URL_PREFIX`, inside an `api/` include — rendered a link to a 404.
`register_nav_link(..., url_name=...)` (and the `NAV_LINKS` overlay key
`url_name`) is reversed against the host's URLconf at render time; `url`
stays the fallback for a name this URLconf does not serve (a sibling
service), and a link with neither is hidden. `nav.link_url(link)` is the one
resolver `nav_sections` and `current_dashboard_url` use. New system check
`stapel_core.nav.W007`: an internal nav link whose path nothing serves,
unless its first segment is a declared sibling service.

## [0.92.3] — 2026-10-22

### Fixed — an anonymous request for the schema answered 500 instead of 401

The 401 envelope carried DRF's `ErrorDetail` in `params.detail`, wrapped in a
`ReturnDict`, and the schema view's YAML renderer (`yaml.safe_dump`) can
represent neither, so the staff-only schema crashed for every caller without
credentials. `StapelErrorSerializer.data` now returns plain JSON types
(`errors.plain_json`: `ErrorDetail` and lazy strings to `str`, DRF return
containers to `dict`/`list`), so every error envelope renders under every
renderer. Tested across all exception-handler tiers with the JSON, OpenAPI
JSON and OpenAPI YAML renderers, and on the schema view itself.

## [0.92.2] — 2026-10-17

### Fixed — a broker restart logged ERROR with a traceback from every process

No NATS connection passed an `error_cb`, so nats-py's fallback logged each
`UnexpectedEOF`, refused connect and failed name lookup as
`ERROR nats: encountered error`, once per reconnect attempt. Every connect
site (functions client and server, bus publisher and consumer) now takes its
callbacks from `stapel_core.net.nats_log.ConnectionLog`: a transient error is
one WARNING per outage without a traceback (repeats are DEBUG), disconnect is
WARNING, reconnect INFO, a close nobody asked for is ERROR, and any other
error stays ERROR. A filter on the `nats.aio.client` logger downgrades the
same transient classes when nats-py logs them itself.

### Fixed — a timed-out bridge call left its coroutine running

`NatsBridge._run` and the JetStream bus's `_run` gave up on the future but
never cancelled it. A first connect retries for ever with
`max_reconnect_attempts=-1`, so each call made while the broker was
unreachable left one more connect loop behind. The future is now cancelled
on timeout.

## [0.92.1] — 2026-10-15

### Fixed — `settings` rows crashed `manage.py check`

Libraries declare keys that live in Django settings with a default as
`| KEY | settings | … |` in their CONFIG.MD; the project manifest aggregates
those rows, and `parse_config_md` accepted only `env|vault`, so
`check_required_config` raised `ConfigManifestError` for any project that
selected such a lib. `settings` is now a third source: it is read from the
owner's `STAPEL_<MOD>` dict, then a flat setting, then the row default, never
from env or vault. A required `settings` row that resolves to none of those is
`stapel_core.config.E002`, with a hint naming the manifest row.

## [0.92.0] — 2026-10-15

Minor: `invalidate_membership_cache(workspace_id, user_id, *,
absence_is_normal=False)`. The membership authority drops the key on every
member change and almost never holds a cached verdict itself, so a miss
there logged a warning per change (126 a day on a client fleet once guest
smoke runs joined). With `absence_is_normal=True` the miss is DEBUG; every
other caller keeps the warning. Also ships the 0.91.1 fix below, which was
never published on its own.

## [0.91.1] — 2026-09-25

### Fixed — an idle task sweep was a warning a minute

`sweep_tasks` wrote its summary line to stdout on every run, and Celery
re-logs a task's stdout at WARNING: on a client fleet three workers logged
4320 "failed 0 expired task(s), recovered 0 …, re-announced 0 …" warnings in
72 hours, burying real ones. The line is now written only when the sweep
failed, recovered or re-announced something, or at `-v 2`; an idle run logs
it at DEBUG.

## [0.91.0] — 2026-09-25

Minor: the middleware's mint-from-refresh asks the session authority, and
the refresh log names a user id instead of an e-mail.

### Fixed — two refresh paths, two answers

Measured on a client fleet (2026-09-19..24): one browser's explicit
`/token/refresh/` was refused 27 times in five days (its refresh jti was no
longer its session's current one), while `JWTAuthMiddleware` minted 25
access tokens from the same refresh token on expired requests to the auth
service. The client saw "refresh 401, /me 200", bounced to sign-in with
`session_revoked=1`, and a 7.1 GB upload was lost at its `complete` call.
The middleware only knew the blacklist; the session table lives in the
auth module, which core cannot import.

New: `stapel_core.django.jwt.provider.register_refresh_check(check)`.
`check(payload) -> bool` receives the verified refresh claims; any `False`
and `jwt_provider.refresh_access_token` mints nothing. It is the one choke
point every mint-from-refresh goes through — the middleware's expired and
proactive paths, the Channels cookie handshake, and the auth module's own
view — so they can no longer disagree. With no check registered nothing
changes. stapel-auth registers its session check from 0.45.0.

### Fixed — e-mail addresses in logs

`JWTAuthMiddleware` logged `Token refreshed for <email>` and
`django.groups` logged the address of every user added to the staff group.
Both now log the user id.

## [0.90.0] — 2026-09-22

Minor: a task announcement that reaches a service whose database never
held the row is classified by who announced it.

### Fixed — "announced but no such row" was an ERROR about the topology

Measured on a client fleet: 32 ERROR lines a week from the agent
service's action consumer, one per transcription — every one of them about
a task that was being executed, correctly, by the recordings service that
had started it.

Services share one bus and separate databases. A recordings service starts
`llm.transcribe` in ITS taskstore and executes it through its bridge to
the agent's Function; the agent service registers the same task kind, so
its consumer hears the same `task.requested`, looks in ITS taskstore, finds
nothing — because there is nothing to find — and logged the error 0.85.0
introduced for a genuinely missing row. The announcement was never lost:
the row lives in the announcer's database, and the announcer ran it. The
log line said "dropped", which sent an on-call engineer hunting for a race
that does not exist (the outbox publishes only after the row committed —
`comm/actions.py` `on_commit`; `start()` joins the caller's transaction).

`handle_task_requested` now passes the announcement's `service` to
`execute()`, and a miss is classified:

- announced by ANOTHER service → INFO, skipped: it is that service's task
  in that service's database;
- announced by THIS service (or unattributed) → still ERROR, and now also
  parked in `bus_dlq_total{topic="task.<kind>", reason="orphan"}`, the
  series a deployment already alerts on. Redelivery cannot repair it: the
  row was deleted in flight, or the consumer reads a database the
  announcer did not write to.

A row that IS found is executed whoever announced it, so a fleet whose
services share one database is unchanged.

`execute(task_id, *, announced_by="", kind="")` — the keywords are
optional; direct callers are unaffected. The Celery executor forwards them.

## [0.89.0] — 2026-09-21

Minor: a Function reply that was produced is no longer lost because nobody
was listening, and a healthcheck can tell a busy consumer from a hung one.

### Fixed — the answer was published into a subject nobody owned

Measured on a client host, twice inside half an hour, on paying work.

A service runs its Task executor inside a bus consumer. The consumer's
HEALTHCHECK budget was 90 seconds; its longest handler is a speech-to-text
call over a two-and-a-half-hour recording. So the probe went red on a
process that was merely busy, the supervisor restarted it — and 21 seconds
later the provider published the finished transcript into an inbox that had
died with the process. NATS core request-reply keeps nothing: the broker
dropped it. The same thing happened to a six-call summary 26 minutes later.
Both tasks sat RUNNING until their deadline and were buried
`deadline_exceeded`; two paid results existed the whole time and were never
read.

Three hops, three mechanisms, none of which requires the transport to
become something it is not:

**The provider persists before it publishes.** When a caller NAMES a call —
`call(..., reply_key=...)`, derived automatically from the task for any call
made inside a task handler — `serve_functions` writes the finished frame to
the shared overflow store under a key the caller can compute on its own, and
only then answers. The ordering is the mechanism: everything after that line
can fail without costing the work. Errors are never persisted — an error is
an answer worth retrying, and a stored one would make a transient provider
failure permanent for the length of the TTL.

**The caller comes back for it.** `nats_function_transport` looks on the
shelf before it issues a named request (an earlier attempt may already have
been answered) and again after one fails. A reply lost to a reconnect, a
restart or a dead inbox now costs a read instead of the provider's price.

**A deadline does not bury paid work.** `sweep_tasks` asks the store whether
any of an expired task's calls has already been answered, and if one has it
returns the attempt and grants a grace window instead of writing an epitaph —
the re-run resolves the call from the store and touches no provider. Only
when nothing is waiting, or the ladder is exhausted, is the task failed, and
now with an ERROR line naming the task. `STAPEL_COMM["TASK_RECOVERY_GRACE_SECONDS"]`
(default 300) sizes the window.

### Fixed — the probe caused the outage it exists to detect

`bus_consumer_alive` could only read the heartbeat file's mtime, and while a
handler runs the loop does not poll and the file is not refreshed. So "idle
and polling" and "four minutes into a legitimate handler" aged identically,
and the documented advice was to size `--max-age` above the longest handler
and hope. The deployment above had not.

The consumer knows which state it is in, so it now writes it down:
`ConsumerLiveness.handling()` stamps the file with the fact that a handler is
running and the budget it has. The probe judges work in progress against that
budget (`--max-handler-age`, else `STAPEL_BUS_HANDLER_BUDGET_SECONDS` as the
consumer recorded it, else `--max-age` — today's behaviour when nothing is
stated), and a handler past its budget is still red, because that one is a
hang. A failure while a handler is in flight now says in words what
restarting the container is about to cost.

### Fixed — two silent drops

* A `task.requested` naming a task id that matches no row was a bare
  `return`. It is an ERROR now: an announcement about work this service
  cannot account for is not a thing to notice by its absence.
* A task cleared its checkpoint ledger from a row that had been stale since
  the claim, so the column emptied but every overflow object it referenced
  stayed in the bucket — a second verbatim copy of a private payload under
  no row of any table, which is exactly what the postbox rule exists to
  prevent. The clear now runs against the ledger the handler actually wrote.

### Added

* `comm.overflow.durable_key` / `put_durable_reply` / `take_durable_reply` /
  `durable_reply_exists` / `discard_durable_reply`.
* `comm.tasks.reply_key_for`, `TaskContext.name_call`,
  `recoverable_replies`, `discard_replies`.
* `bus.liveness.heartbeat_state`, `handler_budget_seconds`,
  `HEARTBEAT_POLL` / `HEARTBEAT_HANDLING`.
* `comm_task_reply_recovered_total` — tasks whose deadline was extended
  because a finished reply was waiting. A rising line is a transport
  dropping answers, which the task table alone cannot show: a recovery
  looks exactly like an ordinary retry.

## [0.88.1] — 2026-09-20

Patch: a disabled throttle window no longer erases the count it was holding.

`throttle.claim_slot(key, 0)` — the shape a caller uses to END a window
deliberately (a test, a deployment that turns the limit off) — returned
`(True, 0)` flat, so the loud line that followed claimed to stand for one
occurrence while three had been swallowed behind it. The suppressed figure is
the whole reason the count is carried; dropping it at the one moment it is
read is the bug wearing the feature's clothes. Caught by stapel-agent's suite
moving onto the shared slot.

`interval <= 0` now drains both halves of the count — this process's own and
the shared counter — reports the larger, and clears them, so the next window
starts from zero rather than from a leftover.

## [0.88.0] — 2026-09-20

Minor: one set of numbers per service, not one per worker. Multiprocess
metrics, gauge aggregation modes, a cross-process alert throttle, check
W006.

### Fixed — the scrape reported whichever worker answered it

Measured on a client host, not inferred. Services run their web container as
`gunicorn` with 2 gthread workers and no `PROMETHEUS_MULTIPROC_DIR`. Every
worker is a separate OS process, `prometheus_client` keeps its values in that
process's memory, and a scrape reaches exactly one of them — whichever the
listening socket handed the connection to.

A gauge set in one worker (a provider out-of-credits flag) was therefore
visible only on the scrapes that landed on that worker: an **instant query
came back EMPTY while a twenty-minute range query showed samples of 1**.
Counters undercount by the share of scrapes that miss the worker that owns
them, gauges flap between their value and absence, and every Grafana rule
written over an application metric is a coin flip. Celery's prefork pool has
the same split the other way round: task bodies run in forked children, the
exporter runs in the parent.

The failure is silent in both directions. Nothing logs, nothing 500s, and a
dashboard of a service that records nothing looks exactly like a dashboard of
a service where everything is fine.

### The mechanism, and why this one

`prometheus_client`'s own multiprocess mode — mmap-backed values in a shared
directory plus a `MultiProcessCollector` that reads them — wired properly
rather than switched on. The facade's Prometheus backend has collected
through a `MultiProcessCollector` since 0.36.0 when the env was set; what was
missing was everything that makes setting it *correct*:

* **`stapel_core.observability.multiprocess`** — the module the rest hangs
  off. `prepare_multiprocess_dir()` creates the directory and removes every
  `.db` file in it; `mark_process_dead(pid)` retires a worker's live-mode
  gauges; `process_model_workers()` answers "does this process fork
  workers?" for check W006.

  The wipe is not hygiene. The files are named by pid, a restarted container
  hands out the same small pids again, and a leftover `counter_9.db` from the
  previous run is silently adopted by the new pid 9 — a counter that appears
  to jump or go backwards, which Prometheus reads as a reset.

* **`stapel_core.observability.gunicorn`** — a gunicorn config module.
  `on_starting` (master, before any fork) prepares the directory; `child_exit`
  (master, when a worker dies for any reason) calls `mark_process_dead`.
  Usable whole — `-c python:stapel_core.observability.gunicorn` — or composed
  into a deployment's own config by importing the two hooks, or by
  `install(globals())`.

* **Celery's `worker_process_shutdown`** now retires a finishing prefork
  child, alongside the `celeryd_init`/`beat_init` handlers 0.60.7 added.
  Without it a recycled child keeps contributing its last gauge value
  forever, which is an alert that can never clear.

* **`multiprocess_mode` on every gauge.** `metrics.gauge(...)` takes it and
  the Prometheus backend passes it to the collector. This is the part a
  deployment cannot add from outside, and the part that silently breaks
  dashboards: `prometheus_client`'s default is `all`, which emits **one
  series per pid** — a panel that was one line becomes N lines labelled by a
  number that means nothing and disappears on the next recycle.

  The facade's default is `livemostrecent`, chosen because its single-process
  behaviour is identical to what a gauge always meant (the value the last
  writer set), so a call site that says nothing keeps its semantics while a
  second worker stops splitting the series in two. `live*` throughout: a
  process that has exited must stop voting.

  Core's own gauges now declare theirs:

  | metric | mode | why |
  |---|---|---|
  | `stapel_bus_consumer_assignment_size` | `livesum` | each consumer process owns a DIFFERENT share of the group's partitions; the question is whether the service consumes the whole topic. `max` would hide a process that owns nothing — the exact failure 0.87.0 exists for. |
  | `stapel_bus_consumer_seconds_since_last_poll` | `livemax` | the alert is "has ANY consumer stalled", so the stalest one is the answer. `live` because a process that exited is not a stalled consumer, and its final staleness would otherwise grow forever. |

* **`stapel_metrics_multiprocess`** on `/api/metrics/` — 1 when the
  exposition aggregates every worker of this service, 0 when it is one
  process's own memory. The difference was invisible from outside, which is
  why it went unnoticed; now a scrape states which of the two it is.

**A deployment with the variable unset behaves byte-identically to 0.87.0.**
Every function here answers "not in multiprocess mode" and returns, and a
declared `multiprocess_mode` is inert in a single process (asserted:
exposition text compared with and without one).

### Added — `stapel_core.observability.W006`

Fires when the process model forks workers (gunicorn `--workers`/
`WEB_CONCURRENCY` > 1, or a Celery prefork pool with concurrency > 1) and
`PROMETHEUS_MULTIPROC_DIR` is unset, naming the worker count and what
fraction of the service a scrape therefore reports. Gated on the same
evidence-of-intent as W001–W005, silent for statsd (the agent aggregates) and
for an unavailable backend (W002 already says that). It fires on the process
model, which is knowable at boot — not on "the gauge you set is invisible",
which is knowable only as an incident.

### Added — a throttle that holds per SERVICE

`stapel_core.observability.throttle.claim_slot(key, interval)`.

The same arithmetic, on the alerting path. "One ERROR per provider per hour"
written as a module-level dict is per WORKER: six workers refusing produce
six pages about one fact, and the operator's answer to that is a filter rule,
after which the real alert is filtered too.

A slot is `cache.add(key, 1, ttl)` — atomic on Redis (`SET NX EX`) and
memcached — so exactly one process in the fleet wins the window; the losers
`incr` a companion key and the next winner reports how many occurrences it
stands for (the shape `stapel-notifications` proved in production).

`locmem` and `dummy` are detected as NOT shared and fall back to the
process-local dict: dummy stores nothing, so `add()` always succeeds and
every occurrence would be loud — a throttle that silently stops throttling.
The fallback is exactly today's behaviour, chosen over "no throttle", because
losing the rate limit turns one true alert into a storm.

Verified with two real interpreters over a file-based cache: 10 occurrences
across 2 processes → **1** alert.

### Compatibility

* No API is removed. `exporter.multiprocess_dir` still resolves (the
  multiprocess half moved to its own module and is re-exported).
* A host's own `MetricsBackend` subclass written against the old `gauge()`
  signature keeps working: the facade retries without the keyword and says
  so once, rather than dropping every gauge over an argument it never had to
  know about.
* `prometheus-client>=0.19` already accepts every mode used here.

## [0.87.0] — 2026-09-19

Minor: a consumer that is a member of no group stops being able to look
alive. New settings, a new management command, new metrics.

### Fixed — 16 hours of a container that was "Up" and consuming nothing

On a client host a broker disturbance made a Kafka action consumer log

    SESSTMOUT ... revoking assignment and rejoining group

and it never rejoined. It then polled, quietly, for **16 hours**: no error
after that line, the container `Up`, no healthcheck failure, autoheal idle —
while the consumer group had ZERO members, lag grew without bound, and not
one message was processed until a human restarted the container. Every
`consume_actions`-style worker in every deployment could do this.

Three separate things allowed it, and each is fixed:

1. **Nothing read the assignment.** A `poll()` returning `None` looks the
   same whether the topic is quiet or this process belongs to nothing. The
   only thing that tells them apart is the partition assignment, and no code
   in the loop looked at it. `stapel_core.bus.liveness.ConsumerLiveness` now
   tracks the last successful poll, the last non-empty assignment, the
   assignment size (from librdkafka's `on_assign`/`on_revoke`/`on_lost`
   callbacks, cross-checked against `consumer.assignment()`) and the client's
   `error_cb` — fatal errors, `_ALL_BROKERS_DOWN`, `_MAX_POLL_EXCEEDED`.
   Those classes never arrive as a *message*, so a loop that watches only
   messages is structurally blind to them.

2. **The heartbeat file lied.** It was touched after every poll *return*,
   including the returns of a consumer that owned nothing — so during the
   whole outage the liveness file stayed seconds old. It is now refreshed
   **only while partitions are owned**. The in-process watchdog thread that
   read that same file is deleted outright: a watchdog whose evidence the
   failing loop keeps writing cannot detect the loop failing, and it is the
   reason nothing fired all night.

3. **There was no way out.** The cure is not a cleverer in-process rejoin —
   librdkafka's own rejoin is the thing that silently failed. An empty
   assignment (or no successful poll) for longer than
   `STAPEL_BUS_CONSUMER_STALL_SECONDS` **while the brokers are reachable**,
   or a fatal client error, is now logged CRITICAL with the facts and the
   process **exits 75**, so the supervisor (`restart: unless-stopped`, a k8s
   restart) hands the client a fresh process that joins the group cleanly.

Two conditions are deliberately not that. **Unreachable brokers** (a real
metadata request, not an assumption) hold the exit back and log instead — an
empty assignment is then the correct state of the world and a restart loop
against a dead cluster is churn. **A handler slower than the window** is work
in progress, not silence: its elapsed time is credited back to both
baselines, so no worker is ever killed mid-message, and a handler that
outruns `max.poll.interval.ms` is reported as itself, with its own fix (a
shorter handler, or a larger interval). The poll timeout is also bounded at
1s whatever the caller passes — a loop that can block forever can notice
nothing, including this.

### Added — `manage.py bus_consumer_alive`, for the supervisor

`python manage.py bus_consumer_alive --max-age 90` exits 0/1 on the age of
the heartbeat file. It is a **separate process** on purpose. As a Docker
HEALTHCHECK it is also what covers the one case the in-loop rule refuses to
act on, a handler that hangs forever, so pick `--max-age` above the longest
handler in the service:

```yaml
  actions-consumer:
    command: python manage.py consume_actions
    restart: unless-stopped          # the exit is only useful with this
    healthcheck:
      test: ["CMD", "python", "manage.py", "bus_consumer_alive", "--max-age", "90"]
      interval: 30s
      timeout: 10s
      retries: 3
```

### Added — liveness metrics and the alert nobody had

`stapel_bus_consumer_assignment_size` and
`stapel_bus_consumer_seconds_since_last_poll` (gauges, labelled by `group`)
and `stapel_bus_consumer_stall_exits_total` (counter), on the exporter that
already carries `bus_dlq_total`, and declared at startup so an alert has a
subject before anything goes wrong. The rule worth alerting on is
`stapel_bus_consumer_assignment_size == 0 for 2m`; MODULE.md carries the
rule file.

### Added — settings

- `STAPEL_BUS_CONSUMER_STALL_SECONDS` (env, then Django setting; default
  `120`, `0` disables the exit entirely).
- `STAPEL_BUS_CONSUMER_HEARTBEAT_PATH` (default
  `/tmp/stapel-bus-consumer-alive`). The old `KAFKA_CONSUMER_HEARTBEAT` is
  still honoured, so a deployment already pointing a probe at that file keeps
  working. `KAFKA_CONSUMER_HEARTBEAT_STALENESS_S` and
  `KAFKA_CONSUMER_WATCHDOG_INTERVAL_S` are gone with the watchdog thread.

### Verdict — the NATS backend gets the heartbeat, not the exit

Read rather than assumed: a JetStream pull consumer *asks* for messages over
a connection it owns, so a broken connection surfaces as an exception from
`fetch` instead of as silence; nats-py reconnects indefinitely and now
announces both halves in the log (`disconnected_cb`/`reconnected_cb`); and a
durable that vanished server-side raises out of the loop, ending the process
non-zero already. There is no equivalent "member of nothing while looking
busy" state for a stall exit to fix, so `NatsJetStreamBus` takes the
heartbeat (touched only while connected) and the gauges, with its stall
window at `0`.

### Fixed — a retry test that hoped instead of asking

`test_retry_is_held_for_the_backoff_and_not_hammered` asserted `not_before >
now` against a full-jitter draw uniform over `[0, 60)`: an occasional draw of
almost zero failed a ladder that was working perfectly. `retry_delay` now
takes a `jitter=` source (defaulting to the new `full_jitter`), and the test
injects a deterministic one.

## [0.86.1] — 2026-09-19

Patch: CI tested a copy of the repository, not the repository. Same contents
as 0.86.0, which never published — its tag is gated on a CI run that cannot
go green, because the fix below is not in it.

### Fixed — the matrix jobs installed a second, non-editable copy

`Install test dependencies` ran `pip install ".[dev]" …` without `-e`, which
put a non-editable `stapel_core` into site-packages on top of the editable
install from the step before it. Every matrix job's suite then imported THAT
copy: a run reporting on a snapshot of the tree rather than the tree, and a
green one would have meant nothing about the checkout. It went unseen because
the two were byte-identical in practice — until stapel-tools 0.68.0 shipped
the freshness gate that asserts the package under test imports from inside the
repository, and the next CI run refused, correctly. Both workflows now install
editable. The `concurrency` job already did, and was the one job that passed.

## [0.86.0] — 2026-09-19 (tagged, never published)

Minor: the bus learns to be asked "is it actually out?", the outbox stops
answering that question for it, and the emit guard becomes a gate that can
fire under tests.

### Fixed — the outbox marked a row sent before any broker had seen it

`relay._deliver_row` set `dispatched_at` on the return of `deliver()`. For an
asynchronous producer that return means nothing: `KafkaBus.publish` calls
`producer.produce(...)` and `poll(0)` and comes straight back, with the
message in a process-local queue that a background thread will deliver. The
row then says *sent*, so no later sweep will ever touch it — and a process
that exits before the queue drains takes the message with it. librdkafka
narrates the loss on the way out, which is how it was seen on a client host:

    Producer terminating with 1 message (464 bytes) still in queue

A management command that emits after a commit and returns is the whole
reproduction. The message was LOST, not delayed — the retrying relay cannot
help a row that was marked delivered.

`dispatched_at` now means the transport CONFIRMED the message: the publish
and the mark are separate steps with `bus.flush()` between them, and anything
unconfirmed stays unsent for the relay to send again (at-least-once, as
everywhere else in that file). The relay sweep flushes once per batch rather
than once per row, so its throughput is unchanged.

### Added — `flush()` on the bus, and an `atexit` that calls it

- `BusBackend.flush(timeout) -> int` waits for the transport's delivery
  reports and returns how many messages are still undelivered. The default
  implementation returns `0` — correct for every backend whose `publish()`
  already returns on the broker's acknowledgement (memory, Redis Streams'
  XADD, NATS JetStream's awaited PubAck; the NATS override round-trips the
  connection anyway so a broken one surfaces where it was asked about).
  `KafkaBus` forwards to `Producer.flush(timeout)`, `RoutingBus` sums over
  the backends the process actually opened.
- `stapel_core.bus.flush(timeout=None)` is the process-wide form. It never
  creates a backend, and logs a WARNING naming the count of what stayed
  behind. `STAPEL_BUS_FLUSH_TIMEOUT` (env, then Django setting, default 5s)
  bounds the wait.
- The first `get_bus()` in a process registers an `atexit` hook that flushes,
  so no library author has to remember. `atexit` rather than a wrapper around
  `BaseCommand.execute`: the process that loses the message is also a celery
  task process — which never passes through `BaseCommand.execute` for the
  code that publishes, since the task runs in a pool process long after the
  worker command started — a `django.setup()` script, a one-shot container
  entrypoint and a recycled gunicorn worker. One hook covers all of them,
  registered from the place that knows a producer now exists, and it never
  raises on the way out.

### Added — `stapel_core.testing`'s emit gate, and the depth it measures

`STAPEL_COMM["EMIT_OUTSIDE_ATOMIC"] = "error"` was how a library was supposed
to gate in CI on "emit() outside transaction.atomic()". It could never fire
there. The switch only runs with the outbox on, and pytest-django wraps every
database test in a transaction — so `connection.in_atomic_block`, the
guard's question, is True from the first line of every test body. A gate that
cannot start: green in every suite that set it, proving nothing about any of
them. (A consumer library noticed and re-implemented depth tracking in its own
conftest; that is what moves here.)

- `stapel_core.comm.atomic` measures atomic DEPTH (`connection.atomic_blocks`,
  with a savepoint-based fallback) and, when a baseline is armed, answers
  "did the caller open a block of its own" instead of "is a transaction
  open". Nothing is armed in production, where the answer is unchanged.
- `stapel_core.testing.emit_outside_atomic_gate` is an autouse fixture: it
  records the depth each test starts at (after pytest-django's own db
  fixture, or the baseline would be 0 and the gate inert again), and an
  `emit()` at that depth raises `EmitOutsideAtomicError` whatever production
  is configured for. Importing it into a conftest is the whole installation.
  `emit_outside_atomic_allowed` opts a single test back out.
- Live in core's own suite, with `tests/test_emit_atomic_gate.py` as its
  self-test: an emit at baseline depth must raise, and the inert behaviour it
  replaces is pinned beside it. It found three tests in core — the ones
  exercising the production `warn`/`allow`/`on_commit` paths of the guard —
  which now take the opt-out fixture and say why.

## [0.85.1] — 2026-09-18

Patch: the provider bridge yields to a library that already answers for
itself, and a receipt cannot be written twice in one delivery.

### Fixed — one erasure, two receipts, for eight libraries

0.83.0's bridge answers `gdpr.erasure.requested` for every provider in
`gdpr_registry` that has not called `register_gdpr_owner`. That test is too
narrow. `register_gdpr_owner` is not the only way a library answers: eight
libraries on this path register a `GDPRProvider` from `AppConfig.ready()` AND
hand-write the sixty lines of the protocol with
`@on_action("gdpr.erasure.requested")`. They never call `register_gdpr_owner`,
so the bridge read them as unanswered and answered beside them — one erasure,
two receipts per part, from 0.83.0 onward. Every deployment on 0.83.0, 0.83.1,
0.83.2, 0.84.0 or 0.85.0 that installs such a library has been double-
receipting since it was deployed.

A receipt asserts that a deletion happened. Two of them for one part assert it
happened twice, and no reader of the audit trail can tell which is the record.

The bridge now asks "is anything in this process already answering for it",
not "did this section call `register_gdpr_owner`". A hand-written handler
carries no section name, so the link is the one it does carry unambiguously:
the installed app that defines it, against the installed app that defines the
provider's class — the attribution `comm.lifecycle_checks` already used,
extracted to `stapel_core.comm.attribution`. Same app, same library: the
bridge stands down, per action, so a library that hand-wrote one of the two
handlers still gets the other bridged. Handlers core built itself are excluded
by their `stapel_gdpr_owner` stamp, so an owner registered by name cannot
stand the bridge down for an unrelated section.

### Added — `gdpr.W012`, bridged and hand-handled at the same time

Warning, never an Error: the bridge yields, so the deployment is correct and
refusing a boot over a library merely carrying its own copy would be a second
outage for a fixed defect. The message names the section, the app and the
module of the hand-written handler, and asks for the one-line migration to
`register_gdpr_owner`. The reason to take it is that the bridge's answer is
per app, not per section: an app with a second provider would stand the bridge
down for that one too.

### Added — one fan-out states a fact once

`stapel_core.comm.delivery_scope` — the wall behind the fix. Core's receipt
writer now refuses a second `gdpr.section.erased` for the same (request,
owner, subject) within one delivery and logs a warning naming the receipt id,
so a future third answerer cannot double a receipt either.

The window is one delivery, not the process and not the correlation id.
Delivery is at-least-once: a REDELIVERY is a separate fan-out and must be free
to receipt again — with the same deterministic id — because the orchestrator
may never have received the first. Suppressing that would trade a duplicate
for a receipt nobody ever sees.

## [0.85.0] — 2026-09-18

Minor: a route that was served but undocumented becomes part of the contract,
and the class of defect gets a check.

### Fixed — `jwt/status/` was invisible to every schema generated from it

`JWTStatusView` was a plain Django `View`. drf-spectacular describes DRF
views, so it emitted nothing for this one: a consuming module mounts the route
at `…/api/v1/jwt/status/`, the admin session-timeout widget polls it on every
open admin tab, and the consumer's `docs/schema.json` had no entry for it.
Every client generated from that document was generated without it, and the
contract gate was green — a gate cannot notice the absence of something it was
never told about.

The view is an `APIView` now, with an `@extend_schema` response serializer, so
the route appears wherever the schema is emitted. Nothing on the wire moved:
the handlers still return the same `JsonResponse` bodies with the same keys
and the same status codes for the anonymous, expired and valid cases. Three
declarations keep it that way, and each is load-bearing:

- `authentication_classes = []` — the deployment's default is usually
  `JWTCookieAuthentication`, which CREATES the local user row for a token it
  has not seen. This endpoint is the read-only sibling that audit AUTH-02
  spared *because* it mints nothing; inheriting the default authenticator
  would have handed it a side effect it never had.
- `perform_authentication()` overridden to do nothing — DRF resolves
  `request.user` eagerly, and with no authenticator that resolution writes
  `AnonymousUser` back onto the underlying Django request. The endpoint would
  then report "not authenticated" for every caller: its whole answer,
  inverted. Caught by the behavioural pins, not by review.
- `permission_classes = [AllowAny]`, `throttle_classes = []` — a plain `View`
  had neither gate nor throttle, and a service whose DRF default is
  `IsAuthenticated` would otherwise answer "am I logged in?" with 401 for
  exactly the caller who needs to ask.

### Added — the contract checks (`stapel_contract`), so the next one is named

`stapel_core.contract.W001`: a route whose mounted path carries the §37 `api`
segment, whose view is not a DRF view, and which declares no exemption. That
route cannot appear in `docs/schema.json`, and nothing else in the fleet says
so. `W002` reports a `stapel_contract_exempt` value that is not an exemption —
a typo must not read as a declaration.

The waiver keeps the check alive: a stream, a download or a foreign webhook
envelope is legitimately a plain view, and says so with
`stapel_contract_exempt = "<why>"` (or `True`). Both answers are green; only
silence is a finding. W-level throughout — the route is usually mounted from
an installed wheel, and an Error there blocks a deploy over a file the reader
cannot edit, which is how a whole tag ends up in `SILENCED_SYSTEM_CHECKS`.

Built on the shared surface survey (`django/urlsurvey.py`), like the §37 mount
containment and adoption checks before it.

The fleet sweep this check codifies found six routes: the five this library
mounts itself — `api/health/`, `api/health/ready/`, `api/health/live/`,
`api/metrics/`, `api/version/`, served by nearly every service through
`get_health_urls()` — and one in a product outside this repository. The five
are plain views on purpose (an orchestrator probe, a Prometheus text
exposition, a build-identity probe; none of them an operation a generated
client calls) and now say so through the new `contract_exempt()` decorator.
Had they stayed silent, the check would have arrived with a five-finding flood
in every service and been muted on its first day.

### Fixed — the test harness baked DRF's own schema class into every view

`stapel_core.testing` left `DEFAULT_SCHEMA_CLASS` unset. drf-spectacular
resolves the base schema class when `@extend_schema` is *applied* — at import
time — so every decorated view in every library testing against this harness
inherited DRF's `AutoSchema` instead of the one `stapel_core.django.settings`
configures, and a schema assertion tested a class no service runs. The harness
now carries the deployment default.

## [0.84.0] — 2026-09-18

Minor: the loser of a first-contact race keeps its own claims, and a
collision this seam cannot resolve is named instead of guessed at.

### Fixed — the mirrored user row dropped the claims of the racing request

Consumer mode materialises the local `users` row the first time an account
presents a token here. Two of those first contacts race constantly: a fleet
runs several services against one identity, a page fires two requests in a
tick, a bus consumer bootstraps a workspace while the browser is still
loading. Both readers see `DoesNotExist`, both INSERT, and one loses on
`users_pkey`.

0.60.1 made losing survivable — the loser re-reads the winner's row instead
of running the destructive re-key path on it. It was still lossy: the row
came back UNTOUCHED, so everything the losing request's token asserted — a
changed email, `is_staff`, `staff_roles` — was dropped for that whole
request. The event path makes that worse rather than better:
`ensure_shadow_user` deliberately carries no privileges (an event is not a
token), so when the event wins the race, a staff member's first authenticated
request landed on a row mirrored without their privileges and returned it as
is.

Measured on a client fleet's production database: 48 lost INSERTs between
2026-09-13 and 2026-09-17, ~10/day, climbing with signups, and unchanged by a
full redeploy.

The loser now collapses into the ordinary second-request case: it re-reads
the winner's row and replays its own validated claims onto it, through the
same writer the "row was already there" path uses — `_sync_user_from_jwt`,
extracted here so the two cannot drift. One re-read, no loop, no second
INSERT.

### Fixed — an unresolvable constraint is `ShadowUserConflict`, not a shrug

When the INSERT collides, the row is still absent afterwards AND nothing
matches the token's phone, email or username, the constraint that fired is
one this seam cannot reason about. It used to re-raise the bare
`IntegrityError`, which the caller above logged as a generic creation
failure. It is now `stapel_core.django.jwt.utils.ShadowUserConflict` —
logged with the colliding id and the constraint text, and a subclass of
`IntegrityError` so existing handlers, retries and DLQ policies are
unaffected. The point is that a unique-email collision can no longer be read
as "somebody already mirrored this user".

### Added — the test harness can point at a real database

`stapel_core.testing.configure_django` now honours
`STAPEL_TEST_DATABASE_URL` and configures Postgres when it is set. SQLite
`:memory:` gives every connection its own database, so two writers never
meet and a concurrency defect cannot be reproduced at all — the fix above
would have been untestable where it actually happens. The new CI job
`concurrency` runs the first-contact suite against `postgres:16` with two
threads on two connections, and the suite asserts the variable was honoured
so the job cannot go green by quietly falling back to SQLite.

## [0.83.2] — 2026-09-18

Patch: the admin session-timeout widget polls a path that still exists.

### Fixed — `jwt_session.js` 404-looped forever on a retired pre-v1 endpoint

The admin session-timeout widget (`static/admin/js/jwt_session.js`, loaded
on every admin page via `base_site.html`) hardcoded the pre-v1 literals
`/auth/api/jwt/status/` and `/auth/api/jwt/refresh/`. A fleet host retired
that whole unversioned mount (its refresh half had no tracked-session
requirement), and one open admin tab polled the now-404 status path every
30s with no backoff — 804 hits in a week, log audit 2026-09-18.

Both constants now point at the v1 canon: `/auth/api/v1/jwt/status/`
(restored read-only in `stapel-auth>=0.42.0`'s `get_jwt_status_urls`) and
the pre-existing `/auth/api/v1/token/refresh/`. Independently, a 404 is a
permanent answer — the widget now stops polling after 3 consecutive 404s
from the status endpoint instead of retrying forever.

No dependency floor change here — `stapel-core` does not depend on
`stapel-auth`. A host needs `stapel-auth>=0.42.0` (which ships
`get_jwt_status_urls`) for the new path to actually resolve; against an
older `stapel-auth` the widget still degrades safely — it just stops
polling after 3 consecutive 404s instead of retrying forever.

## [0.83.1] — 2026-09-17

Patch: the storage gate's own probe was failing correct deployments.

### Fixed — `stapel_core.storage.E001` raised by a name collision, not by a permission

`probe_root` named its probe file `.stapel-writable-<pid>` and created it with
`O_CREAT|O_EXCL`. Container pids are small and start again from 1 in every
container, and a service family shares one volume subtree — so two containers
probing one directory computed the SAME name, one lost the exclusive create,
and `EEXIST` was reported as "not writable".

Live on a client fleet, 2026-09-17, on a deployment with nothing wrong
with it:

```
stapel_core.storage.E001: MEDIA_ROOT: '/app/media' is not writable by
uid 10001:10001: File exists (errno 17). The directory is owned by
10001:10001, mode 0755.
```

One sentence says the tree is unwritable and the next says it is owned by that
very uid, mode 755. The container refused to serve, and uid 10001 writes
there by hand without complaint.

This is worse than a missed defect. `stapel_storage` is on `BOOT_GATE_TAGS`,
so the finding refuses the start — a gate that fails a correct deployment is
how a gate gets set to `off` fleet-wide, and then the real unwritable volume
it was built for goes back to being invisible.

The same name had a second failure mode nobody had hit yet: a prober killed
between the create and the unlink leaves that exact file behind for ever, and
from then on every container that draws that pid reports the root unwritable.

Two changes, and the second is the one that matters:

* The probe name is `.stapel-writable-<pid>-<uuid4>`. The pid stays only
  because it says which process left a stray probe behind; the uuid is what
  makes the name unique.
* `EEXIST` is never a writability verdict, under any name. `O_EXCL` reports it
  on the NAME, before the kernel has looked at the directory's write bit at
  all, so a lost race retries under a fresh name (`_PROBE_ATTEMPTS`) and a
  run that somehow loses every attempt reports nothing rather than guessing.
  A file this process did not create is never stat'ed, unlinked or mentioned —
  it may be an open probe belonging to a live sibling.

No API change. `MEDIA_ROOT`/`STATIC_ROOT`/`LOGGING`/`STAPEL_STORAGE_ROOTS`
roots, the E001/E002/E003/W001 ids and the gate modes are all as they were.

## [0.83.0] — 2026-09-17

Minor: a registered `GDPRProvider` answers an erasure by being registered, and
a section nothing can answer for is an Error at boot.

### Fixed — four declared data owners that could never receipt

A classified fleet's `svc-classified-core` installs stapel-listings,
stapel-reviews and stapel-moderation. All three register a `GDPRProvider` in
`gdpr_registry` from `AppConfig.ready()`; the host declares all three in
`STAPEL_GDPR["DATA_OWNERS"]`. Every visible part looked wired, and none of them
could answer an erasure.

`gdpr_registry` is the MONOLITH path — stapel-gdpr's orchestrator walks
`gdpr_registry.providers` in its own process. In a split fleet the provider
sits in a peer, reachable only over `gdpr.erasure.requested`, which needed a
second, separate `register_gdpr_owner` each library had to remember.
stapel-agent remembers, which is why `agent` answered and the other three did
not.

Measured live on 2026-09-17, on erasure request **id 1** — the first ever run
on a fleet with real users. Ten declared owners, six that could answer, four
`ErasurePart` rows stuck `pending` with `completeness_waived=False`, so the
request can never reach `deleted`. Nobody had found out, because finding out
requires running an erasure.

`stapel_core.gdpr.provider_bridge` now answers for every registered provider
that has no owner of its own. A library that wires itself explicitly still
wins, unchanged.

The bridge resolves at DISPATCH, not at `ready()`. `AppConfig.ready()` runs in
`INSTALLED_APPS` order, so an eager bridge would race any library that wires
itself and `register_gdpr_owner` raises `one name is one owner` — which app
won, and whether the process booted, would depend on a list's order. It builds
the handlers `register_gdpr_owner` would have built, so there is no second copy
of the protocol.

The provider interface is keyed by a user and nothing else, so the bridge
claims `account` and only `account`; a probe answered with a type it cannot
erase is the lie one level up. It runs `anonymize` then `delete`, the
orchestrator's own order, so a section behaves the same in a peer as in the
monolith.

### Added — `gdpr.E011`, a declared owner with no reachable answerer

Error, at boot, naming the stranded sections. This gap was found by running an
erasure, which is the worst way to find it: the next person to learn would have
been a subject exercising their right to erasure.

## [0.82.2] — 2026-09-17

Patch: ship the generated docs 0.82.0 and 0.82.1 left stale.

Both releases ran `make contract` and then staged only `docs/capabilities.json`
by pathspec, so `docs/llms.txt` and `README.md` kept the old version stamp and
CI refused both tags on drift. No code change; 0.82.1's content is what lands.

## [0.82.1] — 2026-09-17

Patch: E010 divergence is the validating shape, not the prose.

0.82.0 compared parsed JSON, which called all eight vendored copies divergent
and would have refused eight boots. Six of them differ from core's only in
`description` text and key order: they accept and refuse exactly what core's
schema does. A docstring is not a contract.

Annotation keywords (`description`, `title`, `$comment`, `examples`, `default`,
`$id`) are now stripped before comparison, recursively, and keys compare
order-insensitively.

Measured against the eight copies on the path, this moves six to W010 and
leaves the two that bite at E010:

    E010  stapel_notifications  gdpr.section.erased
    E010  stapel_profiles       gdpr.section.erased

Both pin `owner` to a `const` — `{"const": "profile"}`, `{"const":
"notifications"}` — and require four fields core leaves optional. A service
loading either copy rejects a receipt whose owner is anything else, including
`identity_mirror:<service>`. That is the refusal-inside-the-erasure's-own-
transaction at the top of `comm/schema_ownership.py`, still live, and it is
why a mirror drill sees one service answer and another roll back.

## [0.82.0] — 2026-09-17

Minor: `comm.E010` splits by severity, because as an Error it took a fleet
down for a file that could not misbehave.

### Fixed — a gate that refused the boot over a harmless copy

0.81.0 shipped E010 at Error level while eight of our own libraries still
vendored core's two gdpr schemas. The first deploy that carried it put a
fleet's cdn family into `Restarting`: `stapel_cdn` shipped a copy of
`gdpr.owner.alive.json` that was byte-identical to core's, had therefore never
refused a payload, and could not.

A check whose finding is "this file is currently correct" must not be the
reason a service stops serving. The level now follows the damage:

- **E010** — the copy DIFFERS from the owner's schema, or will not parse. This
  is the original failure: a contract that rejects the owner's own receipt and
  rolls a compliance action back while every receipt reports success. Refusing
  the boot is right.
- **W010** — the copy is semantically identical. Reported on every boot and
  still to be deleted, because identical copies are how divergent ones start,
  but it is not a reason to stop serving.

Comparison is on parsed JSON, so a reflowed copy is not divergence. An
unreadable copy counts as divergent: a contract we cannot read is not one we
can call harmless.

`foreign_schema_copies()` now yields `(action, package, owner, divergent)`;
`check_schema_ownership()` takes `search_roots=` so the severity is testable
without touching `sys.path`.

### Still to delete

Eight source repos carry a copy today — analytics, auth, billing, calendar,
cdn, notifications, profiles, video. Each is a W010 until it is removed.

## [0.81.0] — 2026-09-17

Minor: the identity-mirror owner name changes shape, and a new Error-level
check will fail a service that ships somebody else's schema.

### Fixed — one owner name for N services hid one service's failure

The mirror registered under a single flat `identity_mirror`. One name means
one `ErasurePart` and one receipt, so whichever service answered first marked
it done and the orchestrator stopped waiting — and a second service that
FAILED was invisible behind the first's success.

Measured on a live fleet, 2026-09-16: two services mirrored one subject, one
anonymised it and one rolled back, the receipt said done, and the address
survived. That is the defect this module was written to close, reproduced one
level down. It works only while everything succeeds, which is the state a
protocol is not needed for.

The name is now `identity_mirror:<service>`, from `STAPEL_SERVICE_NAME` (then
`SERVICE_NAME`, then the user model's app label). A service with no name is a
boot error rather than a guess — guessing is what puts two services under one
name. A deployment lists one entry per mirroring service in
`STAPEL_GDPR["DATA_OWNERS"]`, which is the inventory finally naming what is
there.

### Fixed — core ships the schemas for the facts core emits

`gdpr.section.erased` and `gdpr.owner.alive` are emitted by
`stapel_core.gdpr.owners`, and core shipped no schema for either. Three
consuming libraries each shipped their own copy. Two carried the current
eight-property shape; one carried a five-property version with
`additionalProperties: false`.

Whichever copy a service loaded became that service's contract, so in the
service holding the stale one core's receipt was refused for an unexpected
`receipt_id` — inside the erasure's own transaction, which is what makes "a
rolled-back erasure never produces a receipt" true. The erasure rolled back.
The mirror logged that it had anonymised, and the anonymisation was undone.

### Added — `stapel_core.comm.E010`, so the class cannot recur

A package that ships `schemas/emits/<action>.json` for a fact another package
emits now fails `manage.py check`, naming both packages and the fact. Deleting
one stale copy fixes one day; this stops the next library vendoring somebody
else's truth. Identical copies are reported too, deliberately — identical is
how divergent starts, and removing one costs a deleted file.

This was the third time in one night that a local copy of another module's
truth produced a confident wrong answer, and the most damaging: the other two
were wrong in public, while this silently reversed a compliance action.

## [0.80.2] — 2026-09-17

### Fixed — the mirror sweep reported work it had not done

`gdpr_sweep_identity_mirror` decided what was outstanding by testing whether a
row's identity fields were empty. After an anonymisation they are not empty —
they hold the tombstone — so every already-swept row counted as outstanding
again, and a second run would have reported anonymising rows that
`erase_subject` correctly left alone.

Caught by running the sweep twice on a live fleet. It is the same root cause
as the guard in `erase_subject` (0.79.0), inherited by the command that calls
it: idempotency has to RECOGNISE the tombstone rather than test for emptiness.
`is_tombstoned` is now the test in both places.

A command that reports work it did not do is worse than one that refuses: the
number is what somebody signs a compliance sweep off against.

## [0.80.1] — 2026-09-17

### Fixed — the identity mirror knew deletion and not merge

0.79.0 registered the mirror as a GDPR data owner, and `register_gdpr_owner`
subscribes the legacy `user.deleted` account signal by default. That left core
handling deletion and not merge, which `stapel_core.lifecycle.E001` refuses —
for a reason worth quoting: *a merge re-parents rows to the surviving account;
an app that only knows deletion strands them.* The check caught this module
the day it shipped, in the generated-project boot smoke rather than in the
module's own suite.

A merge means something narrower for a mirror than for a module with its own
tables. There is exactly one row per identity, keyed by user id, and after a
merge `from_user_id` names an account that exists nowhere — while rows in
other modules are re-parented to `into_user_id` by their own handlers, keyed
off the event rather than off this row. So there is nothing to re-parent, and
deleting would be wrong: other tables may still reference the losing id.

The losing row is anonymised instead — the same treatment an erasure gives it,
for the same reason. It keeps the key other rows point at and stops carrying a
person. Idempotent: a redelivered merge finds a tombstone and does nothing.

## [0.80.0] — 2026-09-17

### Fixed — the admin's cross-service picker is installed, not configured

The switcher in the admin header has been built, lost, rebuilt and lost again
on live fleets since May. Every disappearance looked like a different bug and
every one of them had the same cause: **the picker depended on a per-service
settings line that nobody re-checked, and no test ever asserted that it
rendered.** Two outages, measured:

* **2026-07-06 → 2026-09-02, all eight a client fleet services.** The service list
  moved out of the library into the `STAPEL_SERVICES` deploy-config. The
  deployment predated the generators that seed it, so every admin fell into
  the monolith fallback and listed only itself. `stapel_core.nav.E004`
  (0.55.0) closed that half.
* **2026-07-05 → today, a client fleet's auth service.** It hand-wrote its own
  `TEMPLATES` block instead of calling `get_common_templates()`, naming the
  library's template directory by its literal container path,
  `/app/stapel_core/django/templates` — correct only while stapel-core was
  bind-mounted there. The commit that turned stapel-core into a PyPI wheel
  deleted the bind mount and left the string. Django does not complain about
  a `DIRS` entry that does not exist.

The second one is worth stating precisely, because the obvious reading is
wrong. It is tempting to say `APP_DIRS: True` was on, so the template still
resolved from site-packages. **It did not.** `APP_DIRS` searches app template
directories in `INSTALLED_APPS` order, `django.contrib.admin` ships its own
`admin/base_site.html`, and it is listed ahead of `stapel_core.django` in
every Stapel settings module. Core's copy is *always* shadowed under
`APP_DIRS` alone. The picker has only ever rendered because some `DIRS` entry
pointed at core's template directory. Verified on a live stand: the auth service
resolved `admin/base_site.html` to Django's stock template while
a sibling one `get_common_templates()` call away resolved core's.
Two and a half months, in the one service the centralised admin login lands
on, with a correct `STAPEL_SERVICES` in its environment the whole time.

So the dependency is gone:

- **`stapel_core.django.admin.install`** (new) appends core's template
  directory and the nav context processor to every Django template engine at
  `ready()`. A service gets the picker by installing stapel-core and nothing
  else — no template, no settings line, no opt-in — and a hand-written
  `TEMPLATES` block is repaired in place without touching the service. Core's
  directory is *appended*, so a project that deliberately ships its own
  `admin/base_site.html` still wins. (The `ready()` wiring itself landed a
  commit early, in 0.79.0.)
- **`stapel_core.nav.E005` / `E006`** say so out loud when a project defeats
  the installer anyway — by pinning its own `OPTIONS["loaders"]` (which
  bypasses `DIRS` entirely) or by rebuilding `TEMPLATES` after apps are
  ready. E005 fires when `admin/base_site.html` resolves to neither core's
  copy nor one the project ships; E006 when the context processor is missing.
- **`tests/test_admin_picker.py`** is the gate whose absence let this run for
  months. It renders the real admin through the real client and reads the
  real HTML, under a `TEMPLATES` block that mentions stapel-core nowhere —
  `DIRS: []`, `APP_DIRS: True` — for a monolith and for a split deployment,
  plus that dead-`DIRS`-entry shape as its own case. Six of its
  eleven tests fail with the installer disabled.

### Changed — a missing entry is never silence

- `build_services()` renders the **topology**, not just the registry: every
  service `STAPEL_SERVICES` declares, plus every sibling the deployment's own
  mount registry claims exists and the registry forgot. The second group
  renders present-but-flagged (`declared: False`, a `not in registry` badge,
  a `title` naming E004) rather than not rendering. A silently missing entry
  is indistinguishable from this whole bug. No network call is made —
  "reachable" here means the deployment says the service is there, which is
  the only question a template render may honestly ask.
- The **"All Services" section no longer collapses below two entries**, so a
  monolith lists itself. The collapse made "this deployment has one service"
  and "the service registry was lost again" look identical on screen.

## [0.79.0] — 2026-09-17

### Added — core answers for the identity mirror, because core creates it

A service that consumes an external identity keeps a local ``users.User`` row
per person it has ever seen — created by this library from a JWT
(``JWT_CREATE_USERS_FROM_TOKEN``) and from the ``user.created`` projection.
That row carries email and username, and **no module claimed it**, because it
is not any module's data.

So an account erasure collected a complete receipt set while the address
survived. Measured end to end on a live fleet, 2026-09-16, on a purpose-built
subject: nine owners asked, nine answered, every receipt inside 0.73s, request
``deleted``, ``completeness_waived=False`` — and one store still held
``gdpr-drill@stapel.test`` with ``is_active=True``. Every owner was telling the
truth about its own data. Roughly 880 such rows existed across that fleet,
claimed by nobody.

``stapel_core.gdpr.identity`` registers as the ``identity_mirror`` data owner,
automatically, wherever ``JWT_CREATE_USERS_FROM_TOKEN`` is on — so a service
inherits the obligation by MIRRORING users rather than by remembering to
declare an owner. It is a no-op in the identity owner, where that setting is
off and stapel-gdpr's ``erase_identity`` is already the single writer of the
primary row.

It anonymises rather than deletes, because other tables reference these rows by
id, and it uses the field list and tombstone shape stapel-gdpr uses — it is
written to be the single implementation both call, and stapel-gdpr delegates to
it from the release that depends on this one.

Idempotency is decided by RECOGNISING the tombstone, not by checking whether
the fields are empty: after an anonymisation they are not empty, they hold the
tombstone. A first cut tested emptiness, and a redelivery minted a second
tombstone for one person — the history-splitting failure the guard existed to
prevent, caught by its own test.

A silent no-op raises instead of receipting. An anonymiser that quietly does
nothing while the protocol reports success is the exact defect this closes.

### Added — ``manage.py gdpr_sweep_identity_mirror``

The provider closes the future; anyone erased BEFORE it shipped got a complete
receipt set with their email still in every mirror, and the orchestrator will
not ask again. The sweep takes the already-erased ids
(``--user-ids-file``, ``-`` for stdin), is dry-runnable, and goes through the
same owner callable so a sweep and a live erasure cannot leave rows in
different states.

It REFUSES to run where this process is not a mirror — there the local user
table is the authoritative identity, and anonymising it from a list would erase
accounts nobody asked about. That refusal is the safety property: the command
cannot be pointed at the identity owner by mistake.

## [0.78.0] — 2026-09-17

### Changed — `grant_credits` is no longer operator-only by default

0.76.0 seeded `OPERATOR_ONLY_PERMISSIONS` with `grant_credits`. The product
owner overruled it within hours, and correctly: in his deployment staff means
QA or above, a staff member should simply be able to get credits, and a
per-operator step is one more thing to remember on top of an ask he had
already made twice. The security instinct was answering a question nobody had
asked, and it made the affordance harder rather than safer.

The list is empty by default now. The MECHANISM stays, because the shape it
encodes is real — the Staff group is every staff member, so a genuinely
destructive permission must not be grantable through one — it is simply not
what "may top up a wallet" is. Register the permissions that are, at their
definition site.


## [0.77.0] — 2026-09-17

### Fixed — the export side is guarded too, so the loop cannot be closed the wrong way round

0.76.0 made the importer refuse a group fixture naming a permission that ACTS.
It guarded the read and left the write open, which is the whole mechanism
defeated by the one path nobody checked: a superuser adds `grant_credits` to
the Staff group by hand, `staff_group export` dutifully writes it into the
fixture, and the next `import` accepts it — because by then it *is* the
fixture. Hand-made mistake, laundered into canon, one release later.

`export_staff_group_fixture` now refuses the same way, and its message blames
the GROUP rather than the file: the fixture is not wrong yet, the group is,
and the fix is to take the permission off the group and grant it to the
operator who needs it. Nothing is written when it refuses — a half-written
fixture is still a fixture. It also returns `{"path", "permissions"}` instead
of `None`, so a caller can assert what it wrote.


## [0.76.0] — 2026-09-17

### Added — a group fixture may not carry a permission that ACTS

`_ensure_user_in_staff_group` enrols every mirrored non-superuser `is_staff`
account into the Staff group on **every** JWT request. So the Staff group is
not a subset of staff — it *is* staff, and a permission placed in a group
fixture is held by all of them.

That is not obvious, and it cost a fleet on 2026-09-17. It had just built a
deliberate split between "may look at wallets" and "may grant credits", put
the new `grant_credits` into its Staff group fixture, and thereby handed the
money to precisely the people the split existed to separate from it. Review
did not catch it. It was caught by watching a view-only operator grant credits
on a live stand.

So the rule is now a mechanism:

> The group carries a **baseline of visibility**. Anything that **acts** —
> grants money, mutates state, triggers a job — is granted **per operator**
> and must never appear in a group fixture.

A permission is declared operator-only at its definition site, by the library
whose model introduces it, via `register_operator_only_permission()`;
`OPERATOR_ONLY_PERMISSIONS` seeds with `grant_credits`, the codename that
named the rule. `setup_staff_group_from_fixture` then refuses such a fixture,
naming the permission and saying why, and `staff_group import` turns that into
a `CommandError` so a bootstrap `require` aborts the boot rather than starting
half-applied. There is no escape hatch, on purpose: a deployment that wants a
person to hold it grants it to that person.

### Fixed — importing a fixture is a MIRROR, not a top-up

`setup_staff_group_from_fixture` only ever ADDED. A fixture could widen a
group and never narrow one, so the only reachable direction was the unsafe
one, and de-granting required knowing to call `permissions.set()` by hand.
This was discovered the way such things are: a corrected fixture was
re-imported with `--force`, corrected nothing, and reported success.

The fixture is the truth now — what is not in it is removed — and the call
returns `{group, added, removed, missing}` so the command can say what went.
`missing` is new too: a fixture naming a permission this service does not have
(a renamed or removed model) used to be logged and forgotten, which is how a
fixture rots unnoticed.


## [0.75.0] — 2026-09-17

### Fixed — a keyset anchor declared `string` while sending an integer

`AnchorPagination.get_paginated_response_schema` hardcoded
`next_anchor`/`prev_anchor` as `{"type": "string", "nullable": true}`. The wire
sends the **raw value of `anchor_field`**, stringified only when it carries
`.isoformat()` — so a datetime anchor really is a string and an integer anchor
really is an integer.

Two libraries found that independently in one sweep, both on a sequence
column: `stapel-recordings`' transcript page (`sequence_num`) and
`stapel-chat`'s message history (`seq`). Both send `"next_anchor": 3` against a
declared string. **Each library's other paginators anchor on datetimes**, where
the claim is true — which is exactly why the one integer anchor went unnoticed
in both, and why this had to be fixed here rather than twice downstream.

The anchor is now declared as **either a string or an integer** by default,
with a description saying which you get and why. A paginator that knows its
anchor narrows the claim by setting `anchor_type = "string"` or `"integer"`.

**Correctness is what you get for free; precision is what you opt into.** The
reverse of that is how this defect and the two before it in this release train
came to exist — `data_json`'s missing `many=True` (0.71.0) and `_infer_type`'s
unread `field.null` (0.74.0) were both cases where the default was confidently
wrong and only a consumer who thought about it got the truth.

Consuming libraries pick this up when their core pin moves and `make contract`
is re-run; both wire tests record their findings as strict xfails that fail
loudly the moment the claim becomes true.


## [0.74.0] — 2026-09-17

### Fixed — a presenter's `null=True` column no longer declares itself non-nullable

`presenters._infer_type` mapped a Django field class through `_TYPE_MAP` and
**never read `field.null`**, so a presenter naming a nullable column in
`fields = (…)` inferred the bare type. The emitted contract then declared a
required non-nullable value for a column the database is free to leave empty —
and **every presenter in the estate naming such a column carried the same
claim**.

Found twice, independently, by contract wire tests in the same sweep:

- `stapel-webhooks` — `DeliveryPresenterDTO.response_status`, declared a
  required non-nullable `integer` over `IntegerField(null=True)`. The wire
  sends `null` for every delivery not yet attempted: the state every row is in
  the moment `plan_delivery` writes it, and the state `replay` deliberately
  puts a row back into.
- `stapel-moderation` — `VerdictPresenterDTO.confidence`, declared a required
  non-nullable `number` over `FloatField(null=True)` commented "LLM only". The
  wire sends `null` on every **human** verdict — which is every verdict that
  endpoint can produce.

Both libraries already spelled their *other* nullables correctly by hand, in
`custom_fields`, with an explicit `Optional[...]`. The inference was the half
nobody had to think about, so it was the half that was wrong.

`null`, not `blank`: `blank=True` on a `CharField` yields `""`, a value of the
declared type rather than an absence. Only `null` puts something outside the
type on the wire. A nullable **foreign key** is handled where its nullability
lives — on the relation, not on the primary key it points at, which is never
null even when the relation is optional. `Any` is left alone, because
`Optional[Any]` is `Any` and writing it would suggest a distinction the type
does not carry.

Consuming libraries pick this up when their core pin moves and `make contract`
is re-run; the two wire tests above record their findings as strict xfails that
fail loudly the moment the claim becomes true.


## [0.73.0] — 2026-09-17

### Added — `staff_group sync`: membership follows the flag, so nobody keeps two lists

A group with permissions and no members is the same defect as a fixture
nobody imports: everything reads configured and nobody is granted anything.
A fleet audited on 2026-09-16 had one service whose `Staff` group carried
thirteen permissions and had **zero** members, and another whose group had
four members and **no** permissions. Both were "set up", and both had been
that way long enough that the state read as normal.

`export` / `import` / `show` all described what the group GRANTS. Nothing
described who is IN it, so that half was a habit — somebody remembering, per
account, at creation time. `sync` makes it a command:

    manage.py staff_group sync --dry-run
    manage.py staff_group sync

It is a MIRROR, not a top-up, and that is the part that matters. Every
`is_staff` account is enrolled, and every member that is no longer `is_staff`
is removed. A top-up that never removes anybody is exactly how two lists
appear and then drift apart — an account that loses `is_staff` keeps whatever
the group grants until something takes it away, and "something" was a person.

Superusers are enrolled too, which is deliberately unlike the older
`add_user_to_staff_group` helper (it skips them, reasoning they already hold
every permission). That is true today and irrelevant tomorrow: the moment a
superuser is demoted to plain staff — the usual way an account is wound down
— they would silently hold nothing, and nobody would connect the two events.
Enrolling them costs nothing, since a superuser bypasses permission checks
anyway, and it makes demotion a non-event.

`--dry-run` reports the same numbers a real run produces (asserted, not
assumed), and the command says so out loud when it has just enrolled members
into a group that grants nothing — which is the neighbouring defect, and the
one worth noticing at exactly that moment.


## [0.72.0] — 2026-09-17

### Added — `stapel_core.testing.assert_declared_paths_resolve`: a contract nothing drives is a contract nothing checks

Five of the first eight libraries swept with a contract wire test had a pytest
urlconf pointing somewhere their own `docs/schema.json` does not describe, so
the committed contract had **never been driven by anything** — and every suite
was green throughout. The shapes were all different, which is the argument for
putting the check in one place every library inherits rather than in eight
conftests:

- a prefix one segment short **and** under a different root;
- the paths mounted bare, with no prefix at all;
- less than the emission mounted, leaving half a library's own contract
  unreachable;
- both the host's segment and the module's own skipped;
- a **doubled** prefix.

It is the same family as a gate nobody asks. Every recipe can be written, the
run can be green, and not one request went where the contract says it goes —
because when the mount is wrong, every operation is equally and silently
unreachable, which no per-operation check can see.

`assert_declared_paths_resolve(schema, urlconf=None)` resolves every path key
in a committed document and fails **naming the unresolved paths**, saying
plainly that the mount is wrong rather than the recipes.
`unresolved_declared_paths` and `declared_paths` are exported for callers that
want the list rather than the assertion.

Path parameters are substituted with several concrete shapes (uuid, int, slug)
and a path counts as reachable if any one resolves: the question is whether the
mount exists, not whether a particular id does. A single uuid was the first cut
and it produced three false positives on integer-keyed paths in the first
library it ran on; that case is pinned by a test.

**A library whose deployed prefix differs from its contract prefix keeps
both.** `stapel-workspaces` is the proof case, and the instructive one: its
suite mounts `workspaces/api/workspaces/` because that is one host's *real*
deployed prefix, pinned deliberately by another test — so two mounts answered
two different questions and nobody noticed the contract one was never asked.
Pass the contract urlconf to this helper and keep the deployed pin where it is;
both halves are pinned by tests here.


## [0.71.0] — 2026-09-16

### Fixed — two shared declarations that described something the wire never sent

Both were found by a contract WIRE test — one that performs every operation a
committed `docs/schema.json` declares and validates the body it gets back —
run against `stapel-categories`. Neither could be found by a drift gate:
`test_contract.py` compares the committed document against a fresh emission of
the same annotations, so both sides came from the same claim and agreed.

These two matter more than a library's own lie because they are **inherited**.

#### `RevisionViewSetMixin.data_json` declared one object and sent an array

The action's `@extend_schema` annotated `parameters` and never `responses`.
drf-spectacular decides list-ness in `_is_list_view`: when the response
serializer is not already a `ListSerializer` it falls back to `view.action ==
'list'`, and this action is called `data_json` — so the generator described a
single object while the body has always been `serializer(queryset,
many=True).data`.

That is the `stapel-alerts` 0.2.0 defect (a hand-written annotation the
generator cannot check) living in a shared mixin, which makes it worse: every
consumer inherits it.

**Measured before it was fixed.** Of the three libraries mixing it in, one had
hand-annotated `responses={200: X(many=True)}` on its own viewset and was
correct, one had not and was wrong, and nothing distinguished them. Correctness
must not be something each consumer remembers.

The mixin now overrides `get_serializer` to pass `many=True` for that action.
Overriding it is also what makes the generator *ask*: with no override,
drf-spectacular short-circuits to `get_serializer_class()(context=…)` and never
sees the action at all. `setdefault`, so the runtime call that already passes
`many=True` explicitly is untouched.

#### `BulkUpdateResponse.updated_ids` declared uuid strings and sent integers

It was `ListField(child=UUIDField())`, while consumers append `obj.pk` of
models keyed on a `BigAutoField`. A client generated from the contract typed
them `string[]` and received `[1, 2, 3]`.

Declared as a **union** (`integer` or `uuid` string) rather than narrowed to
either: this serializer is shared by every bulk endpoint in the estate and the
pk type is the consuming model's choice, not this module's — narrowing it to
integer would only move the same lie to a uuid-keyed consumer. The new
`PrimaryKeyValueField` is declaration-only and exists so a shared response can
describe `obj.pk` honestly.

Proven end to end rather than asserted: regenerating `stapel-categories`'
schema against this release turns its two `data.json` operations into
`ARRAY of Category` / `ARRAY of Feature` and its `updated_ids` into the union.


## [0.70.0] — 2026-09-16

### `env_enum` — the environment may pick among the names a library ships

`import_strings` keys are implicitly env-closed, which is right about the
threat and wrong about the need. The threat is real: whatever can set a
variable in the pod would otherwise choose the class on the privileged path.
The need is equally real: picking a mail backend per environment is exactly
what an environment variable is for.

With only `env_overridable` — all-or-nothing — libraries documented the
variable anyway and hosts re-implemented `os.getenv` in their own settings
modules to make it work. A fleet's notifications service was found doing
precisely that on 2026-09-16: `EMAIL_PROVIDER` was documented, `W001`
truthfully reported it ignored, and it nonetheless worked — but only there,
because that one settings module read it by hand. A documented surface that
lies is worse than either honest answer, and reading the warning as "so mail
is going nowhere" was backwards: mail was going out, for real, to customers.

`env_enum={"PROVIDER": ("resend", "smtp", "mock")}` splits the difference
along the line of the actual threat. Choosing among implementations the
LIBRARY ships is a deployment decision and belongs in the environment;
naming new code to import is a trust decision and stays in the settings
module, which only the project can write. So a short name from the
environment is accepted, and a dotted path from the environment is refused
with a message saying where it belongs.

Refused, never ignored. Ignoring is what the blanket closure already did,
and it is what produced the documented-variable-that-does-nothing; once an
operator has been told the variable works, a value it will not take is a
live misconfiguration and deserves an answer. `stapel_core.conf.E003`
reports it at `manage.py check` — Error, not Warning, because unlike W001
the process is not quietly running a safe value: `_raw` raises at first
read, and on a notifications service that moment is the first passcode
after a green-looking deploy.

W001 correctly stops reporting a key once `env_enum` makes its variable
real, so the two findings never contradict each other.

The vocabulary may be an iterable, a zero-arg callable, or a dotted path to
one. Callable and dotted forms resolve lazily and are asked per read — a
registry filled after boot counts, and a package's `conf.py` never imports
its provider modules at declaration time. `env_enum` alongside
`env_overridable` or `no_env`, or naming a key the namespace has no default
for, raises at construction rather than silently never applying.


## [0.69.1] — 2026-09-16

### A storage root nobody can write refuses the start

*(0.69.0 was tagged and never published: two of the new tests overrode
`LOGGING` with a dict `dictConfig` refuses — "dictionary doesn't specify a
version" — which CI caught and the release gate honoured. Same release, plus
the fixed tests.)*

`stapel_core.django.storage_checks` — a system check (tag `stapel_storage`,
on the `BOOT_GATE_TAGS` roster) that creates and removes one probe file in
every storage root this service configures: `MEDIA_ROOT`, `STATIC_ROOT`, the
directory of every `LOGGING` handler that writes to a file, and anything a
host adds through `STAPEL_STORAGE_ROOTS`. A root that cannot be created is
`stapel_core.storage.E002`; a root that cannot be written is
`stapel_core.storage.E001`. Both name the path, the uid of the process, the
owner and mode of the directory, and what the kernel said.

**Why an Error.** A shared docker named volume keeps the ownership of
whoever wrote into it first. Every fleet in this workspace created those
volumes while its containers ran as root and then moved onto base images that
end `USER stapel` (uid 10001); the trees are mode 755, so the new uid reads
everything and writes nothing. In a client fleet that shape ran in production
for **weeks**: `import_from_url` raised
`PermissionError: [Errno 13] … '/app/media/cdn/avatar/<hash>'` on every
avatar import while the API answered 2xx, and every service start logged one
`collectstatic` PermissionError and continued as DEGRADED. Nothing refused,
so nothing was found. A service whose media root is unwritable is not
degraded — it is broken for every write path it has.

**Where it runs.** `manage.py` refuses on the finding (which is what a
bootstrap's `migrate --check` already runs), and the tag is on the boot-gate
roster, so a gunicorn worker refuses too — the worker is the process that
does the writing, and under gunicorn nothing else runs checks.

**Modes.** `STAPEL_STORAGE_GATE` is `auto` by default: enforce in a
deployment, warn under `DEBUG`, silent under a test runner. A suite's
throwaway roots and a laptop's container paths are not deployments, and a
gate that fires there is a gate that gets silenced fleet-wide within a week.
`enforce` / `warn` / `off` say it outright; an explicit `off` reports
`stapel_core.storage.W001`, so a disabled gate is a stated choice.

A missing root is created (`exist_ok`) — a service that cannot create its own
root is exactly the failure being hunted, and `collectstatic` and
`FileSystemStorage` do the same thing on the write path a minute later.
Nothing changes for a deployment whose roots are already writable: two
syscalls per root, once per worker.

## [0.68.1] — 2026-09-13

### A park that can be heard, not only counted

`stapel_core.signals.bus_event_parked` — a Django signal sent by
`stapel_core.bus.dlq.record_parked` on every park, carrying
`topic`, `event`, `reason` and `exc_info`.

`bus_dlq_total` answers "how much work is being dropped", which is what an
operator alarms on. It cannot answer "what was dropped": an event id and a
traceback are unbounded as label values, so both live only in the log line —
and reading them back out of container logs is literally how the 2026-09-13
client-fleet investigation was conducted. An in-process listener can hold what a
label cannot.

Sent with `send_robust` inside a `try`, so a listener that is broken, slow to
import, or itself on fire cannot turn a park into a crash — the sender is
already on a failure path. `exc_info` is `sys.exc_info()` when the park
happened inside an exception handler (every handler failure), else `None`.

Nothing changes for a deployment that connects no receiver.

## [0.68.0] — 2026-09-13

### The Django ceiling moves to the major, and the constraint moves to where the fix lives

`Django>=5.1,<6.1` becomes **`Django>=5.2,<7.0`**, and
`djangorestframework>=3.14` becomes **`djangorestframework>=3.18`**.

The `<6.1` bound was real when it was written and is not any more. Django 6.1
removed the private `django.utils.cache.cc_delim_re`, which
`rest_framework/views.py` imported up to DRF 3.17.2 — so on Django 6.1 *any*
DRF import died at collection time, which is what broke the stapel-tools
0.29.1 publish. **DRF 3.18.0 dropped that import.** Verified here on Python
3.14.6, 2026-09-13:

* DRF 3.17.2 + Django 6.1.1 → `ImportError: cannot import name 'cc_delim_re'`
* DRF 3.18.1 + Django 6.1.1 → imports clean
* this suite: **3725 passed, 3 skipped** on Django 6.0.8 *and* on 6.1.1

Capping the framework was the wrong place to hold that constraint: it pinned
every consumer to a Django major to work around a DRF bug. The floor on DRF
says the same thing and costs nobody a Django version.

**The Django floor moves 5.1 → 5.2** because DRF 3.18 itself requires
`django>=5.2`. Declaring `>=5.1` alongside `djangorestframework>=3.18` would
be a floor that cannot resolve. Django 5.1 is EOL; 5.2 is the LTS line.

Consumers pinned below Django 6 are unaffected — the range still contains
5.2.x. Consumers that were held at 6.0 *by this cap* can now move.

## [0.67.0] — 2026-09-13

### A shadow row an EVENT can create, and a refusal that says which gate refused

**`stapel_core.django.users.ensure_shadow_user(user_id, payload=None)`.** In a
fleet every service holds a shadow copy of the `users` rows it needs a foreign
key to, and the only writer of that copy was the JWT seam on the account's
first authenticated request *to that service*. A bus consumer has no token and
usually runs FIRST — the publisher emits inside the registration request; the
account's first call to this particular service comes later, if ever. So every
handler that inserts a row keyed on `users.id` in reaction to an event races a
writer it does not control, and loses as the common case:

* A recordings service, 2026-09-13 — `workspace.personal.created` arrived before the
  shadow row and `ZoomIngestSettings.objects.get_or_create(user_id=…)` died on
  `ForeignKeyViolation … Key (user_id)=(13484e5c-…) is not present in table
  "users"`. 3 events, 22 failed attempts, all three parked in the DLQ; the
  users' Zoom ingest default was never written and never retried.
* `stapel_workspaces` 0.30.3 — same race, other outcome: "user not found,
  skipping", offset committed, no personal workspace for the life of the
  account.
* `billing_ext` (audit minor #11) — a charge for somebody who had never opened
  the billing screen was dropped with a warning, so what they consumed in that
  window was free.

Three services, three privately written work-arounds, one seam. This is that
seam, and it delegates to `get_or_create_user_from_jwt` rather than growing a
second answer to "who is this user".

What it does NOT do is as load-bearing as what it does. **An existing row is
returned untouched** — `get_or_create_user_from_jwt` is a sync as well as a
get-or-create and REPLACES `is_staff`/`is_superuser` from the claims in
consumer mode; an event payload carries no privileges, so passing one through
reads as `False` and demotes a staff shadow row, from a handler whose only
business was a foreign key. Privileges (`is_staff`, `is_superuser`,
`staff_roles`, `is_active`) are stripped from the payload: an event is not a
token. The deletion and deactivation gates run first, so a handler cannot
revive a tombstoned account by the back door. A guest's `email` becomes `NULL`
rather than `""` (the column is unique — two guests would collide), and the
username defaults to a deterministic `anon_<id>` so a replayed event proposes
the same name twice. `JWT_CREATE_USERS_FROM_TOKEN=False` still creates nothing.

### The refusal reason reaches the caller that logs it

`JWT Auth Failed - User creation failed` was printed for every `None`
`get_or_create_user_from_jwt` returns — deleted at the issuer, deactivated,
stale token in authoritative mode, or an actual creation error. On
2026-09-13 a guest signed up, `merge_anonymous_into` deleted the guest row and
its `post_delete` wrote the fleet-wide tombstone, and 111 ms later the
browser's in-flight request arrived with the stale guest cookie. The tombstone
gate refused it exactly as designed, and the ERROR line said a shadow-row
writer had failed — which is where the on-call then went. Nothing was being
created and nothing had failed.

The reason was already in this module's own WARNING one line above; it just
never reached the caller that writes the ERROR, so the ERROR guessed.
`get_or_create_user_from_jwt` now takes an optional `reasons` list it appends
the refusal to, and `resolve_jwt_user(user_data) -> (user, reason)` is the
tuple-returning entry point. Every existing caller passes nothing and is
unchanged; `JWTCookieAuthentication` passes the list and logs what it gets
(`deleted at the issuer`, `deactivated at the issuer`, `account is not
active`, `unknown user and JWT_CREATE_USERS_FROM_TOKEN is off (stale token)`,
`shadow row creation failed (…)`, `the token carries no user_id`).

## [0.66.1] — 2026-09-12

### An overflow store is three methods, not a base class

`LARGE_REPLY["STORE"]` accepted only a `str` or an `OverflowStore`
subclass, so a host object that could already put, get and delete bytes was
refused with "must be an OverflowStore instance" — and, because the refusal
happens on the reply path, the reply fell back to the too-large marker: a
configured store that silently did nothing. Found by stapel-agent's
transparency test on the very first call site outside this repo.

The contract is now the three methods (`implements_store`), checked wherever
the store is resolved; `OverflowStore` stays as documentation and as
something a host may inherit. A dotted path to a class is still
instantiated, and an object with none of the methods is still refused, now
naming the signature it is missing.

## [0.66.0] — 2026-09-12

### A reply too large for the broker travels by reference

The transport cap stays — a broker message is not a file. What changes is
what happens above it. When a Function's reply (or request) does not fit one
message, the sender writes the bytes to the object store both services share
and sends a small envelope naming them; the receiving transport resolves it
before `call()` returns, so **no call site changes**:

```json
{"$ref": {"store": "django", "key": "stapel/comm/overflow/reply/llm.transcribe/…",
          "bytes": 8637982, "sha256": "…", "expires_at": "…"}}
```

New `stapel_core.comm.overflow` and one setting, the same on both ends:

```python
STAPEL_COMM = {"LARGE_REPLY": {
    "STORE": "django",        # Django's default_storage — the fleet's shared bucket
    "THRESHOLD_BYTES": None,  # default: the broker's max_payload
    "TTL_SECONDS": 86400,
    "PREFIX": "stapel/comm/overflow",
}}
```

* **Verified, not trusted.** Every field of a reference comes from another
  service: the store name must match this process's, the key must sit under
  this deployment's `PREFIX` and may not climb out of it, and the bytes must
  match both the length and the sha256 the sender recorded. A short read is
  refused rather than delivered — a truncated transcript reads as a meeting
  that ended early. `FunctionReferenceError` (a `FunctionCallError`) carries
  every one of those, naming the setting.
* **A postbox, not an artifact.** The object is deleted as soon as it is
  read: a second verbatim copy of a private payload under no row of any table
  is a copy no erasure sweep would find. `TTL_SECONDS` is the backstop for
  the read that never comes (the `django` store has no native expiry — put a
  lifecycle rule on the prefix).
* **Unset is the default and nothing changes.** A deployment with no shared
  store keeps the loud refusal (`FunctionPayloadTooLarge`), which now names
  this setting. A store that is down never turns a reply that *would* fit
  into a failure.
* `THRESHOLD_BYTES` can move the line below the broker's cap; it can never
  raise it above `max_payload`, where the message does not go out at all.
* New counter `comm_function_reply_by_reference_total`, boot check
  `stapel_core.comm.E004` (a configured store must resolve), and the store
  write happens off the event loop in `serve_functions`.

### A retry is bound to a step, not to the handler

The ladder re-runs the whole handler, so a handler that transcribes and then
persists paid the provider again for the transcription on every attempt.
Owner's ruling, 2026-09-12: *"a retry must be bound to each significant
stage."*

```python
@task_handler("llm.transcribe")
def transcribe(payload):
    transcript = resume("transcript")
    if transcript is None:
        transcript = call("stt.run", payload)   # the expensive step
        checkpoint("transcript", transcript)
    return persist(transcript)                  # the step that may fail
```

* `comm.checkpoint(name, value)` / `comm.resume(name, default=None)` /
  `comm.current_task()` — ambient, so no handler signature changes.
* Persisted on `TaskRecord.checkpoints` the moment the checkpoint is taken
  (migration `stapel_taskstore.0003`, additive), so it survives a crash, a
  redeploy and a redelivery. A value over
  `STAPEL_COMM["CHECKPOINT_INLINE_MAX_BYTES"]` (64 KiB) rides the overflow
  store; with no store it stays inline — a fat row beats re-running a priced
  step.
* Cleared when the task succeeds (and the objects it referenced deleted);
  kept on a parked task, where it is the record of how far the work got.

## [0.65.1] — 2026-09-12

### A reply that does not fit the transport is parked, not retried

`FunctionPayloadTooLarge` says the work is **already done** and the answer
does not fit one broker message. `comm/tasks.py` classified it as an
ordinary handler failure and requeued it up to `max_attempts` — which re-ran
the work, at the provider's price, to produce an answer of exactly the same
size.

Measured on the owner's stand (2026-09-09): one 148-minute recording was
transcribed **six times** at the STT provider — three task attempts inside
each of two pipeline stage retries — for a reply that was 8 637 982 bytes
against an 8 388 608-byte cap every time. 75% of a 23 736-credit quota went
to retries that delivered nothing.

* `execute()` now parks it on the FIRST occurrence with
  `failure_reason = unprocessable`, the same rule the `ValidationError`
  branch has followed since 0.53 ("retrying reproduces the refusal exactly,
  and on a priced surface bills for all three"), applied to the failure that
  bills the most. Both directions — request and reply.
* The parked row carries the numbers: the size, the cap, and what to do
  about it. An operator opening the failed task no longer needs a log line
  from another host.
* `call()` in-process no longer launders the class away. Every provider
  exception was wrapped in a plain `FunctionCallError`, so a task runner saw
  an anonymous failure where the transport had said something precise —
  which is how the retry happened at all. `FunctionCallError` subclasses now
  propagate unchanged; everything else is wrapped as before.
* A transient `FunctionCallError` (a provider that was merely down) still
  retries. The rule is narrow on purpose.

`FunctionPayloadTooLarge`'s message no longer names an
`STAPEL_COMM["OVERFLOW_STORE"]` setting that does not exist; it names the
shape that does work today (a reference — an object key or presigned URL,
as `stapel-recordings` 0.23 does for transcripts) and says that retrying
cannot help.

## [0.65.0] — 2026-09-11

Four asks from a consumer fleet's security audit of 2026-09-11 (§7 items
5a-c and 3c of that report; the report lives in the consumer's own repo).

### `X-API-KEY` with one non-ASCII byte was a 500, not a refusal (L-9)

`ServiceAPIKeyMiddleware` compared the header with `hmac.compare_digest(str,
str)`, which raises `TypeError` for any string that is not ASCII-only. The
header is written by the caller, so an unauthenticated request carrying a
single non-ASCII byte left a middleware with a 500 wherever `SERVICE_API_KEY`
or `SERVICE_API_KEYS` is configured. Both sides are `.encode()`d now: the
compare stays constant-time and a non-ASCII header is what it always was — a
key that does not match. Fix `ServiceAPIKeyMiddleware._matches`.

### The WebSocket `?token=` channel is deprecated, and off under a posture (I-3)

A bearer in a URL is a bearer in every access log — nginx's, daphne's, and
every proxy in between. The handshake extractor keeps the two log-safe
channels (`Authorization` for clients that can set headers, the
`Sec-WebSocket-Protocol` subprotocol for browsers) and now asks before reading
the query string:

* **`STAPEL_WS_ALLOW_QUERY_TOKEN`** answers explicitly, in both directions.
* **Unset is not a value**: it means "ask the deployment's posture". A service
  that declares `STAPEL_POSTURE` — i.e. one that has said out loud that it is
  a real installation — has the channel off; a service that never adopted a
  posture keeps it, so no deployment loses a working client to a library
  upgrade alone.

When the channel is off the parameter is not read at all: no token validation
is spent on it, and the handshake falls through to the cookie or closes 4401.
`stapel_core.django.jwt.channels.query_token_channel_enabled()` is the public
predicate.

### A CSRF guard for the cookie-first DRF authenticators

`CsrfExemptAPIMiddleware` has described the right rule since 0.40.0 — a
request whose only credential is a cookie must prove same-origin — and it
never reached a single DRF view: DRF's `APIView` is `csrf_exempt`, so
`CsrfViewMiddleware` skips it and the flag the middleware sets decides
nothing. The JWT cookie is ambient authority exactly like a session cookie,
and the only thing between it and a cross-site POST was `SameSite=Lax`.

`JWTCookieAuthentication.authenticate()` now calls the guard when — and only
when — the credential came from the cookie. Two proofs are accepted, either
one enough:

* `X-Requested-With: XMLHttpRequest`, the custom header the middleware's own
  docstring names (cross-origin it needs a CORS preflight this deployment
  does not answer with a foreign echo);
* an `Origin` — or, absent one, a `Referer` — that this deployment serves:
  the request's own scheme+host, or an entry of `CSRF_TRUSTED_ORIGINS`,
  wildcards included. The same two headers Django's CSRF machinery reads.

Safe methods are never asked. A bearer in the `Authorization` header is never
asked: it is not ambient, an attacker's page cannot produce one, and gating it
would refuse every service-to-service client. A failure is DRF's
`PermissionDenied` — **403**, the status and shape `SessionAuthentication`
raises for the same reason, distinguishable in a log from "no credential".

**For a host with its own cookie authenticator** (the
`accounts.auth.JWTAuthentication` pattern): call
`stapel_core.django.jwt.authentication.enforce_cookie_csrf(request)` rather
than re-deriving the rule; `cookie_csrf_proof_ok(request)` is the predicate
without the exception.

**The automatic call is behind `STAPEL_JWT_COOKIE_CSRF`, default False.** Not
timidity — measurement: turned on unconditionally it broke 17 tests in
stapel-auth alone, every one of them a Django test client POST that carries
the cookie and sends no `Origin`. That is the shape of every non-browser
cookie caller in the fleet, and asking all of them for a new header is a
deployment's cutover to schedule, not a library's to impose on an upgrade.
`SameSite=Lax` stands in the meantime, which is what stood before.
`enforce_cookie_csrf()` itself is never gated: a host that calls it has
already decided.

Nothing an ordinary browser client does changes even with the switch on: a
same-origin `fetch` POST sends `Origin`. A client that sends neither header is
the shape a cross-site form POST has.

### `JWT_REFRESH_COOKIE_PATH` — the refresh token need not ride every request

At `Path=/` the refresh cookie — the days-long credential the whole session
hangs on — is attached to every request the browser makes to the origin: every
page load, every poll, every same-origin asset. Its one legitimate destination
is the refresh endpoint. `JWT_REFRESH_COOKIE_PATH` is now honoured by the one
place that writes it (`set_jwt_cookies`) and by all three that clear it (the
middleware's stale-cookie branch, `JWTCookieLoginView._clear_jwt_cookies`, the
admin logout redirect) — a cookie is only cleared by a `Set-Cookie` with the
same `Path`, so those had to move together. The access cookie's path is not
configurable and stays `/`: it authenticates every call.

**The default stays `/`.** Narrowing it also stops the cookie reaching the two
places core reads it from other paths: `JWTAuthMiddleware`'s proactive refresh
(any path on the auth service) and the Channels handshake's cookie refresh
(`channels._authenticate_cookie` — the 0.44.1 fix for the tab left open past
the access cookie's expiry, which reconnects on `/ws/…`). That is a trade a
deployment makes out loud, in one setting, not one a library makes for it.
`stapel_core.django.jwt.utils.jwt_refresh_cookie_path()` is the one
resolution, and its docstring carries the migration note: a browser already
holding the cookie at `/` keeps it until it expires and sends both, so narrow
the path alongside a rotation (a new `JWT_REFRESH_COOKIE_NAME`, or a logout),
not silently mid-session.

## [0.64.0] — 2026-09-10

### A deployment can be production and not yet launched — the posture `stage`

A stand runs as production — public host, real TLS, real data — while nobody
has been told about it. On such a stand a mock OTP channel is a decision, not
an oversight, and the only way to keep it was to silence the library check
that reports it: `SILENCED_SYSTEM_CHECKS = ["stapel_auth.E004"]` erases the
finding and records no intent, so the next reader cannot tell a decision from
a leftover. The crutch also generalises badly — silencing an id silences it
for every reason it might fire, including the day the stand *is* advertised.

Both postures now take `stage`, admissible values `"live"` (the default) and
`"prototype"`, recorded in the manifest's `OPTIONS` exactly as `door` is:

```python
_preset = public_space(stage="prototype")   # production, unadvertised
```

* **The `prototype` spread says nothing about the mock keys.** They are
  absent from it — not pinned on, which would assert something about a
  deployment the posture knows nothing about, and not pinned off, which is
  the thing the stage exists to avoid. The deployment sets them, and
  `check_posture_coherence` has nothing to compare. In `live` they stay
  pinned `False` and security-relevant, unchanged.
* **`stage_finding(finding, *, warning_id)`** is how a library check reports
  a stub channel under the stage. Unchanged Error when the stage is `live` or
  undeclared; in `prototype`, a `checks.Warning` under the caller's own
  warning id with the same message, hint and object plus one sentence:
  *"Declared posture stage is prototype: this is expected until launch. Flip
  the posture to stage="live" before the deployment is advertised; the same
  finding is then an error."* The id mapping belongs to the caller: the error
  id travels on the finding, the warning id is named at the call site.
* **`stage()`** returns `"live"`, `"prototype"` or `None` when no posture is
  declared. A manifest that predates the option reads as `"live"` — a
  declaration cannot become a prototype by being old.
* **`stapel_core.presets.W003`** keeps the stage from outliving its reason: a
  declared `prototype` stage with no mock one-time-code channel on and a real
  email backend is a warning — either flip to live or say what is stubbed.
  `DEBUG=False` and a public `ALLOWED_HOSTS` are deliberately *not* part of
  it; a prototype IS production, unadvertised, and reporting that combination
  would report the whole point of the stage.

**The live spread is byte-identical to 0.63.2's** — same keys, same values,
asserted against the captured output in `tests/test_presets.py`. What grew is
the manifest: `OPTIONS` now carries `"stage": "live"`, because the check
re-derives the spec from the options and a stage it cannot read is a stage it
cannot honour. The manifest is generated by the preset call, so nothing in a
consumer's settings module changes.

### `looks_public(host)` — one host classifier for the fleet (`django/hosts.py`)

"Is this reachable from outside?" was answered privately inside stapel-auth,
where exactly one check could reach it. It moves to
`stapel_core.django.hosts.looks_public` with its behaviour unchanged
(localhost/loopback, `.local`, `.localhost` and the private IPv4 prefixes are
local); stapel-auth re-exports it. `"*"` is not a host name and is not
classified here — what a wildcard means is the reading check's decision.

## [0.63.2] — 2026-09-10

### The guest question, asked of the gate instead of its spelling — `stapel_core.adoption.W003`

`stapel_adoption` E001/W002 read a view as having taken a position on guests as
soon as **any** second permission class stands beside `IsAuthenticated`. That
is an inference from a name in a list, and it is wrong whenever the companion
class asks an *orthogonal* question.

Measured in stapel-gdpr, 2026-09-10: five user-facing views gated on
`[IsAuthenticated, AccountNotClosed]`. `AccountNotClosed` asks whether an
account is being erased — a guest passes it, and it says nothing whatever about
identity. All five admitted anonymous-session guests while the check stayed
silent, and the only two views it *did* report were the ones without a
companion class. Static inspection cannot tell an identity gate from a business
gate: both are bare names in a list.

W003 is the runtime sibling. For every DRF view in the URL conf it builds the
whole permission stack and calls `has_permission` twice — once with Django's
`AnonymousUser`, once with a duck shaped like the stapel-auth guest row
(`is_authenticated=True` **and** `is_anonymous=True`, `auth_type="anonymous"`)
— and reports only the genuinely ambiguous combination:

* **refused unauthenticated, admitted guest, no `stapel_anonymous_access`
  anywhere in the MRO.** A view that admits both is public and the guest axis
  says nothing about it; a view that refuses both already keeps guests out.
* `stapel_anonymous_access` stays the sanctioned escape, own or inherited —
  the finding is "say which you meant", never "close the view".
* Views the static check already covers are left to it: a bare
  `IsAuthenticated` is E001/W002's, the DRF project default is W001's. One
  view never draws two findings.

Warning-level for a reason of its own, not W002's: this verdict is *derived by
running code against a synthetic principal*, not read off the source. And a
gate that **raises** while being probed — it queries the database, calls a
seam, reads a request attribute the probe does not fake — yields no verdict at
all: that view is skipped in silence, never reported. A guess dressed as a
finding is worse than no finding.

Also caught by construction: `IsAuthenticated | X`, whose `OperandHolder` is a
name E001 reads as a position taken while the left operand admits every guest.

## [0.63.1] — 2026-09-10

### A Celery worker that does not consume its own default queue refuses to start

0.63.0 shipped `stapel_celery` E001 — the default queue naming a different app
— and closed the half of that class a Django system check can see. This is the
half it cannot see **by construction**: `manage.py check` runs in a process
that has no worker in it and no command line to read.

Measured on a client stand, 2026-09-09. A worker was started as

```
celery -A core worker -Q cdn,thumbnails,previews,celery
```

while its settings said `CELERY_TASK_DEFAULT_QUEUE = "stapel_cdn"`. **`-Q`
replaces the consumed set, it does not extend it** —
`WorkController.setup_queues()` calls `app.amqp.queues.select()`, which
overwrites `_consume_from` outright. So four queues were consumed and
`stapel_cdn` was consumed by nobody:

* every beat entry and every task with no `task_routes` match published there,
  including this library's own `stapel_core.django.taskstore.sweep_tasks`;
* **27,234 messages** accumulated over months, unread;
* and since 0.60 the sweep is what wakes a retry held on `not_before`, so every
  failed task in that service was "retrying" forever and never retried.

Nothing was red. The container was up, the four named queues drained normally,
the error rate was zero, and the depth of a fifth queue was the only witness.
Renaming the default queue moved the leak rather than closing it, and a shell
gate over one repo's compose file is a patch in one fleet.

New worker-side guard, `django/celery_consumer_guard.py`, hung off Celery's
`celeryd_after_setup` — the earliest point at which
`app.amqp.queues.consume_from` is the real consumed set (`-Q` applied, no
broker connection yet, nothing claimed). Installed by `stapel_core.django`'s
`AppConfig.ready()` next to the observability hook, so **no service opts in**.

* The default queue missing from the consumed set raises `PartialConsumerError`
  and the worker refuses to boot. The message names the missing queue, the
  consumed set, and both repairs (drop `-Q`, or include the default in it).
  Fail-closed for E001's reason: a worker that leaves its own queue unconsumed
  is a correct-looking process from every angle a monitor has, so a warning
  would join the noise it exists to interrupt.
* A queue named in `task_routes` that this worker does not consume is a
  **warning**, one per queue — the same shape one level down, but a fleet may
  legitimately run another worker for it and this guard sees one process.
* `STAPEL_CELERY_ALLOW_PARTIAL_CONSUMER = True` (flat setting, the
  `STAPEL_BLACKLIST_FAIL_OPEN` idiom) downgrades the refusal to a warning for a
  deployment that deliberately splits work across workers on disjoint queues.
  Such a deployment must itself ensure **some** worker consumes the default
  queue; the guard checks only the process it runs in.

**Raising a plain exception here would have done nothing.** Celery's
`Signal.send` catches every `Exception` a receiver raises, logs it and carries
on. `PartialConsumerError` derives from `SystemExit` — a `BaseException` —
so it escapes that `except`, escapes `Worker.on_start`, and lands in
`WorkController.start`'s `except SystemExit: self.stop(exitcode=exc.code)`.
The message is the exit code, so it reaches stderr even where logging was never
configured.

Reads nothing when `task_routes` is a callable or a dotted path to a router:
asking a router where a task goes means running host code at worker startup.
A failure to read the worker's own configuration is logged and the boot
continues — a guard must not be what stops a worker for its own reasons.

## [0.63.0] — 2026-09-10

### Fixed — `/api/metrics/` carries each series once, whoever registered a collector twice

Measured on a client stand: all eight services exported
`stapel_schema_probe_ok` and `stapel_schema_at_head` **twice** on every
scrape. Prometheus logged
`Error on ingesting samples with different value but same timestamp …
num_dropped=2` about 164 times in two hours and kept one sample of each pair.

Both copies read `1`, so nothing looked broken. That was luck: which copy
Prometheus keeps is not ours to choose, and two alert rules read exactly those
two series. The day the collectors disagree — one probing live, one serving a
cached verdict — the value that reaches the alert is a coin flip.

The cause is the shape this package was built from.
`monitoring/schema_health.py` was lifted out of a product that carried a
per-service copy of it, and `CommonDjangoConfig.ready()` now registers the
library collector while every service that has not yet deleted its copy
registers a second one. `register_schema_check()`'s `_registered` flag cannot
see that: the two are different function objects in different modules, and no
registry can tell them apart.

The exposition can, because a series identity is what Prometheus keys on:

* **A private `_dedupe_exposition`** — first writer of a series wins, later
  copies are dropped, `# HELP`/`# TYPE` are kept once per metric name.
  `prometheus_metrics` runs everything it assembles through it, so double
  registration stops being able to produce a duplicate sample rather than
  merely not producing one today.
* **A duplicate that *disagrees* is loud.** It is logged at ERROR with both
  values and both collectors named (module + qualname), and counted into a new
  `<prefix>metrics_series_conflicts{service}` gauge — an exposition that
  quietly discarded a disagreeing copy looks exactly like one that never had
  it.
* `register_metrics_exporter` is now idempotent for the same callable. That
  only ever covered the easy half; it is the exposition that covers the rest.

Nothing legitimate is eaten: a series identity is name **and** labels, so
`stapel_dependency_up{dependency="livekit"}` and
`…{dependency="schema"}` both survive, and a label value containing a space is
not split.

Products still carrying their own `core/schema_health.py` should delete it —
the duplicate probe also costs a second migration-graph read per scrape — but
their metrics are correct either way from this release.

## [0.62.1] — 2026-09-09

### Added — every Function reply is measured, not only the ones that fail

`serve_functions` already refused an oversized reply with a precise error.
What it did not do was say anything about the replies that still fit.

Measured on a client stand: `llm.transcribe` over a 2h28m meeting answered
**8 647 617 bytes** against an 8 MiB `max_payload` and a user's recording
was dropped — twice. It missed the cap by **3%**, which means the seam had
been one long meeting away from breaking for months with nothing on any
dashboard to show it. The fleet has other Functions whose answers grow with
their input the same way (summaries, diarization turns, embedding vectors,
export rows, base64 images), and each of them is that same silence.

* **`comm_function_reply_bytes`** — histogram of serialized reply size,
  labelled by function, bucketed in powers of two from 1 KiB to 64 MiB
  (reply sizes span six orders of magnitude, so the default duration
  buckets say nothing about either end).
* **`comm_function_reply_too_large_total`** — counter, labelled by
  function. The one to alert on: every increment is work this system did
  and then threw away.
* Recording never raises — this is a reply path — and a fitting reply is
  still returned as the same object.

### Changed — `FunctionPayloadTooLarge` names the contract, not just the size

The message already said "return a REFERENCE the caller resolves". It now
says what that looks like as a contract: the caller names a destination and
the answer comes back as a key, the way `stapel-agent` 0.22.0's
`llm.transcribe` and `stapel-recordings` 0.23.0's transcribe stage do it.
No behaviour change.

## [0.62.0] — 2026-09-09

Two defects found on one client stand (the third from the same sweep was in
stapel-auth), both of the same family: a thing the deployment configured, or
the API stated, that was quietly not true.

### Twenty-two of the twenty-four `REST_FRAMEWORK` keys were inert

DRF reads its policy defaults in its class bodies — `metadata_class =
api_settings.DEFAULT_METADATA_CLASS` and twenty-three more — once, at import
time. A project on this core imports DRF *from inside its settings module*
(`config/settings/base.py` does `import stapel_core.django`, which reaches
`rest_framework.views` through the OpenAPI seam) **above** its own
`REST_FRAMEWORK = {...}`. Django is then reading a half-built `Settings`
object, the key does not exist yet, and DRF binds its own defaults. The
deployment sets the key afterwards and gets no error, no warning and no
effect.

`CommonDjangoConfig.ready()` repaired two of them by hand,
`authentication_classes` and `permission_classes`. Everything else stayed
stale, including `GenericAPIView.pagination_class` (a deployment that
configured pagination got none) and `SimpleRateThrottle.THROTTLE_RATES` (a
rate limit configured and not applied). Measured on a client stand,
2026-09-09: a host set `DEFAULT_METADATA_CLASS` to work around a 500 on
`OPTIONS`, the key was inert, and the workaround only worked once the project
monkey-patched `APIView` in its own `AppConfig.ready`.

* `stapel_core.django.drf_rebind.rebind_api_settings()` writes the live
  `api_settings` value back onto every such attribute of every DRF module
  already imported. **The set is derived from the installed DRF's source**
  (`derive_binds()` — an AST read of each imported `rest_framework.*`
  module), never hand-listed, so a DRF upgrade that adds an attribute is
  covered the day it is installed rather than the day someone notices.
  `DECLARED_BINDS` is the floor for a source-stripped install, and
  `tests/test_drf_rebind.py` asserts the two agree — a DRF that adds a bind
  turns this repo red instead of a client's setting quiet.
* New system check, tag `stapel_drf_settings` (`django/drf_rebind_checks.py`),
  which checks the **outcome** rather than the repair: after boot, every
  derived bind is compared against the live `api_settings` value.
  **E001** when a class attribute does not hold the configured value, naming
  the class, the attribute, the `REST_FRAMEWORK` key and both values —
  E-level because the whole symptom is silence, and a warning would join the
  noise it exists to interrupt. **E002** for an import string that does not
  resolve (DRF resolves those lazily, so otherwise the deployment boots green
  and raises inside the first request that needs the policy). **W001** when a
  DRF module's source cannot be read and coverage fell back to the floor.

Why repair *and* check, rather than one of them: repairing alone leaves any
future DRF attribute stale and leaves the repair itself able to fail the way
the defect did, in silence; checking alone would name keys for an operator to
fix by hand, one deployment at a time, for a problem the library created.

### `error_language` described the request, not the sentence it labelled

`error_language` is the label a client gates on before printing `error` to a
user — `@stapel/core` 0.26.1 compares it to the UI locale with `===` and
prints verbatim on a match — so a wrong label is the trigger, not a cosmetic
detail. It defaulted, at dataclass construction, to the request's active
Django locale. That is right for exactly one tier (the DRF /
Django-`ValidationError` fallback, whose message is `str(detail)` over
`gettext_lazy` strings). It is wrong for the tier used most: a registry
template is a plain Python string that nothing translates. Measured on a
client stand, 2026-09-09, on a service whose active locale is `ru`:

```
404 {"localizable_error": "error.404.not_found", "error": "Not found.",
     "params": {}, "error_language": "ru"}
```

An English sentence, labelled Russian, on the field whose only job is to say
whether that sentence is safe to show. A fleet whose services all answer
`en-us` is latent on this; the first deployment to set a locale wakes it on
every service at once.

The label is now **derived where the string is produced**, and
`StapelError.error_language` has no request-derived default at all — a
construction site that says nothing says `""` ("unknown"), which drives the
client back to translating `localizable_error` + `params`. Registry-sourced
responses take `registry_language(code)`; the two `ValidationError` tiers keep
the active locale.

**The fork is named and it is one line.** `registry_language` answers per key:
core's own `COMMON_ERRORS` declare `"en"` (a fact about strings in this repo,
and the same one `errors.json` states by naming the field `en`), and a host
declares its own with `register_service_errors(..., language="ru")`. What an
*undeclared* template is labelled is `STAPEL_CORE["ERROR_REGISTRY_LANGUAGE"]`:

* **unset (default)** — per key: the declared language, `""` where nobody
  declared. Never states anything untrue; costs a host that registers
  templates without declaring them its verbatim fallback.
* **`""`** — fail closed everywhere, core's keys and declarations included:
  no client ever prints a registry sentence, all of them translate from the
  key, which is the canon anyway. Costs the verbatim fallback even where the
  label would have been correct.
* **`"en"`** (or any tag) — assume undeclared templates are written in it;
  declarations still win. Costs a wrong label for a host that registers
  another language without declaring it.

The default is the one that cannot lie. Which of the other two a fleet wants
is a product decision and stays the owner's.

`error_languages()` is the inventory — the codes missing from it are exactly
the ones whose `error` no client will print.

### Upgrading

* `StapelError(...)` constructed directly by a caller now carries
  `error_language=""` unless the caller passes one. That is the fail-closed
  direction: the client translates instead of printing a sentence whose
  language nobody established.
* A deployment that was patching a DRF class attribute past its own
  `REST_FRAMEWORK` value now gets `stapel_core.drf_settings.E001`. Either drop
  the patch — the setting works now — or silence that id.

## [0.61.2] — 2026-09-09

### A service's Celery worker must consume its own queue, and boot smoke says so

A stapel fleet shares one broker and isolates work by queue: each service gets
its own Celery app (`Celery("<slug>")`) and its own `CELERY_TASK_DEFAULT_QUEUE`,
a bare `celery -A config worker` consumes exactly that queue, and the service's
beat publishes onto it. No routing table is needed and none exists. The whole
arrangement rests on the two names agreeing, and nothing checked that they did.

Measured on a client stand, 2026-09-08: one service's settings carried a
neighbour's queue name — one word, copied along with the settings file — and
every consequence was silent to everyone except whoever opened a log.

* Its beat published ~360 sweeps an hour onto the neighbour's queue.
* Both workers consumed that queue, so ~63% of the sweeps reached the worker
  with no such task registered: **226 tracebacks an hour**, and the task ran at
  **37% of its schedule** while reporting nothing wrong.
* Worse, and invisible: a task **both** services register — this library's own
  `stapel_core.django.taskstore.sweep_tasks` — was executed by the wrong
  process against the wrong database. In that hour the neighbour's task store
  was swept sixty times by a schedule it does not own, and the publishing
  service's own store was not swept once. No traceback, no metric, no 5xx.

Fixing the one word repairs a deployment; it does not close the class, because
the next copied settings file reopens it. New system check, tag
`stapel_celery` (`django/celery_checks.py`):

* **E001** — the default queue names a different app than the Celery app does.
  E-level deliberately: the damage is silent by construction (a worker running
  a neighbour's task against its own database is a correct-looking process), so
  a warning would join the noise it exists to interrupt, which is how this
  survived. A deployment that really does route one app's work onto another
  queue puts `stapel_core.celery.E001` in `SILENCED_SYSTEM_CHECKS`.
* **W002** — the queue is still Celery's own `"celery"`, which every service
  that never set one shares. W-level: a single-service deployment with a broker
  of its own is entitled to the default.

Hyphen and underscore are folded before comparing: `stapel-tools` renders the
app name from the module (`classified_core`) and the queue from the slug
(`classified-core`), so every generated multiword service differs by exactly
that character. Reports nothing when celery is not installed, and nothing when
no project app is bound — reading a queue off Celery's module-level default app
would report the library's default as the service's own choice.

## [0.61.1] — 2026-09-08

### A host that never wired the exception handler is no longer silent

0.61.0 routed twelve DRF refusal types through the fleet envelope, and every
one of them reaches it through a single seam: `REST_FRAMEWORK
["EXCEPTION_HANDLER"]`. Core sets that key in `django/settings.py` and in
`testing.py` — and nothing verified that a deployment's **effective** setting
still carried it. A project that writes its own `REST_FRAMEWORK` dict (the
ordinary thing to do the moment it wants one different renderer) drops the
key, DRF falls back to its own `exception_handler`, and every refusal of every
installed module answers outside the envelope. Nothing raises, nothing logs,
and each library's tests stay green: the only symptom is a frontend error path
that finds no `localizable_error` on a 401. Found for real while adopting
0.61.0 — stapel-cdn's own test settings had exactly this hole, so its suite
could assert an envelope only where a view had hand-built one.

New system check, tag `stapel_error_envelope`
(`django/exception_handler_checks.py`, registered from the `stapel_core.django`
app):

| id | level | meaning |
|---|---|---|
| `stapel_core.error_envelope.E001` | Error | `EXCEPTION_HANDLER` does not resolve to a callable. DRF imports that path lazily, so it is not a boot failure — it is an exception raised *inside* exception handling, answering 500 in place of the refusal that was meant |
| `stapel_core.error_envelope.W001` | Warning | the effective handler is neither core's nor anything that reaches it — refusals answer DRF's bare `{"detail": …}` |

W-level matches `stapel_core.error_pages.W001`, which reports the other half of
the same symptom (an API path answering Django's HTML error page): the
deployment serves, and what degrades is the *shape* of refusal bodies. An
Error would block deploys of hosts that answer correctly on every path a view
wrote by hand, and a whole tag in `SILENCED_SYSTEM_CHECKS` protects nobody.
The check reads `rest_framework.settings.api_settings` — the effective value
DRF will actually call — never `settings.REST_FRAMEWORK` and never core's own
preset: an absent key resolves there to DRF's default, which is the
degradation being reported.

**A wrapper that delegates passes, and a name is never the evidence.** A host
may wrap the handler — add a header, log the refusal, convert one of its own
exception types first — and that must not be reported. The configured callable
is imported and inspected in four widening steps: identity with
`stapel_exception_handler`; unwrapping (`functools.wraps`, `functools.partial`,
a bound method, a callable object's `__call__`); reference by identity through
`inspect.getclosurevars` — the globals and closure cells the code actually
reads, module values looked through by `co_names`, functions found this way
followed one level further; and, for an import deferred into the function body
(where identity is not available without running it), evidence in the code
object — the exact dotted path in `co_consts` (`import_string`), or the
handler's `__name__` in `co_names` **together with** a reference to the module
that defines it. Both halves are required; the symbol name alone is never
enough. What this cannot see is a wrapper that *computes* its delegate from a
registry or a setting, and those declare themselves in one greppable
attribute — `handler.stapel_delegates_to_exception_handler = True` — the same
bargain `stapel_anonymous_access` strikes in `stapel_core.adoption`.

The other way this closure fails silently is a view that *intercepts* a
refusal the handler owns, and that one cannot be caught from inside the
process — it is closed by `stapel-lint`'s **R012** (stapel-tools 0.65.0),
which reports a `handle_exception` override branching on a
`rest_framework.exceptions` type. Converting a module's own exception type
there stays legitimate and is not reported.

## [0.61.0] — 2026-09-08

### Auth, permission and routing failures now answer the fleet envelope

`stapel_exception_handler` ran its own tiers and then handed everything else
to DRF's `exception_handler`. But the exceptions that matter most to a client
are exactly the ones **no view code raises**: authenticators raise
`NotAuthenticated`/`AuthenticationFailed`, permission classes raise
`PermissionDenied`, `get_object_or_404` raises `Http404`, dispatch raises
`MethodNotAllowed`/`NotAcceptable`/`UnsupportedMediaType`, throttles raise
`Throttled`. None of them ever passed through `StapelErrorResponse`, so all of
them answered DRF's bare `{"detail": "..."}` — no `localizable_error`, nothing
a frontend's single error path can translate. Every endpoint of every host on
this handler returned two different error shapes depending on which layer
refused the request; a host measured the bare shape on four unrelated
endpoints and wrote its own wrapper handler to compensate. The library already
registered the keys and even shipped `error_401_unauthorized()` /
`error_403_forbidden()` — the handler simply never reached for them.

A new **Tier 4** closes it. DRF's own handler still decides status, headers and
rollback; only the body it produced is re-dressed:

```json
{"localizable_error": "error.401.unauthorized", "error": "Authentication required",
 "params": {"detail": "Authentication credentials were not provided."},
 "error_language": "en"}
```

**What is preserved, deliberately.** The response object DRF built is kept and
only its `.data` is replaced, so the status DRF decided and *every header DRF
set* survive by construction — including `WWW-Authenticate`, without which a
401 stops telling a client how to authenticate (a security-relevant
regression; pinned by a test), and `Retry-After` on a 429. The 401-vs-403
verdict is DRF's too: `APIView.handle_exception` downgrades a
`NotAuthenticated` to 403 on the exception *instance* when no authenticator
offers a challenge, so the key is chosen from the response's status, never
from the exception class. Authenticated-but-forbidden stays 403; unauthenticated
with a challenge stays 401. The original DRF body rides on as
`params["detail"]` — the same place the ValidationError tiers already put it —
so nothing the old shape carried is lost.

**`NotFound`, `MethodNotAllowed` and `Throttled` are in, not left bare.**
Stated because it was a choice: consistency won. Leaving three of nine bare
would recreate the same two-shapes-per-service split this fixes, one status
lower. Two facts settled it. `ApiErrorPagesMiddleware` (0.60.4) already answers
an *unmatched* 404 and a plain view's 405 with this envelope, and both its
docstring and MODULE.md claimed the in-view ones were already handled — they
were not, so a service answered the same 404 in two shapes depending on
whether a URL pattern matched. And `Throttled` carries `wait`, which now
reaches the client as `params.retry_after` (truncated exactly as DRF truncates
the `Retry-After` header, so the two halves of one response cannot disagree)
instead of only as a header a browser fetch wrapper rarely surfaces.

**Key resolution.** An `APIException` subclass whose `default_code` names a
registered key gets that key — which is how `api.permissions.MandateUnavailable`
(503, `default_code = "error.503.mandate_unavailable"`) finally reaches the
text registered alongside it, and how a host's own subclass opts in without
touching the table. Otherwise the status decides, via
`_DRF_STATUS_ERROR_KEYS` — 400, 401, 402, 403, 404, 405, 406, 408, 409, 410,
413, 415, 422, 423, 429, 500, every value a key `COMMON_ERRORS` already
registers, so no code can appear in a response that `build_error_registry`
cannot name. A status with neither (a host's own 503, a 418) keeps DRF's shape
rather than being handed an invented code; `StapelServiceError` remains the
way to raise an enveloped error on an arbitrary status. An exception DRF does
not handle at all still returns `None` and reaches Django's 500 path,
unchanged.

**Breaking, hence the minor.** This changes the response *body* of status
codes that already existed. Nothing in the library or its tests read `detail`
off an error response, and a sweep of the sibling repos found no consumer that
does — `@stapel/core`'s `errors.ts` keys on `localizable_error` only, and the
one frontend that touches `detail` at all tries `error` first, which the
envelope always sets. A host that parses `{"detail": …}` off a 401/403/404/405/
429 must read `localizable_error`/`error` instead (`params.detail` still
carries the old string verbatim).

**A host that wrapped the handler for this can delete it.** Any
`EXCEPTION_HANDLER` that calls `stapel_exception_handler` and then re-dresses
`NotAuthenticated`/`AuthenticationFailed`/`PermissionDenied` into
`StapelErrorResponse` is now doing the work twice — and the second pass, built
with no `params`, silently drops the `params.detail` this release adds. Delete
the wrapper and point `REST_FRAMEWORK["EXCEPTION_HANDLER"]` back at
`stapel_core.django.api.errors.stapel_exception_handler`.

Two 403/404 bodies elsewhere in core are still bare by construction and out of
this scope: `django/nav_views.py` and `django/monitoring/version.py` answer
with a plain Django `JsonResponse` and never enter DRF's exception machinery.

## [0.60.8] — 2026-09-07

### Catalogs of a library installed only as a client are now discovered

`load_app_catalogs` / `catalog_search_dirs()` walked INSTALLED_APPS package
directories plus `STAPEL_I18N["EXTRA_CATALOG_DIRS"]`. A library a host uses
only through its `.client` — installed, never listed as an app — still puts its
error codes into the canon: the client import reaches the module that calls
`register_service_errors`, so the codes and their `owner` are in the registry
and in every `docs/errors.json` the host emits. The `translations/` the same
wheel ships were invisible, and the host's coverage gate reported every one of
those keys untranslated while the installed wheel carried them in every
language. The only cure was a per-host `EXTRA_CATALOG_DIRS` line naming the
package — a patch for one host, for a class every host shares.

`catalog_search_dirs()` now also includes the package directory of every
registered error owner (`error_owners()` → `importlib.util.find_spec`), lowest
in precedence: owner roots first, then INSTALLED_APPS in order, then the extra
dirs, a root reached twice keeping its latest position. Later-wins is
untouched — the host still overrides every library and an owner that is also
an installed app keeps its INSTALLED_APPS slot. An owner with no package
directory (a bare module, a namespace package, an unimportable name) is
skipped and named in the listing `resolve_catalog_dir()` prints;
`error_owner_roots()` exposes the map. `owner_of_dir()` / `owner_languages()`
/ `owner_catalog()` resolve over the same roots, so `generate_error_keys`'
pairing gate no longer calls such a library `unshipped` while the loader
serves its texts. No new setting; `EXTRA_CATALOG_DIRS` keeps its meaning and a
line that names an owner's package is now redundant.

## [0.60.7] — 2026-09-06

### A Celery worker with `EXPORTER_PORT` set never opened a port

`serve_metrics()` — the listener a process with no HTTP surface needs before
anything can scrape it — was called from exactly two places in the framework:
`BaseBusConsumerCommand.handle()` and `manage.py serve_functions`. A plain
`celery -A config worker` runs through neither. So a fleet service that
dispatches its comm Tasks onto Celery (`STAPEL_COMM["TASK_EXECUTOR"] =
"celery"`) set `EXPORTER_PORT=9102` on that container, added the scrape job,
and got nothing: `comm_task_failed_total`, `bus_dlq_total` for a given-up
Task and a product's own ladder counters (stapel-moderation's
`screen_failed` / `case_dlq`) all incremented in a process that had never
bound a socket. Nothing was red. A counter nothing can scrape and a counter
that never fires draw the same flat line, which is exactly the outage the
metric was added to report.

**A fleet service does nothing.** The fix is not a third call site — it is the
same call hung off Celery's own startup signals in
`stapel_core.observability.celery`, installed from the `stapel_core.django`
app's `ready()`. `celery -A config worker` imports Django through Celery's
own fixup (`django.setup()` runs on the `import_modules` signal, which
`WorkController.__init__` sends *before* `on_before_init` sends
`celeryd_init`), so `ready()` has always run by the time the handler is
needed. `celery beat` gets the same listener through `beat_init`. Setting
`EXPORTER_PORT` on the worker container is the whole of the wiring; a project
that does not install `stapel_core.django` can put one documented line in
`config/celery.py` instead:

```python
from stapel_core.observability.celery import install
install(force=True)
```

`manage.py dispatch_outbox` — a loop, no HTTP, and it parks give-ups in the
DLQ — was the same hole and now opens the listener too (not under `--once`: a
cron pass that binds and exits leaves a target that is up for a second a
minute, which is worse than no target).

### Prefork: the port can be up and still report nothing

The listener runs in the **main** worker process. Under the default
`--pool=prefork` with concurrency above one, every task body runs in a forked
child and `prometheus_client` keeps per-process values, so the parent's
registry — the one being served — never sees those increments. The scrape
succeeds and the numbers are still missing. Two supported answers, and the
worker says so at startup when it has neither:

* `--pool=solo` or `--pool=threads` — task bodies run in the process that
  serves the port. The right answer for a low-throughput fleet worker.
* `PROMETHEUS_MULTIPROC_DIR=/an/empty/writable/dir` — `prometheus_client`
  switches to mmap-backed values that survive the fork, and
  `PrometheusMetricsBackend.expose()` now collects through a
  `MultiProcessCollector` over that directory whenever the variable is set.
  It has to be in the process *environment*: `prometheus_client` decides
  which value class to use at import time. This applies to `/api/metrics/`
  too, so a gunicorn deployment in multiprocess mode gets the same
  correction. A directory that cannot be collected is reported once and falls
  back to this process's own registry rather than answering with nothing.

### `EXPORTER_PORT` on a process that opens no listener is now said out loud

New W-level check `stapel_core.observability.W005`: the port is configured
and this `manage.py <command>` opens no listener. Which commands do is
**declared**, not guessed from a naming convention — `stapel_serves_metrics
= True` on the Command class, set by `BaseBusConsumerCommand`,
`serve_functions` and `dispatch_outbox`, and available to a product's own
long-running command. Django's own commands are exempt wholesale: they are
short-lived (`migrate`, `check`, `collectstatic`) or already serve
`/api/metrics/` (`runserver`), and a warning in front of every boot gate is a
warning people learn to scroll past. Gated on adoption like the other four.

## [0.60.6] — 2026-09-06

### `StapelValidationError.params` dropped by DRF's own field-error collapse

Raised inside a serializer field validator, `.validate()`, or a nested
serializer, `StapelValidationError`'s `params` never reached
`stapel_exception_handler` — DRF's `Serializer.to_internal_value`/
`run_validation` catch it and re-raise a plain `ValidationError` wrapping the
collected errors, and every one of those re-raises runs the detail through
`rest_framework.exceptions._get_error_details`, which rebuilds a bare
`ErrorDetail` and discards anything but its text and `.code` (libraries were
working around this by moving validation into views). `StapelValidationError`
now packs `error_key`/`params` into a `_StapelErrorCode` object riding as that
surviving `.code`, and `stapel_exception_handler` unpacks it back into the
envelope at any nesting depth, so the params reach the client regardless of
how many times DRF rewraps the exception.

## [0.60.5] — 2026-09-05

### `stapel_core.nav.E004` fired against every sibling library's CI harness

`0.55.0` added `stapel_core.nav.E004`: an external mount with no
`STAPEL_SERVICES` registry reads as a split deployment that forgot to seed
one. Since that release, `manage.py check`/`migrate` failed with E004 in
**every** sibling library's single-module CI harness (e.g. stapel-analytics'
`_codegen_settings.py`) — aborting the job before a single test ran. The
last green sibling CI was stapel-analytics v0.3.2.

The cause was in the mount registry, not the check: `mounts._builtin_mounts`
registers an external `"auth"` mount whenever `STAPEL_AUTH_SERVICE_PREFIX`
is entirely absent from settings, defaulting to `"auth"` — the "historical
microservices layout" convenience. A library test harness
(`stapel_core.testing.configure_django` and hand-rolled cousins) never
mentions that setting at all, so it got the same default a genuinely split
deployment gets, and `stapel_core.nav.sibling_prefixes()` could not tell
the two apart: both simply have an external `auth/` mount and no
`STAPEL_SERVICES`.

`stapel_core.django.mounts._explicitly_declared_mount_keys()` is the fix:
it reports which mount keys the deployment's *own* settings actually
touched — `"auth"` only when `STAPEL_AUTH_SERVICE_PREFIX` is present in
settings at all (any value, including `""`; every `stapel-create-project`/
`stapel-new-service` generated settings module assigns it explicitly, so
this changes nothing for a real deployment), and every key an explicit
`STAPEL_MOUNTS` overlay mentions (writing one *is* the declaration).
`sibling_prefixes()` now only counts an external mount as evidence of a
sibling when its key is in that set — the framework's own default guess no
longer counts as the deployment declaring anything. `mounts.get_mounts()`
itself, and every URL the "auth" default derives (`admin_login_url()` and
friends), are unchanged: the default mount still exists exactly where it
always did, this only narrows what E004 treats as a claim.

A genuine fleet member that explicitly points at a dedicated auth service
(or declares any other external mount via `STAPEL_MOUNTS`) and forgets
`STAPEL_SERVICES` still gets E004 — that declaration is real, not a guess.

## [0.60.4] — 2026-09-05

### An unknown API path stopped answering an HTML "Not Found" page

A request to an unknown path under an API prefix (`/search/api/v1/facets`,
say) reached no view at all, so Django's resolver rendered its own HTML
`page_not_found` page — and the same happened for a 405 on a plain
(non-DRF) view, since `View.http_method_not_allowed` returns an empty
`text/html` `HttpResponseNotAllowed`. An API client or a probe hitting
either then parses HTML instead of JSON. DRF views never had this problem —
`stapel_exception_handler` already answers a 404/405 raised *inside* a DRF
view with the fleet's envelope — the gap was everything that never reaches
a view at all.

`ApiErrorPagesMiddleware` (`stapel_core.django.api.error_pages`) closes it
from the outside: it looks at the final response, and rewrites a 404/405
into the same `StapelErrorResponse` envelope (`error.404.not_found` /
`error.405.method_not_allowed`) whenever the path falls under a configured
API prefix and the response is not already JSON — a DRF-rendered error is
left untouched, and a non-API path keeps Django's normal HTML page. Which
paths count as "API" is `STAPEL_CORE["API_PREFIXES"]` (default `["/api/"]`,
matching how every fleet service already mounts its REST surface at
`.../api/...`) — a substring check against the full request path, override
it for an unusual mount.

The middleware ships inside `stapel_core.django.settings.COMMON_MIDDLEWARE`,
so every service on the shared settings preset gets it with no settings
change. A project that assembled its own `MIDDLEWARE` list by hand and
dropped it gets a new W-level system check instead of silence:
`stapel_core.error_pages.W001` fires when the URLconf mounts anything under
an API prefix but the middleware is not installed.

## [0.60.3] — 2026-09-05

### The first version that contains both 0.60.1 and 0.60.2

0.60.1 and 0.60.2 were cut from two branches off 0.60.0 and neither was
merged back. **0.60.2 therefore does not contain the 0.60.1 JWT
first-contact fix** — it is 0.60.0 plus the version-view change, and
upgrading to it from 0.60.1 silently re-arms the tombstone trap. Two fleets
worked around this by pinning `==0.60.1`, which cost them the version fix.
0.60.3 is the merge of both branches into main and the first release that
carries both changes at once; the pins can go back to a range.

Nothing new here beyond that merge. `shadow_rekey()`, the text comparison of
ids, create-first on first contact and `manage.py lift_tombstones` come from
0.60.1; the `-dirty` suffix parse in `build_info()` comes from 0.60.2. Both
entries below are unchanged and still describe what they always described.

### A release can no longer be cut from a side branch

The defect above is not a bug in any module, it is a bug in how a tag was
made, so the fix is a gate rather than a patch. `make release-check`, run
also by the publish workflow before it builds anything, refuses a tagged
commit that is not on `main` or that does not contain every existing `v*`
tag — `git merge-base --is-ancestor <tag> HEAD` for each of them. A release
branched off an older point now fails loudly at tag time, naming the tags it
would drop, instead of publishing a version that quietly goes backwards.

## [0.60.2] — 2026-09-05

### `/api/version/` stopped hiding a dirty build behind a clean-looking sha

A fleet's Makefile stamps `STAPEL_GIT_SHA` as `<sha>-dirty` when the image
was built from an uncommitted tree. The view read that env raw: the suffix
rode along inside `commit` and `commit_short` while `dirty` stayed `null` —
a build that was NOT clean read, to a walker or a deploy gate, as one with
no dirty information at all, which is indistinguishable from clean.

`build_info()` now parses a trailing `-dirty` off `STAPEL_GIT_SHA`:
`commit`/`commit_short` report only the sha, and `dirty` becomes `true`. A
sha stamped without the suffix reports `dirty: false` (a positive "this was
clean", not an absence). No `STAPEL_GIT_SHA` at all still reports
`dirty: null` — unstamped stays unstamped. `STAPEL_BUILD_DIRTY`
(1/true/yes/on), if a deployment sets it explicitly, overrides whatever was
parsed from the sha in either direction.

## [0.60.1] — 2026-09-04

### A first contact must not tombstone the person it is mirroring

Consumer mode (`JWT_CREATE_USERS_FROM_TOKEN=True`) materialises a local row
for a user it has never seen. Two first contacts race constantly — one page
fires `GET` and `POST` of the same resource in a tick, an upload step fires
two parallel POSTs — and both read `User.DoesNotExist`. One created the row.
The other then found that brand-new row by an alternate unique key and ran
the **shadow-row re-key** path on it: a path written for a service database
restored from before the person's issuer id changed, whose repair is to
DELETE the row and create it again.

Two things went wrong there at once, and the second is what made it
unrecoverable.

`pk` arrives as a `str` off the JWT claim; `existing_user.pk` is a
`uuid.UUID` for a UUID primary key. `UUID(x) != str(x)` is True in Python, so
the same id compared unequal and the repair ran on a row that needed no
repairing. The production logs say it plainly: `updating PK from X to X`,
with the two ids identical, 8 times in 24 h on one stand.

And the delete published a **fleet-wide deletion tombstone** — `tombstone.py`
does that from a `post_delete` receiver, on purpose, so that a deletion
cannot happen without one. `get_or_create_user_from_jwt` consults tombstones
before any claim, in every service. So a brand-new seller was locked out of
the entire fleet by the very code that mirrors them in, for the tombstone's
TTL (a week, derived from the refresh lifetime), while their session cookie
stayed perfectly valid and the auth service — issuer mode, which never reads
a tombstone — kept answering `GET /me/` with 200. Every other service
answered `401 {"detail":"Authentication credentials were not provided."}`,
which is DRF's phrasing for "nobody authenticated", not for "your token is
bad" — so from outside it read as a client that had dropped its credentials.

Three changes, because one of them alone would have left the trap armed:

- **Compared as text.** `str(old_pk) != str(pk)` — the same id is the same
  id whatever type it arrives as.

- **`shadow_rekey(uid)`** (`django/jwt/tombstone.py`) — a context manager the
  re-key holds around its delete, so the receiver can tell a row being moved
  onto a new id from an account being deleted. Keyed by uid and thread-local:
  a cascade that reaches ANOTHER user's row inside the block still tombstones
  that user, and a concurrent real deletion of the same uid is not covered by
  this one's suppression.

- **Create first, repair only on a collision.** The lookup that led to the
  destructive path now runs only when `create_user` actually collides, and
  only after re-reading the issuer id. The loser of a first-contact race gets
  an `IntegrityError` on the primary key, re-reads it, and returns the
  winner's row — it can no longer reach the repair at all. The repair is left
  for the case it was written for: a collision on an alternate key, i.e. the
  same person under a different local id.

### `manage.py lift_tombstones --issuer-check`

Cleans up after the versions that had the defect. Runs **at the issuer** (the
service whose database is the account store) because only the issuer can
answer "is this account actually alive?", and lifts the tombstones of uids it
still holds as active. The revocation namespace is fleet-wide, so one lift
there heals every peer, and consumers re-mirror the row on the uid's next
request — no cross-service call is made or needed.

Reports by default and changes nothing without `--apply`; `--issuer-check` is
required, because a lift without an issuer verdict is a way for a still-valid
token to undo a deletion. `--uid` (repeatable) names them explicitly when the
cache backend cannot enumerate keys.

## [0.60.0] — 2026-09-03

### comm Tasks: a retry ladder that waits, an idempotency key, and a reason

The Task primitive had retries in the sense that it called the handler
again. It did not wait between calls, it could not tell two callers apart
from one caller trying twice, and when it gave up it wrote a `repr()` into
a text column and told nobody.

Measured on a client fleet's stand, and this is the whole argument: **215
of 276 `moderation.screen` tasks parked FAILED**, every single one at
`attempts=3`, mean time from created to failed **0.87 seconds**. Three
calls against an unreachable provider inside one second, then a permanent
give-up. The retries never outlived the blip they were retrying; they
just tripled the request rate at the exact moment the far side was
struggling, and on a priced surface they tripled the bill for it. The
whole episode ran for twelve days behind an all-green dashboard, because
the module's fallback worked and nothing counted the fallback being used.

- **`comm/backoff.py`** — `retry_delay()` / `retry_ceiling()`, exponential
  with FULL JITTER. `2 ** retries` appears verbatim in three bus backends
  and in a fourth shape in the outbox relay, and not one of them jitters.
  Backoff spreads one caller's retries over time; jitter is the only part
  that spreads many callers' retries over each other, and it is the part
  everybody leaves out. Configured by `STAPEL_COMM["TASK_RETRY_BACKOFF_BASE"]`
  (2.0s) and `["TASK_RETRY_BACKOFF_CAP"]` (300s); base `0` restores the old
  instant retry, which is what a single-process test wants and nothing else.

- **`TaskRecord.not_before`** — a failed attempt now HOLDS the row instead
  of re-announcing it into the void. `execute()` declines to claim a task
  before its hold expires, so a redelivered announcement cannot spend an
  attempt the ladder has not reached yet. The delay lives in the record,
  not in a sleeping worker, so it survives a crash and a redeploy.

- **`TaskRecord.dedupe_key` + `start(dedupe_key=...)`** — while a task with
  that key is PENDING or RUNNING, a second `start()` returns the FIRST
  task's id and creates nothing (partial unique index; a lost race reads
  the winner rather than raising). The key is released on DONE/FAILED: this
  deduplicates work IN FLIGHT and does not pretend to remember forever that
  some payload once ran. A caller needing "exactly once, ever" owns a
  constraint on its own table — that is a business fact, and this is a
  journal.

- **`TaskRecord.failure_reason`** — `handler`, `unprocessable`,
  `no_handler`, `deadline_exceeded`. A metric label and a `GROUP BY`, which
  a `repr()` in a TextField is neither.

- **A handler raising `ValidationError` is parked on the FIRST refusal**,
  not retried to the cap. It decoded the payload, reached working code, and
  that code refused its VALUES; retrying reproduces the refusal exactly and
  bills for every reproduction. Actions have parked these since 0.53 — the
  primitive that actually calls the paid provider did not.

- **Metrics.** `comm_task_started_total`, `comm_task_completed_total`,
  `comm_task_retried_total`, `comm_task_failed_total{kind,reason}`,
  `comm_task_duration_seconds{kind}`. A give-up ALSO lands in
  `bus_dlq_total{topic="task.<kind>",reason=...}` rather than a fourth
  counter: a deployment already alerts on that series, and "work this
  system gave up on" is one question whether the work was an Action or a
  Task.

### `sweep_tasks` is now schedulable, and says so when it is not scheduled

The command has existed since the primitive shipped and on the fleet this
was written for it had **never been scheduled anywhere** — no service, no
beat file, no crontab. Nothing looked broken, because a failed task used to
re-announce itself instantly; the only casualty was `deadline_seconds`,
which quietly meant nothing in every deployment.

From this release that absence would be a REGRESSION: the sweep is what
wakes a held retry. Ship the backoff without the driver and every transient
failure becomes a task that reports "retrying" forever.

- **`django/taskstore/beat.py`** — `get_taskstore_beat_schedule()`, a splat
  a host merges into `CELERY_BEAT_SCHEDULE` (60s default, and the interval
  is a floor on the retry granularity, not a preference).
- **`stapel_taskstore.W001`** — fires in a process that runs beat without
  it, matched on the task NAME so a host that renamed the entry is not
  nagged. Warning, not Error: a fleet upgrades one service at a time.
- **`sweep_tasks` re-announces due retries** in addition to failing expired
  tasks, batched (`--batch`, default 500) so the sweep cannot itself become
  the burst the backoff exists to prevent. Never re-announces a task at
  `attempts=0` — that announcement is `start()`'s, and doubling it would
  run every freshly created task twice.

### Also

`TASK_EXECUTOR = "celery"` in a process without celery installed raised
`'NoneType' object has no attribute 'delay'` from inside an action
handler — a message naming neither the setting nor the missing package,
on a path whose failure mode is "no task ever runs again". It now raises
a `CommError` that names the knob.

### Migration

`stapel_taskstore.0002_task_retry_and_dedupe` — additive (expand): three
defaulted/nullable columns, one index, one partial unique constraint.
Nothing is dropped and no row is rewritten, so an old process and a new one
run against the same table during a rollout.


## [0.59.0] — 2026-09-03

### `GET <prefix>api/version/` — which build is this, asked from outside

A deployed service could not be asked what it was running. `/api/health/`
reports a `version`, and that version is `settings.APP_VERSION_NUMBER` — a
string read from a per-service `version.txt` that has said `0.1.0` in every
service of a client fleet since each was scaffolded. It answers "which
release of this service's own thin config wrapper", which nobody has ever
wanted to know, and says nothing about the libraries the wrapper is made of,
which is the only thing anyone asks. Two questions shared a field and the
useless one had it.

The question people actually ask is a claim about a LIBRARY: "is the fix in?",
"is this stand on stapel-search 0.7.0 or 0.3.1?". A fleet already answers that
from the inside — a client fleet's deploy gate reads `pip list`
inside every container to catch a service running two builds of itself, which
it does because that exact skew once made `/suggest` answer `degraded` with
every healthcheck green. What nobody could do was ask from OUTSIDE: a UX walker
measuring a stand, or an owner with curl, could not tell a fix that does not
work from a fix that was never deployed, so a coordinator's "I deployed X" was
unverifiable by anyone but the coordinator. Two walkers in a row lost a run to
it on the same stand.

`stapel_core.django.monitoring.version` answers the `stapel.version/1`
document: the commit and image tag the deployment stamped, the build time, the
Python/Django runtime, and the INSTALLED version of every `stapel-*`
distribution. It is mounted by `get_health_urls()` rather than being a second
thing to wire — an endpoint each service has to remember to mount is one that
some service will not have mounted on the day it is needed.

Nothing in it is declared:

- the library map comes from `importlib.metadata` in the running interpreter —
  what the process IMPORTED, not `requirements.txt` (which says what an image
  was built FROM, and the failure mode is a container not running the image
  that file describes) and not a settings constant (correct the day it is
  typed, plausible forever after);
- the build identity is the one thing a Python process cannot derive, so it is
  read from `STAPEL_GIT_SHA` / `STAPEL_IMAGE_NAME` / `STAPEL_IMAGE_TAG` /
  `STAPEL_BUILD_TIME` and reported as `null` when unset. An empty env var — a
  Dockerfile's `ARG GIT_SHA=` that nobody passed — is `null` too. An unstamped
  image says so; it never inherits a plausible value.

The document exposes the version numbers of open-source libraries on a surface
that already publishes its full OpenAPI schema. That is a deliberate trade:
`STAPEL_VERSION_ENDPOINT["PUBLIC"] = False` closes it to staff (404, not 403 —
a closed surface does not confirm it exists), and
`STAPEL_VERSION_ENDPOINT["LIBRARY_PREFIXES"]` widens it for a deployment that
vendors its own.

### Changed

- `get_health_urls()` returns a fifth pattern, `<prefix>api/version/`.
  Additive; nothing that mounted it before changes behaviour.
- The llms.txt budget rises 6400 -> 6800 for the four new surface entries,
  raised rather than fitted into by trimming intent lines.

## [0.58.0] — 2026-09-03

### Added

- `STAPEL_COMM["FUNCTION_TIMEOUTS"]` — per-function overrides of
  `FUNCTION_TIMEOUT`, by exact name or by longest matching prefix (the
  `FUNCTION_ROUTES` rule, applied to seconds). Resolution is explicit
  argument, then the named entry, then the global default; the number is
  resolved once in `call()` so nats, http and a custom transport cannot end
  up bound by different values.

  One global timeout is the wrong shape for a fleet whose Functions range
  from a dictionary lookup to a vision model. A live screening call measured
  ~3s; under the 5s default it is one slow model away from a `TimeoutError`,
  and a caller's response to a timeout is its fail-open branch — a screening
  call that quietly does not screen, produced by the timeout meant to bound
  it. Caller-side and keyed by name because over nats and http the caller's
  process holds neither the provider's registry entry nor its schema, so a
  slow Function has no way to tell a stranger that it is slow; the one thing
  a caller always has is the name it is about to call.

  An unset map changes nothing, so every existing deployment is unaffected.

## [0.57.1] — 2026-09-03

### An embedded library's admin bundle that `collectstatic` never saw

(Tagged first as `v0.57.0`, which never reached PyPI: one of the new tests
located core's own `static/` through the repo root, which is true of a working
copy and false of the wheel CI installs. The tag is left where it is rather
than moved; 0.57.1 is the first published build of this change, and the test
now resolves the directory through the imported package.)

Django finds a library's static files by walking `INSTALLED_APPS`. Half the
fleet's libraries are not apps: they are *embedded* — imported directly, no
models, no `AppConfig`, never listed. `stapel_attributes` is the archetype, and
it ships the per-kind config editor that `stapel_categories`' feature admin and
`stapel_forms`' form builder both mount on a `config` field.

Nothing walked it. The bundle was never collected, the widget's `<script>`
pointed at a URL that 404s, and the admin page rendered, saved and published
with the editor **absent** — a select with no way to type its options, an int
with no min/max, no traceback and no log line. The standing answer was for every
host to name every embedded library's directory in its own `STATICFILES_DIRS`:
a rule enforced by memory, once per service per library, forgotten everywhere
except the one host where somebody noticed the missing widget.

- `get_staticfiles_dirs(BASE_DIR)` now returns the service's own `static/`
  first, then **every installed `stapel_*` package that ships one** — sorted by
  package name, de-duplicated by real path. Hosts name nothing;
  `include_embedded=False` opts out.
- New `stapel_core.staticfiles`: `embedded_static_dirs()`,
  `embedded_static_packages()`, `reset_cache()`.

Discovery rather than a registry, because an entry point or an opt-in list has
to be remembered at exactly the moment the `STATICFILES_DIRS` line had to be
remembered — it moves the forgetting instead of removing it. A walk cannot miss
a library that is installed.

It imports nothing, which is what lets it live in a settings module: one
`os.scandir()` per `sys.path` entry catches both packages on the path (wheels,
vendored checkouts) and `*.dist-info` directories (editable installs, whose code
is elsewhere), then `importlib.util.find_spec` locates each without executing
it. ~0.7 ms cold on a 73-package environment, memoised per `sys.path`.

### `stapel_core.static.W001` — the bundle that is there and unreachable

New system check (tag `staticfiles`): a `stapel_*` package that is not an
installed app ships static files the finders cannot resolve. It exists because
`get_staticfiles_dirs()` is not the only way a host writes `STATICFILES_DIRS`,
and because this failure is invisible in a browser and silent in the logs.
Warning, not Error (§3.7: the service runs; one admin editor does not).

It walks shipped files rather than mounted widgets' `Media` on purpose —
`ConfigEditorWidget` declares no `Media` at all, so a `Media` crawl would have
reported the broken deployment clean.

`stapel_forms.W004` is the host-specific ancestor of this check (it tests one
hard-coded path, `stapel_attributes/attributes-admin.js`). It is left in place
and untouched: both are silent once the mechanism is in, so the overlap costs
nothing in a healthy deployment, and stapel-forms keeps working against older
cores. It can be retired in that module's own release.

## [0.56.1] — 2026-09-03

### The menu opened on a phone and hung off the side of it

0.56.0's disclosure works on touch; at 390px the panel it opens did not fit.
The header row does not wrap, so the `Services` button is pushed to the edge
of the screen, and a 280px panel left-anchored to it clips the service names
and puts every `Admin` / `API` link outside the viewport — the switcher opens
and is still unusable. Seen on the live stand's `/recordings/admin/`, in a
browser, at an iPhone viewport.

- `.stapel-nav` wraps (`flex-wrap: wrap`) instead of overflowing;
- below 767px the panel anchors to the button's **right** edge and sizes to
  `width: max-content` capped at `calc(100vw - 32px)`, so it opens inwards.

All eight services and both links per row now fit inside 390px.

## [0.56.0] — 2026-09-03

### The service switcher opened on hover, so on a phone it did not open

0.55.0 made sure the cross-service switcher is *there*. It did not make it
reachable. The menu was a `<div>` with a `<button>` that had no handler and a
panel shown by `.stapel-dropdown:hover` — hover being the only way in. A
touch device has no hover state to enter: on a phone or a tablet the button
is inert, and the eight services behind it are unreachable from the admin
header. On a desktop it opened, but the button drew itself at
`rgba(255,255,255,0.1)` on the header — a control most people never saw.

### A disclosure, not a hover trap

Both header menus — `Apps` and `Services`, the two instances of the same
pattern — are now `<details>` / `<summary>`:

- **tap, click, Enter and Space all open it**, and all of that is the
  browser's own behavior, so it works with JavaScript off;
- `aria-expanded` on the `<summary>` is rendered `false` and synced by a
  small inline script on `toggle`, which also closes the sibling menu,
  dismisses on `Escape` (returning focus to the summary) and on an outside
  click — enhancement only, never the mechanism;
- `:focus-visible` rings on the summary and on every link inside the panel:
  the whole list is operable by keyboard alone;
- the button now draws a `1px solid currentColor` border over a
  `color-mix(currentColor 18%)` fill. Both derive from `--header-link-color`,
  the color the admin already guarantees to be readable on the header, so the
  affordance is visible in the light and the dark theme without a second
  palette or a new design language.

The panel also gained `max-width: calc(100vw - 24px)` so a 280px menu cannot
push a phone viewport sideways.

Covered by `TestDropdownDisclosure` in `tests/test_nav_modules.py` — the
disclosure elements, the aria wiring, the absence of the hover-only rule, and
the dismissal script, asserted against the rendered template.

## [0.55.0] — 2026-09-02

### The admin lost its way between services, and every gate said green

An owner opened a service's admin on a live split deployment and found no way
to reach any other service's admin. Nothing had crashed. Nothing was silenced.
`manage.py check` was clean, the deploy was green, and the service switcher
was simply not there.

The cause is a fallback doing its job too well. AS-4 took the service list out
of the framework — a hardcoded `STAPEL_SERVICES` in `core/config.py` was
policy living in a mechanism — and made it deploy-config, seeded by
`stapel-create-project` and appended to by `stapel-new-service`. Correct. But
the fallback for "no registry configured" is the **monolith** answer: one
implicit service derived from `URL_PREFIX`. A deployment that predates the
generators, or whose env was rebuilt without the key, therefore reads as a
monolith — and a one-entry list also collapses the "All Services" section, so
the switcher does not render empty, it does not render at all. The framework
had no way to tell "this really is one service" from "this deployment's
registry went missing", and it guessed the reassuring one.

### `stapel_core.nav.E004` — ask the deployment to agree with itself

The deployment already declares its own topology in a second place: the
**mount** registry. An `external` mount is, by definition, a sibling service
behind the same proxy. So the check is not a guess about `URL_PREFIX` shapes:

```
ERRORS:
?: (stapel_core.nav.E004) STAPEL_SERVICES is not set, but this deployment
   declares sibling services behind the same proxy (auth/). The admin service
   switcher is therefore rendering the single-service monolith fallback —
   from this service's admin there is no link to any other service's admin.
```

- fires only when the nav registry is undeclared **and** the mount registry
  names a sibling that is not this service (the auth service's own external
  `auth` mount points at itself and proves nothing);
- a true monolith sets `STAPEL_AUTH_SERVICE_PREFIX = ""`, declares no
  external mount, and stays clean;
- `STAPEL_SERVICES=[]` — what the generator seeds before the first
  `stapel-new-service` — counts as undeclared, and so does the env-JSON
  string `"[]"`, which parses to an empty list and renders no navigation
  block at all;
- a malformed registry defers to E001 and an unparseable mount registry to
  `stapel_mounts`: one misconfiguration, one error.

New public helpers behind it: `nav.services_declared()` and
`nav.sibling_prefixes()`.

## [0.54.1] — 2026-09-02

### The event store had no way to say "these two keys are one person"

`user.merged` is a fact about identity: an anonymous guest proved it owns an
existing account, and the guest row is deleted. Every consumer that owns rows
keyed by the guest re-parents them onto the survivor. Consumers whose rows
live in this store could not.

The store's contract was append / query / rollup / purge — no update. So
re-parenting history meant read-all, append-under-the-new-key, purge-the-old:
three calls with no transaction spanning them, driven by an at-least-once
consumer. Interrupted between the append and the purge, that sequence leaves
one person's history counted TWICE, under both keys, forever, in a store whose
entire job is arithmetic. stapel-analytics looked at that trade, declined it,
and shipped 0.2.0 with the gap documented and pinned by a test — the right
call, and the reason this release exists.

### `eventstore.rekey()` — the one mutation an append-only store gets

```python
eventstore.rekey("analytics",
                 field="user_hash",
                 from_value=hash_user_id(guest_id),
                 to_value=hash_user_id(survivor_id))
```

Three properties, each of them the reason a hand-rolled version is not an
equivalent:

- **Atomic.** Every matching row moves in one transaction or none does. A
  partial re-key is the double count with extra steps.
- **Idempotent.** The second delivery moves 0 rows, because nothing reads
  `from_value` any more. No dedup table, no consumed-event ledger.
- **Silent.** It emits no event and appends no row. A re-key is bookkeeping
  about a fact another service already announced; announcing it again is how
  a consumer loop starts. Asserted directly by
  `test_rekey_emits_nothing_and_appends_nothing`.

`field` resolves the way a filter key does — an identity column
(`project`/`task`/`container`) when it names one, otherwise a payload key —
and `filters` narrows the population with the same `_apply_filters` that
`query` and `purge` use, so "the rows this moves" and "the rows a caller can
see" are one sentence rather than two implementations of it.

On an identity column it is a single `UPDATE`. On a payload key it is a
read-modify-write inside one transaction, because there is no engine-neutral
"set one JSON key" expression in the ORM (`jsonb_set` is Postgres,
`json_set` is SQLite) and this backend serves both. The batching bounds
memory only; the transaction is what bounds correctness. Each round re-takes
the FIRST page rather than paging forward — a moved row no longer matches, so
the set shrinks by a page per round and the walk cannot skip a row a
concurrent writer landed behind a cursor.

Refused rather than guessed at: a `None` on either side (`"the rows with no
subject"` is not a subject, and "move this subject to nobody" is `purge`,
which returns an erasure count, not a move count), and an empty `field`.
A self-merge returns 0 without touching the store — a consumer often cannot
tell one from a real merge without a round trip, and 0 is the honest answer.

### `RekeyUnsupported`, not a silent fallback

`EventStore.rekey` has a default, and the default raises. A backend written
against the pre-0.51 contract is still a valid `EventStore`; it simply cannot
answer this. Saying so beats a no-op that reports success for work nobody
did — and beats the facade quietly performing read-append-purge on the
backend's behalf, which is precisely the failure the primitive was added to
remove. `rekey_supported(backend)` is the check, asked by identity against
the base method (same reasoning as `purge_accepts_filters` asking by
signature): a third-party store that never heard of the question gets the
right answer, and the answer changes the moment it overrides the method.

No migration: the primitive rewrites existing columns and adds none.

### Also fixed: `stapel_core.django.sites` was missing from the wheel

Caught by this release's own CI, on a rebase that dropped one line of
`[tool.setuptools] packages`. The package list is explicit (flat layout), so
a subpackage that is not named in it is tracked in git, importable from a
checkout, present in an editable install — and simply absent from the built
wheel. Every gate that runs against the source tree stays green; only an
install from the artifact fails, and it fails at import.

0.54.0 was tagged and never published because of it. The wheel is now
asserted to contain the module before the tag moves.

## [0.53.0] — 2026-08-30

### One malformed id could stop a partition forever

A fleet audit found 27 action handlers across 12 libraries passing a payload id
straight into a queryset. `AUTH_USER_MODEL.id` is a UUID, so
`filter(user_id="not-a-uuid")` raises `ValidationError` inside
`UUIDField.to_python` — and `ValidationError` is not a `ValueError`, so the
`except (ValueError, TypeError)` guard the consumers that *did* guard had
written never caught it.

At-least-once delivery does the rest: the handler raises, the broker
redelivers, the handler raises again. One malformed payload becomes an
unbounded retry loop that blocks every event behind it, and no amount of
retrying can repair a value no field can coerce. The handler is not at fault.

Patching 27 call sites would have left the class alive. This is the floor under
all of them, and under every consumer written after today.

### `deliver_to_subscribers()` — the one place both dispatch paths run handlers

`deliver()`'s in-process branch and `manage.py consume_actions` now share it,
so a monolith and a bus deployment cannot have different poison-pill semantics.

It separates two failures that look identical to a broker:

- **transient** (the DB was down, a peer timed out) — returned, raised as
  `ActionDeliveryError`, redelivered. Redelivery *is* the repair.
- **unprocessable** (`ValidationError`) — parked: counted in
  `bus_dlq_total{reason="unprocessable"}`, logged at ERROR with the action, the
  `event_id`, the handler and the values the field refused, then acked.

`bus.dlq.REASONS` gains `"unprocessable"`, so `declare_topics()` creates the
series at zero and an alert on it has a subject before anything fails.

**The convention this establishes: `ValidationError` is never a retry signal.**
A handler with a genuinely transient condition must raise something else — a
`RuntimeError` subclass naming it (the fleet's `MergeTargetNotReady`).
`IntegrityError` stays retriable: it usually means the event is *early*.

### Parking is loud, because a parked handler did not do its work

The worst instance of ack-and-drop is a GDPR erasure handler quietly not
erasing. So a park is a countable, alertable series rather than a swallowed
exception — and it receipts nothing: stapel-gdpr's orchestrator counts
receipts, so a refused erasure leaves its part open to time out loudly instead
of the fleet believing a person's rows are gone. That consequence is pinned by
a test, not left to be discovered.

`STAPEL_COMM["UNPROCESSABLE_PAYLOAD"]` = `park` (default) | `raise` restores
the old stop-the-line behaviour for a deployment that wants it.

## [0.52.1] — 2026-08-30

`v0.52.0` never reached PyPI: the version was bumped without re-running `make
contract`, so `docs/capabilities.json` still said `0.51.0` and the contract
gate failed the release. Same code, regenerated artifacts.

## [0.52.0] — 2026-08-30

### An app that only knows deletion strands the rows a merge re-parents

stapel-auth 0.30.0 added `user.merged`: a guest account folded into a survivor
on sign-in. It is the opposite instruction to `user.deleted` on exactly the
same tables — re-parent these rows, do not erase them — and at the time of
writing four libraries in the fleet subscribed to it while sixteen subscribed
only to the delete half.

Those sixteen are not neutral about a merge. They have a silent wrong answer
for it: the merged user's wallet, profile, prompt log or listing keeps pointing
at an id that can no longer sign in — invisible to the survivor, and never
erased, because no erasure was ever requested for it. Nothing raises, nothing
retries, nothing is logged. Every one of those libraries' test suites is green,
because the handler that is missing is the one nobody wrote a test for.

### `stapel_core.lifecycle.E001` — the check (tag `stapel_lifecycle`)

An adoption check in the sense of `django/adoption_checks.py`, and the first
whose premise is a **subscription** rather than a setting: an app that
registered a `user.deleted` handler and no `user.merged` handler fails
`manage.py check` at Error level, named, with the missing action named.

`LIFECYCLE_PAIRS = {"user.deleted": "user.merged"}` is the table and the
extension point.

The check never demands a merge *policy* — summing two wallets, keeping the
survivor's profile, re-pointing rows, or holding nothing that survives a merge
are all the library's call. Silence is the finding, so an explicit no-op is a
green answer:

```python
@on_action("user.merged")
def handle_user_merged(event):
    """No per-user rows here — nothing to re-parent."""
```

It is worth the line: afterwards "this module holds nothing that survives a
merge" is a fact someone wrote down instead of an absence a reader has to
prove.

### `register_gdpr_owner` stamps the library that asked

The `user.deleted` subscriber a gdpr owner gets is a closure built inside
`stapel_core.gdpr.owners`, so its `__module__` names core. Un-stamped, every
gdpr owner in the fleet would have been charged to `stapel_core` and the check
would have named the one package that cannot fix it. The three closures now
carry `stapel_handler_module`, taken from the calling frame — the library's own
`AppConfig.ready()` — and the finding says `stapel_calendar`.

## [0.51.0] — 2026-08-30

### One build, one backend, one user base — N hosts

A product wanted a second brand on a second domain: same catalogue, same
accounts, same containers, a different name and palette. Nothing in the core
could answer "which site is this request for", so the honest options were a
second image with the brand baked in at build time, or a fleet fork. Both are
the same mistake with different blast radii.

`stapel_core.sites` is the third option: **one registry, read once, and every
host-shaped answer derived from it.** `ALLOWED_HOSTS` and
`CSRF_TRUSTED_ORIGINS` (`django/settings.py`), the WebSocket origin allowlist
(`django/jwt/ws_origin.py`), the `return_to`/`redirect_after` allowlist in
stapel-auth, the certificate and `server_name` lists a deploy script writes,
and the storefront's brand — all one list. That is the point of the release,
not the endpoint: four hand-maintained lists that can disagree about one
hostname is exactly how a second brand ships unable to log in, with every list
looking correct on its own.

```json
{"sites": [{"host": "example.com", "aliases": ["www.example.com"], "primary": true,
            "locale": "ru", "brand": {"key": "acme", "name": "…",
            "theme": "acme", "logo": "/brand/acme/logo.svg", "legal": {…}},
            "seo": {"index": true}}]}
```

`STAPEL_SITES` (a setting), `STAPEL_SITES_FILE` (a path — the fleet ships
`/etc/stapel/sites.json`, which nginx and certbot read before Django exists) or
`STAPEL_SITES_JSON`. The parse half is pure Python and imports no Django, so a
settings module — which runs before `django.setup()` — and a deploy script can
both use it.

**Empty is the normal case.** A single-host deployment declares nothing,
`STAPEL_HOST` keeps deciding, and no service has to grow a registry to keep
working.

### `return_to` is now a parse, not a `startswith`

`registry.is_site_origin(url)` is the allowlist a redirect parameter is judged
against: `urlsplit`, scheme must be `https`, netloc must equal a host or alias
exactly. `https://example.com.attacker.test` starts with a registered host and is
somebody else's site; `http://example.com` is the right host over the wrong
scheme; `https://attacker.test/?x=example.com` merely mentions one. All three are
refused. This is the mechanism stapel-auth 0.30.0 hangs its
`_sanitize_redirect_after` on, so open-redirect stops being a rule each
service re-implements from memory.

### `GET /<auth-prefix>/api/v1/site/` — the storefront's first request

The image is one image; the brand cannot be a build-time constant. The SPA
asks who it is at runtime and gets the name, logo, theme, locale, legal lines
and SEO stance for the `Host` it arrived on. `AllowAny`,
`authentication_classes = []` (a stale cookie must not turn a brand lookup into
a 401), `stapel_anonymous_access = ANONYMOUS_ALLOWED`, and
`Cache-Control: public, max-age=300` — the answer depends on the `Host` and on
nothing about the visitor, which is what makes an anonymous storefront
cacheable. Mounted through `get_site_urls()`, so the address is identical in
every fleet.

An unknown host answers `matched: false` with the **primary** site's brand: a
deployment has a default brand and a blank first paint is worse than a
fallback one.

### The invariant the whole thing rests on: cookies stay host-only

`stapel_core.sites.E003` is security-critical (no blanket
`SILENCED_SYSTEM_CHECKS` line can mute it) and fires when `JWT_COOKIE_DOMAIN`
is set while the registry spans more than one registrable domain. Setting it
there is not merely useless — a `Domain=example.com` cookie is never sent to
`example.org`, and no setting changes that — it is **cookie-tossing**: scoping a
session cookie to a domain instead of a host lets any subdomain of that domain
write a cookie the apex accepts as its own session. One account spans both
brands; the *session* is per-host, first-party, and that is a feature.

Alongside it: `E001` (the registry does not parse — the exact rule that failed
is the finding), `E002` (more than one site and not exactly one `primary`),
`W001` (`STAPEL_AUTH["FRONTEND_URL"]` names a host outside the registry, so
links minted by a worker land off-fleet).

### A broken registry never crashes a settings module

`django/settings.py` catches the parse failure and boots single-host. A
settings module is the one place a system check cannot speak: a raise there
takes `manage.py check` down with it and the operator gets a traceback where a
finding should have been.

## [0.50.0] — 2026-08-28

### 0.49.0 counted the DLQ into a process nothing could scrape

The counter was right and unreachable. A consumer, an outbox worker and the
function server are exactly the processes that park events — and none of them
serves HTTP, so `/api/metrics/` does not exist for them and no scrape config
can point at them. `bus_dlq_total` incremented where nothing could read it,
which is monitoring that cannot report: indistinguishable from healthy, and
the same shape as the outage it was added for.

Found by a deployment agent that refused to write the alert rule, correctly,
on the grounds that its subject could not exist.

### `serve_metrics()` — a listener for processes that serve no HTTP

`STAPEL_OBSERVABILITY["EXPORTER_PORT"]` (and `EXPORTER_ADDR`, default
`0.0.0.0`). **Off unless set** — a worker that opens a port nobody asked for
is a surprise, and in some deployments a security finding. Started by
`BaseBusConsumerCommand` and by `serve_functions` before either enters its
loop.

It serves `facade_exposition()` — the same text `/api/metrics/` serves — so a
worker's metrics are not a second dialect a scrape config has to learn.

It never raises. A worker must not fail to start because its metrics port is
taken; it logs the bind failure and carries on doing the job it exists for.
Port `0` is honoured as "any free port" rather than read as "off", which is a
distinction a falsiness check gets wrong and a test caught.

### The series now exists before anything fails

`declare_topics()` creates `bus_dlq_total` at zero for each subscribed topic
at consumer startup. Without it the counter does not exist until the first
event is parked, and `rate(bus_dlq_total[15m]) > 0` over a series with no
samples never fires — an alert with no subject, which is the very failure
this metric was introduced to end.

### `event_type` is no longer a label — BREAKING for anyone already querying it

It is unbounded: every event type a deployment ever publishes would become its
own series. It stays in the log line beside the traceback, where a human is
already looking. The labels are now `{topic, reason}` — the two things an
alert routes on. 0.49.0 shipped hours ago and nothing consumes the metric yet,
so this is corrected now rather than carried.

## [0.49.0] — 2026-08-28

### A dead-letter queue nobody counts is a place work goes to be forgotten

The second half of 0.48.0's outage. Eight login codes were parked in the DLQ
between 2026-08-25 08:52 and 2026-08-27 20:32 UTC — eight people who asked for
a code and never got one. Every one of them was logged at ERROR. The
containers reported "Up", the HTTP layer kept answering "Verification code
sent successfully" because publishing to the bus really had succeeded, and it
ended when a human happened to look.

The signal existed the whole time. **Nothing counted it, so nothing could
alarm on it.** DLQ depth is the most load-bearing number a bus deployment has,
and it was the one number nobody had, because parking an event was a handful
of lines inside each backend's retry loop and every backend spelled it
differently.

### `stapel_core.bus.dlq.record_parked()`

One function, called by every backend at the moment it gives up on an event.
It increments `bus_dlq_total` — **alert on a non-zero rate; that is work being
dropped on the floor** — labelled by `topic`, `event_type` and `reason`, and
logs the giving-up in one consistent shape.

`reason` separates the two ways an event lands here because they need
different answers: `handler` is code that failed on a message the bus
understood, `undecodable` is a message it could not read at all — a
producer/consumer format split, not a handler bug.

The traceback is not traded away for a tidy line: it is how this outage was
actually diagnosed, so `record_parked` attaches it whenever it is called from
inside an exception handler, and the per-backend `logger.exception` calls it
replaces are gone rather than left to double-log.

Wired into `kafka`, `nats` and `redis_streams`. A backend that parks an event
without calling this is invisible in exactly the way the outage was, and
`MODULE.md` now says so for anyone writing one.

### Notes

Recording never raises. The caller is already on a failure path, and a
metrics backend that is unavailable must not turn a parked event into a crash
that loses it entirely — there is a test that asserts precisely that.

## [0.48.0] — 2026-08-28

### A retry that reuses the dead connection is not a retry

A client stand, 2026-08-26 21:58 UTC: the database dropped the notifications
consumer's idle connection. Every event after that failed with
`InterfaceError: connection already closed` — for 46 hours, into the DLQ, while
the container reported "Up 3 days" and the HTTP layer kept answering
`{"message": "Verification code sent successfully"}` to every OTP request,
because publishing to the bus really did succeed. Nobody logging in could get
a code, and nothing in the system contradicted the claim that codes were sent.

The Kafka consume loop already wrapped each handler call in three retries with
backoff. They could not help: **all four attempts reused the same dead
socket**, so retrying was structurally incapable of changing the condition it
was retrying. Nothing in the loop ever reset the connection, which is why one
idle drop became a permanent outage rather than one lost event.

### `stapel_core.django.db` — hygiene that measures

`close_stale_connections()` and the `worker_db_lifecycle()` context manager.
Long-lived non-request workers now start every unit of work on a connection
known to answer.

`close_old_connections()` alone would not have fixed this, and that is the
whole reason a new primitive exists. It closes a connection that already
errored or aged out; a connection the *server* killed while the worker sat idle
has done neither, so it survives that call and the failure lands on the next
event instead. `close_stale_connections()` keeps that behaviour and adds a
probe — `is_usable()`, one round trip — so the answer is measured rather than
assumed. A probe that raises counts as unusable; a connection inside an atomic
block is never touched (closing it would discard the transaction, a worse
outcome than the stale connection this exists to fix).

### Applied to every long-lived loop, not only the one that broke

The NATS backend and the function server already called
`close_old_connections()` per unit of work. The Kafka path did not — the guard
existed in some places and not others, and the outage happened where it was
missing. Fixing only Kafka would have left the same door open elsewhere, so
the sweep found a third loop with no guard at all:

- `bus/backends/kafka.py` — inside the retry loop, so each attempt can differ
  from the last one.
- `bus/backends/redis_streams.py` — **had no connection hygiene whatsoever**;
  same retry loop, same defect, simply not yet hit in production.
- `bus/backends/nats.py` — upgraded from the non-probing version.
- `django/management/commands/serve_functions.py` — same, for a server that is
  idle between calls for hours.

`MemoryBus` is deliberately excluded: it drains a queue in the publisher's own
process and returns, so it inherits that process's connection lifecycle and
never sits idle holding one.

### Notes

The test suite proves the ordering (`hygiene, handler, hygiene, handler`), and
that assertion goes red against the pre-fix loop at index 0 — the inversion
control for the whole change. It uses a controllable probe rather than a real
connection on purpose: this suite runs on sqlite, whose backend defines
`is_usable()` as an unconditional `return True`, so a "real connection" test
here would be green on a mechanism that never ran.

## [0.47.0] — 2026-08-26

### A truthful answer to the wrong question is worse than silence

0.46.0 fixed the verification drops and its audit named six more calls with the
same shape, deliberately left for their own release. This is that release.

**The shape is not "the function returned nothing."** Django's `cache.delete`
returns `False`, not `None` — so it was never the absence of a return value
that hid the defect. The return was a *truthful answer about a key that module
never writes*, which is no evidence at all about the record the caller meant. A
truthful answer to the wrong question looks like information, which is exactly
what makes it worse than silence.

Four of the six said even less than that. `lift_tombstone`,
`unblacklist_user`, `remove_from_blacklist` and `clear_all` returned `True` for
**"the call did not raise"** — one value for "removed it", "there was nothing
there", "it is still readable" and "the store never answered".

### One vocabulary, in `stapel_core.core.drop`

`DropOutcome` and `DropReport` moved out of `verification.grants` (which
re-exports them, unchanged, so `stapel_core.verification` imports keep working)
into `core/drop.py`, with `measured_drop` / `drop_cache_key` / `measured_clear`.
A second enum per module would fold the facts back together at the seam.

`DropOutcome` gained a fourth member:

* `UNAVAILABLE` — the store could not be reached, so **nothing is known** about
  the record. Not a removal, and not evidence of absence either. The same fact
  `CodeOutcome.UNAVAILABLE` and `StoreUnavailable` already name for reads.

Everything but `DROPPED` is logged, naming the namespace the key was computed
under, so a caller who ignores the return value still cannot obtain a quiet
no-op. `DropReport` stays falsy unless `DROPPED`.

### Fixed — what each verb now returns, and how it is measured

| Verb | Was | Now |
|---|---|---|
| `django.jwt.tombstone.lift_tombstone(uid)` | `True` if it did not raise | `DropReport` — read, delete, read back, against the fleet revocation namespace |
| `django.jwt.authentication.unblacklist_user(uid)` | `True` if it did not raise | `DropReport`, same namespace |
| `core.token_blacklist.TokenBlacklist.remove_from_blacklist(jti)` | `True` if it did not raise | `DropReport`, same namespace |
| `core.token_blacklist.TokenBlacklist.clear_all()` | `True` if it did not raise | `DropReport`, measured with a probe |
| `verification.codes.OneTimeCodeStore.discard(id)` | `None`, swallowing `StoreUnavailable` | `DropReport`; the outage is now `UNAVAILABLE` |
| `verification.codes.OneTimeCodeStore.unblock(id)` | `None` | `DropReport` |
| `django.mandate.invalidate_mandate_cache(user_id)` | `None` | `DropReport` (+ `absence_is_normal=` for the broadcast path) |
| `verification.policy.invalidate_policy_cache(user_id)` | `None` | `DropReport` — **namespace move deferred, see below** |
| `django.workspaces.invalidate_membership_cache(ws, user)` | `None` | `DropReport` (found in this sweep, same shape) |

**`lift_tombstone` is the costly one, which is why it is first.** The operator
calling it is restoring a **wrongly deleted user**. A `True` that lifted
nothing told them the person was back while that person stayed locked out of
every consumer-mode service in the fleet, with nothing anywhere saying
otherwise. `NOT_FOUND` there does not mean "admitted": it means nothing was
tombstoned under *this* deployment's revocation namespace, and the peer holding
the tombstone still refuses.

**`unblacklist_user` was the same shape in the same key space.** Its sibling
`blacklist_user` has documented since 0.39.0 that "a caller that ignores the
result cannot tell a ban from a no-op"; the concern was simply never carried to
the delete path.

**`clear_all` genuinely cannot read back what it removed** — there is no key to
re-read and nothing enumerates what was there — which is precisely where `True`
for "did not raise" is most comforting and least true. It now writes a probe,
clears, and reads the probe back, so it measures the one thing that *is*
measurable: whether the clear reached the namespace this library writes.
`STILL_PRESENT` on a backend whose `clear()` is a no-op, `UNAVAILABLE` on one
that does not retain what it is given (a dummy backend, where a clear can never
be verified at all). It does **not** claim that only revocation keys were
removed, and says so.

**`OneTimeCodeStore.discard` swallowed `StoreUnavailable`**, so "the store was
down", "there was nothing to discard" and "dropped" were one value — in the
module whose own header insists absence and wrongness are different facts. It
still does not raise (a discard is usually the best-effort tail of some other
operation), but the outage is now in the return value and in the log, which is
the difference between best-effort and unknowable.

### Documented — `OneTimeCodeStore` is service-local on purpose

Recorded rather than left as an accident of history: this store stayed on
`django.core.cache.cache` when 0.45.0 moved challenges, grants and tokens onto
the fleet namespace, and that is correct. **Both halves of a one-time code
happen in one service** — the same service issues, delivers and checks it; what
must travel is the *outcome*, and the grant does. Fleet-sharing it would
publish a hashed bearer credential to every peer, make the per-identifier
attempt budget and block shared state a peer could exhaust or clear, and stop
the send-rate window being a property of the service that sends. The reports
these verbs return carry `namespace="service-local:<KEY_PREFIX>"`, so the scope
is visible rather than assumed. The same reasoning, written out, applies to the
mandate cache: each peer caches its own answer and drops it from the same
fleet-wide revocation broadcast.

### Deferred — the policy cache's namespace is a wire format

`verification.policy` is the last part of `stapel_core.verification` still on
`django.core.cache.cache`. Invalidating a policy in the auth service therefore
does **not** invalidate it in the peer that enforces it, which keeps the stale
answer for `POLICY_CACHE_TTL` (60s) — self-healing, bounded, but a user who
turns a scope ON can be unprotected in a peer for up to a minute.

Moving it onto `fleet_cache` is a **wire-format change between peers**, exactly
as `GRANT_NAMESPACE` was: two peers on different sides of the change both read
a cache neither writes. So it is not bundled into an otherwise additive
release. `invalidate_policy_cache` now reports `namespace="service-local:…"`,
which makes the gap visible in the return value instead of invisible in a
`None`; `tests/test_drop_reports.py::TestPolicyInvalidationMeasures` pins the
stale peer copy so the deferral cannot be forgotten.

### Fixed — a workspaces outage was rendering as 403, not 503

Reported during this sweep by the stapel-forms owner, verified against 0.45.0,
and the same family: "did not raise" read as "answered no".

`django.workspaces.require_capability` logged a `FunctionCallError` and
returned `None` — a **denial** — when the provider had rendered no verdict at
all; `_require_capability_fallback`'s membership lookup swallowed
`WorkspaceLookupUnavailable` besides. Downstream, a consumer's authorization
layer had an `unavailable → 503` branch that **could never fire**: a workspaces
outage produced 403, indistinguishable from a genuine refusal, and an operator
watching had nothing to tell the two apart.

Now there are three answers, never two: a membership, `None` (a verdict), or
`WorkspaceLookupUnavailable` (the question could not be asked). `strict=False`
restores the old shape for a soft, non-authorization caller — but it is not the
default, because the default is what the caller who never thought about it
gets. `require_role`'s default flipped to `strict=True` with it, for the same
reason; `get_membership` keeps `strict=False` because it is a *reader* with
legitimate non-authorization callers, and its docstring has said since 0.31.0
that anyone rendering its `None` as 403 must ask for strict.

**For the stapel-forms owner:** `test_a_workspaces_outage_still_renders_403_not_503`
is expected to go **red** against core 0.47.0. That red is the signal the fix
landed, and the caveat published in every capability entry's `gates.behavior`
("a 403 means either not-granted or no-verdict") can come out of the contract.
Publishing it there rather than leaving it undocumented is why this got fixed
at all.

### Tests

`tests/test_drop_reports.py` (24). Each verb is exercised in the shape that
made the old return useless: a record written under ONE namespace and dropped
under another — two fleets, or two services sharing one store — or a store that
cannot answer. The proofs that the old return said nothing were run against the
0.46.0 bodies verbatim before deleting them: `old_lift_tombstone` returns
`True` across a namespace mismatch while `is_user_tombstoned` still answers
`True`; `old_clear_all` returns `True` on a backend that ignores `clear()`;
`old_discard` returns `None` whether the store worked or was down;
`plain_cache.delete("a-key-nobody-wrote")` returns `False`, the truthful answer
to the wrong question. On 0.46.0 the new file does not import at all.

`tests/test_workspaces_capability.py` carries the no-verdict pair
(`test_a_provider_that_raised_is_not_a_denial`,
`test_a_membership_lookup_with_no_verdict_is_not_a_denial`) in place of the old
`test_remote_failure_is_fail_closed_and_not_cached`, which asserted the defect.

Log assertions attach a handler to the module's own logger rather than using
`caplog`: whether caplog observes anything depends on the host's LOGGING
config, and a log assertion that silently observes nothing is the same genre of
defect as the delete under test.

Suite 3220 passed.

## [0.46.0] — 2026-08-26

### A delete that removed nothing looked exactly like a delete that worked

`stapel_core.verification` exported `create_challenge`, `get_challenge` and
`complete_challenge` — and nothing that **drops** a challenge. So a consumer
testing the expired-challenge path had to reach around the module: into the
private `grants._cache()`, or straight at `django.core.cache.cache` with a
hand-computed key.

stapel-auth 0.28.0 took the second road and **published nothing**. Its test
simulated an expired challenge by deleting the key through the plain cache.
When core 0.45.0 moved challenges, grants and tokens onto the fleet-wide
namespace, that delete began computing
`<service>:1:stapel:verification:challenge:<id>` while the module reads
`stapel_verification:1:…` — it removed nothing, and there was no way to tell.
The test's setup silently did nothing and its assertion "verified" an
emptiness that had never been created. The release died on it.

The consumer patched its own helper. The seam stayed private, so the next
consumer was going to make the same mistake.

**The lesson is not "there was no delete function".** It is that a delete which
removed nothing was indistinguishable from one that worked.

### Added — the terminal verbs, and they report what they did

| Verb | Removes | Returns |
|---|---|---|
| `drop_challenge(challenge_id)` | the challenge | `DropReport` |
| `drop_verification_token(token)` | one stateless `X-Verification-Token` | `DropReport` |
| `revoke_grants(user_id, scopes)` | that user's grants for those scopes | `list[DropReport]`, one per scope, in order |

All three are exported from `stapel_core.verification`, alongside the new
`DropOutcome` and `DropReport`. Each reads the key **this module** computes,
deletes it, and reads it **back** — so `DROPPED` is a measurement, not a claim.

`DropOutcome` names three facts that must never be folded into one another
(the rule `CodeOutcome` already states for reads):

* `DROPPED` — a record was there and a read-back confirms it is gone.
* `NOT_FOUND` — nothing was stored under that key. Already spent, aged out, or
  **the writer computed a different key** — a different `GRANT_NAMESPACE`, or a
  caller reaching for `django.core.cache.cache`. This is the defect above,
  named.
* `STILL_PRESENT` — the delete ran and the record is still readable. The store
  did not obey; never report it as success.

`DropReport` is **falsy unless the outcome is `DROPPED`**, so the obvious
`assert drop_challenge(cid)` is a real assertion. A bare `str`-Enum would not
do: every member of one is truthy, so that one-liner would pass on `NOT_FOUND`
— the exact outcome the primitive exists to expose. `NOT_FOUND` logs a warning
and `STILL_PRESENT` an error, both naming the namespace and telling the reader
what to compare, so a caller who ignores the return value still cannot obtain a
quiet no-op.

**Placed in the ordinary public API on purpose, not in a `testing` sidecar.**
These are operational primitives that tests also use: a step-up nobody
requested, an erasure, a session known to be compromised are the same removal
`record_failed_attempt` already performs when the attempt budget runs out. A
"for tests only" function that operations will reach for anyway should be
named honestly rather than quarantined somewhere the contract does not
describe — the private version of this seam is what cost a consumer a release.

### Changed — `revoke_grants` returns reports instead of `None`

Additive: nothing could depend on the `None`. "Revoke everywhere" is a
security operation, and one that removed nothing must not be
indistinguishable from one that worked.

### Documented — what `revoke_grants` does not reach

A verification token minted by `complete_challenge` is keyed by the token
itself (`TOKEN_KEY`), so it cannot be enumerated from a user id: it survives
`revoke_grants` for its full `max_age` and its holder still satisfies
`has_grant(user, scope, token=…)`. Until 0.46.0 nothing public could remove
one at all. `drop_verification_token` closes that when the value is in hand;
when it is not, the token's lifetime remains the only bound.

### Audited, not fixed here — the same shape elsewhere

Every other place this library creates state a consumer can only clear through
a private accessor, or clears it with a call that cannot say whether anything
went. Named so the next reader does not have to find them again:

* **`verification.policy.invalidate_policy_cache(user_id)`** — public and
  exported, but returns `None`, and it goes through `django.core.cache.cache`:
  the one part of `stapel_core.verification` that did **not** move to
  `fleet_cache` in 0.45.0. Invalidating a policy in the auth service therefore
  does not invalidate it in the peer that enforces it, which keeps the stale
  answer for `POLICY_CACHE_TTL` (60s). Self-healing, but a user who turns a
  scope on can be unprotected in a peer for up to a minute. Moving it is a
  wire-format change between peers, like `GRANT_NAMESPACE` was, so it gets its
  own release rather than riding this one.
* **`verification.codes.OneTimeCodeStore.discard()` / `.unblock()`** — both
  return `None`, and `discard()` swallows `StoreUnavailable` besides, so "the
  store was down", "there was nothing to discard" and "dropped" are one value.
  In the module whose own docstring insists absence and wrongness are different
  facts. Its `check()` already returns a verdict; the drop verbs want the same
  `DropReport` treatment.
* **`core.token_blacklist.TokenBlacklist.remove_from_blacklist()` /
  `.clear_all()`** — return `True` when the call did not raise, not when
  something was removed.
* **`django.jwt.authentication.unblacklist_user()`** — the same. Its sibling
  `blacklist_user` already documents that "a caller that ignores the result
  cannot tell a ban from a no-op"; the concern was never carried to the delete
  path.
* **`django.jwt.tombstone.lift_tombstone()`** — the same, and the most costly
  of them: the operator calling it is restoring a wrongly-deleted user, and a
  `True` that lifted nothing leaves that user locked out with no signal.
* **`django.mandate.invalidate_mandate_cache()`** — returns `None`, on the
  service-local cache, while what invalidates it (the revocation broadcast) is
  fleet-wide.

### Tests

`tests/test_challenge_drop.py` (18 tests). The regression the original defect
needed is `TestTheDropIsNeverSilent`: a challenge written under one fleet
namespace, dropped under another, must come back `NOT_FOUND` — visibly a
no-op, not silently one — and the record must still be there afterwards. The
plain-cache delete that shipped in the consumer is kept in the suite beside it
(`test_a_plain_cache_delete_has_nothing_to_say`) so the reason the primitive
exists stays visible: it returns a truthful `False` about a key this module
never writes, which is no evidence at all about the record the caller means.
On 0.45.0 the file does not import.

## [0.45.0] — 2026-08-24

### The gate asked for a credential the browser it guarded could not produce

`StapelModelAdmin` refuses a HIGH-clearance admin operation — `delete` in the
standard preset — until the operator holds a fresh verification grant. `ENFORCE`
defaults to `True`. Here is what "holds a grant" actually meant:

`has_fresh_step_up(user)` called `has_grant(user, scope)` with **no `token=`**,
so the `X-Verification-Token` fallback was unreachable from this gate — and a
browser form POST could not have set that header anyway. That left exactly one
channel: a grant in **this process's** `django.core.cache.cache`, which Django
keys under the service's own `KEY_PREFIX`.

So the module's own docstring — *"completing step-up anywhere in the session
satisfies the admin gate"* — was true only inside one `KEY_PREFIX`, and
`step_up_denied_message` sent operators to an auth-service step-up flow that
could not satisfy the check it was quoted in. This repository already documents
that exact mechanism silently breaking revocation across services
(`core/revocation_store.py`, 0.39.0) and moved revocation onto a forced
fleet-wide namespace. Verification grants were never moved.

**Third instance of this class tonight**, after the WebSocket handshake that
read a header a browser cannot send (0.44.0) and the OpenAPI scheme that named
a cookie the service never issues (0.44.2): a guard reading a credential
channel the real client has no way to fill, kept green by tests that fill it
some other way.

**Mirrored in the tests, which is why nobody caught it.** Every green "step-up
satisfied" assertion in `tests/test_access_stepup.py` opened the gate by calling
`grant_verification()` directly, in-process, into the same cache the check
reads. No test drove it the way an admin browser can, and none covered the
cross-prefix case — even though `tests/test_revocation_namespace.py` had been
standing up two caches differing only in `KEY_PREFIX` since 0.39.0. That
technique is now applied where it belonged.

### SECURITY — verification grants are fleet-wide state and now live in a fleet-wide namespace

**Grants, challenges and verification tokens have moved out of the service's own
cache prefix.** `stapel_core.verification.grants` now writes through
`stapel_core.core.fleet_cache` — the deployment's own cache connection (same
backend, same `LOCATION`, same `OPTIONS`) with `KEY_PREFIX` and `VERSION` forced
to fleet values and `KEY_FUNCTION` dropped, so a per-service key function cannot
re-isolate what the fleet must share. The key is fleet-stable because the
identity is: `user.pk` is the UUID the JWT `user_id` claim carries.

**Deployments must know: live grants in the old per-service keys simply stop
counting.** They are not migrated and not deleted — they sit at
`<service>:1:stapel:verification:grant:<uid>:<scope>` until their TTL expires,
invisible to the new reader. In practice a user mid-session is asked for one
extra factor: a `sensitive` grant lives 900s, the `@requires_verification`
default 300s. Rolling a fleet is therefore safe in any order, but a peer still
on ≤0.44.2 will not see grants minted by an upgraded peer and vice versa, so
plan for a window where step-up does not converge across the fleet. Nothing
fails open at any point: a missing grant is a refusal, never an admission.

**Added — `STAPEL_VERIFICATION["GRANT_NAMESPACE"]` / `["GRANT_CACHE"]**
(defaults `"stapel_verification"` / `"default"`). These are a wire format
between peers, not a local preference. Both are `no_env` — a namespace picked
up from a container's environment is a per-service opinion by construction,
which is the one thing they exist to prevent.

**Added — `stapel_core.verification.E001` / `W001` / `W002`**, the mirror of
the revocation namespace findings. `W001` (security-critical, so a blanket
`SILENCED_SYSTEM_CHECKS` line cannot mute it) fires on a non-default namespace:
legitimate for two fleets on one store, and the original defect if it is one
service's local opinion. `E001` fires when `GRANT_CACHE` names an alias that
does not exist and there is no `default` — grants written nowhere means every
step-up-gated operation is refused forever.

### Fixed — the admin gate now reads channels an admin browser can fill

`step_up_blocks` takes the whole **request**, not just the user, and reads
three channels:

1. **The fleet-wide grant store**, above — which finally makes "completing
   step-up anywhere in the fleet counts here" a property of the code and not
   just of the docstring.
2. **The session.** `record_step_up_in_session(request)` records
   `{scope: granted_at}` under `request.session["stapel_step_up"]`. The session
   cookie is the one credential the admin browser carries on every subsequent
   form POST, and this channel keeps working where the cache is not shared
   (LocMem, split Redis DBs — `stapel_core.blacklist.W002` already warns about
   that shape). Freshness is judged against the *current* `MAX_AGE`, so
   shortening the policy tightens live sessions immediately; a timestamp in the
   future is refused rather than trusted.
3. **A presented verification token** — `X-Verification-Token` for API clients,
   or the `verification_token` query parameter / form field, which is the
   spelling a browser can produce when an auth-service step-up redirects back.
   A token accepted at an admin *view* is pinned onto the session
   (`adopt_step_up_token`), because the confirm form that follows carries
   neither the query string nor a header. Pinning happens only in views:
   `step_up_blocks` stays side-effect free, since `has_*_permission` calls it
   during page rendering.

A token is still validated against the user it was minted for and the scope it
was minted in — a token belonging to someone else, or to another scope, opens
nothing. Session-recorded proofs are bounded by `MAX_AGE` but are **not**
reached by `revoke_grants()`, which deletes from the shared store; flushing the
session is what ends one early.

`step_up_denied_message` now names only paths a reader can take, and
`stepup.py`'s module docstring describes the three channels instead of claiming
a property one cache prefix could not deliver.

### Changed — `core/fleet_cache.py`, the mechanism, named for what it does

The borrow-the-connection-and-force-the-prefix step moved out of
`core/revocation_store.py` into `core/fleet_cache.py`. Two instances of one
defect get one mechanism, not two: `revocation_store.py` keeps the
revocation-specific half (which namespace, which alias) and its public API —
`revocation_cache()`, `revocation_namespace()`, `revocation_cache_alias()`,
`reset_revocation_cache()`, `DEFAULT_NAMESPACE`, `NAMESPACE_VERSION` — is
unchanged, so nothing that imports it needs editing.

### Tests

`tests/test_step_up_channels.py` (21 tests). **20 of them fail on 0.44.2** —
`20 failed, 1 passed`, the one pass being the negative control (an unverified
user is still refused). These are the defect itself rather than a missing
symbol:

- a grant minted in the `auth` prefix is invisible in the `stapel_profiles`
  prefix — *"step-up completed in one service is invisible in the next"*;
- the admin gate stays shut on a grant minted by a peer service;
- `revoke_grants` does not cross services either;
- the grant is still readable in this service's own `django.core.cache.cache`
  namespace — *"the grant is still in this service's own cache namespace"*;
- **`X-Verification-Token` does not open the admin gate at all** — the
  unreachable-fallback half of the report, reproduced.

Browser-shaped requests are asserted to *be* browser-shaped: `_assert_browser_shaped`
checks `X-Verification-Token` is absent from the request, the same discipline
0.44.1's `_browser_scope` introduced for the WebSocket handshake. The
cross-prefix cases use `tests/test_revocation_namespace.py`'s two-cache
technique unchanged. The existing in-process tests in
`tests/test_access_stepup.py` are kept and re-pointed: they pin the *policy*
(which levels are gated, degradation, that a superuser is not exempt), and the
new file pins *reachability* — with one test asserting the grant left the
per-service prefix, so the shared helper cannot silently go back to proving the
old behaviour. Suite: 3176 passed.

## [0.44.2] — 2026-08-24

### The ONE cookie name, actually the only one

0.44.1 introduced `jwt_cookie_names()` and called it "the ONE resolution" —
the point being that the socket cannot read a cookie the HTTP side never sets.
It converted three call sites and left four behind. `getattr(settings,
"JWT_COOKIE_NAME", "stapel_jwt")` was still re-derived in the CSRF-exemption
middleware, the JSON logout view, the admin logout redirect, and — as a bare
literal — in the published OpenAPI security scheme. On a default deployment
every copy agrees, which is exactly why the drift is invisible until a service
sets `JWT_COOKIE_NAME` and one half of the stack starts naming a cookie the
other half never issues. Every one of them now calls `jwt_cookie_names()`.

**Fixed:** a deployment that renames `JWT_COOKIE_NAME` had its OpenAPI schema
advertise the `stapel_jwt` default, so generated clients looked for a cookie
the service does not set.

### The sweep the WebSocket fix was missing

`tests/test_ws_credential_sweep.py` proves the *absence* the per-case tests
cannot — and absence is the half that let the original defect live for months:

- every source the handshake extractor can report is classified ambient or
  not, so a fifth credential channel cannot be added without deciding whether
  the origin gate applies to it (`AMBIENT_SOURCES == {cookie}`);
- the handshake and the HTTP extractor resolve the same cookie name under a
  **renamed** setting — the default proves nothing, since both halves used to
  hardcode the same literal;
- no other module in the package resolves that name from settings, and no
  other module reads a credential off an ASGI scope — a second reader of the
  handshake headers would be a second authentication path, and the one that
  would not inherit the origin gate.

The sweep fails on 0.44.1. No behavioural change to the socket itself: the
cookie channel, the mandatory fail-closed origin allowlist,
`STAPEL_WS_ALLOWED_ORIGINS`, `stapel_core.jwt.E001`/`E002` and close codes
4401/4403 are all unchanged from 0.44.1.

*Tests: 3144 → 3155.*

## [0.44.1] — 2026-08-24

*(0.44.0 was tagged and never reached PyPI: a test in this release named a
sibling library in an `override_settings(INSTALLED_APPS=...)`, which makes
Django import it for real — green locally, `ModuleNotFoundError` on a clean
CI runner. The release-gate did its job. 0.44.1 is the same change with the
test reading the setting instead of loading the app; **0.44.0 does not exist
on PyPI — floor on `>=0.44.1`**.)*

### The socket a browser could never open

A browser **cannot** set an `Authorization` header on `new WebSocket()`. The
product authenticates HTTP with an httpOnly JWT **cookie**. And
`stapel_core.django.jwt.channels._extract_token` read exactly three things:
the `Authorization` header, the `Sec-WebSocket-Protocol` subprotocol, and
`?token=`. There was no cookie branch.

So every real browser handshake closed **4401**. The react pair read 4401 as a
permanent refusal and stopped retrying, and the product fell through to a
polling half — for months. The socket was built, mounted, proxied and
smoke-tested. The smoke test passed an `Authorization` header **a browser can
never send**, so it proved nothing about the only path that matters.

That is the lesson worth keeping, and it is a test-quality lesson before it is
a code one: *the suite was green over a client that does not exist.* Every
test added here drives the handshake a browser actually makes — the JWT cookie
in the handshake headers, and no `Authorization` header at all
(`_browser_scope` asserts its absence).

**Added — the cookie is the fourth credential channel.** Cookie names resolve
through the new `stapel_core.django.jwt.utils.jwt_cookie_names()`, the same
call the HTTP extractor, `set_jwt_cookies`, the config loader and the admin
login view now make, so the socket can never read a cookie the HTTP side does
not set. The cookie is tried **last**: an explicit credential (header,
subprotocol, `?token=`) always wins, and only a browser with nothing else
falls through to the ambient one.

**Added — the refresh cookie is honoured on the handshake.** An access cookie
lasts an hour by default; the refresh cookie behind it lasts days. A tab left
open past expiry reconnects holding both, and a 4401 there is the same close
that taught the client to give up. Gated on `JWT_REFRESH_ALLOWED` (the flag
the HTTP middleware reads) and re-minted through `load_user_by_uid`, so a
deactivated, deleted or tombstoned uid is refused here as it is on HTTP. A
handshake has no response to set a cookie on, so the new token is stamped into
`scope["stapel_refreshed_access_token"]` for the host to hand back.

`scope["stapel_auth_source"]` now names the channel the credential arrived on.

### SECURITY — cookie-authenticated WS handshakes now REQUIRE an origin allowlist

**Every deployment that serves WebSockets to browsers must declare one.**
Without it, cookie handshakes are refused (close **4403**) and
`manage.py check` fails with `stapel_core.jwt.E001`.

A cookie is **ambient authority**. The browser attaches it to a WebSocket
handshake started by *any* page on the internet, and WebSockets are protected
by neither the same-origin policy nor CORS — there is no preflight, and the
cross-site handshake succeeds without the attacker's page ever reading the
cookie. Shipping the cookie branch alone would have turned a broken socket
into **Cross-Site WebSocket Hijacking**, so the branch and the guard ship
together in one release and are not separable.

The guard **fails closed**. An empty allowlist is a misconfiguration, not a
wildcard, and a malformed entry is dropped rather than honoured — a typo must
not be the thing that decides a deployment does not get a guard.

Declare the origins, **with their ports**:

```python
STAPEL_WS_ALLOWED_ORIGINS = [
    "https://app.example.com",
    "http://localhost:5173",
]
```

`STAPEL_REALTIME["ALLOWED_ORIGINS"]` is read as a fallback (as a plain
settings dict — core still does not import `stapel-realtime`), so a host
already running the realtime substrate declares its origins **once**. Two
lists that can disagree is how two layers end up giving contradictory verdicts
about one socket.

**Only the cookie is gated.** `Authorization`, the subprotocol and `?token=`
are not ambient: an attacker's page cannot produce a credential it has never
seen, so an `Origin` check adds nothing there — while requiring one would
refuse every service-to-service and native client, which legitimately send
none. The refusals stay distinguishable: a rejected origin closes **4403**, a
rejected credential still closes **4401**.

**New checks** (`stapel_core.django.jwt.ws_origin`, registered from
`CommonDjangoConfig.ready`; it imports no `channels`):

| id | level | fires when |
|---|---|---|
| `stapel_core.jwt.E001` | error, **security-critical** — no blanket `SILENCED_SYSTEM_CHECKS` line can mute it | this deployment serves WebSockets *and* authenticates browsers by cookie, and no allowlist is declared |
| `stapel_core.jwt.E002` | error | an allowlist entry that is not a `scheme://host[:port]` origin, so it can never match — the `studio.localhost` vs `http://studio.localhost:8600` incident |

E-level even though the runtime fails closed, because that refusal **is** the
shipped defect in its other form: a socket every browser is turned away from,
a client that reads the close as permanent, and a product that quietly polls.
The operator learns it at deploy time, not from a support ticket months later.

**Coordination with `stapel_chat.E014`.** stapel-chat 0.4.0 reports the same
fact at its own layer. Both read the same allowlist, so the two verdicts agree
by construction — chat cannot say "guarded" while core says "unguarded". The
mechanism belongs here so every consumer of the core socket inherits it: a
chat module's check cannot protect a video socket. Consumers should delegate
to `ws_origin.websocket_origin_allowlist()` and
`ws_origin.cookie_websocket_auth_reachable()` rather than re-reading settings,
and chat's `E012` probe (`_extract_token` with a cookie scope) keeps working —
it clears on this release.

### Upgrade

1. Declare `STAPEL_WS_ALLOWED_ORIGINS` (or `STAPEL_REALTIME["ALLOWED_ORIGINS"]`)
   on every service that serves browser WebSockets. Include the port whenever
   it is not the scheme's default.
2. Run `manage.py check`. `stapel_core.jwt.E001` names the services that still
   need it; `E002` names an entry that would never have matched.
3. Nothing else changes for clients that already send a subprotocol or
   `?token=` — they were never ambient and are not gated.

## [0.43.0] — 2026-08-24

### Security — deactivation stopped at the issuer

Measured on a deployed fleet at 0.41.0. `is_active=False` set at the issuer,
same unexpired access token, immediately after:

```
auth-svc        /auth/api/v1/sessions/   -> 401   (issuer mode, correct)
profiles-svc    /profiles/api/v1/me      -> 200   <-- still served
workspaces-svc                           -> 200   <-- still served
billing-svc                              -> 200   <-- still served
```

Two independent causes, either one sufficient.

**The claim satisfied the gate meant to judge it.** In consumer mode
(`JWT_CREATE_USERS_FROM_TOKEN=True`) the `is_active` claim was replayed onto
the local shadow row *before* the `is_active` gate read that row. A token
minted while the account was live carries `is_active: true` for the rest of its
lifetime, so it reactivated the row and then passed the check it had just
satisfied. The ordering was deliberate and documented — the reasoning being
that the issuer is authoritative — but a claim is not the issuer, it is a
snapshot of the issuer taken when the token was minted.

**And nothing told the peers.** Even with the ordering fixed, a consumer-mode
service learns lifecycle only from claims, so deactivation would have waited
for the next mint — up to an access-token lifetime, or forever if the user
never signs in again.

The interim remedy (`blacklist_user`, working fleet-wide since 0.39.0) made the
only correct operator procedure "deactivate **and** ban". That is the
remember-to-do-it shape this package already rejected for deletion when the
tombstone became a `post_delete` receiver rather than a caller's duty.

**Added — `stapel_core.django.jwt.deactivation`**

- `user_deactivated:<uid>` — a fourth key space in the shared revocation
  namespace, alongside `jwt_blacklist:` (is this token revoked),
  `user_blacklisted:` (is this person banned) and `user_deleted:` (is this
  account gone). Four questions, four keys.
- A `post_save` receiver on `AUTH_USER_MODEL`, connected in
  `CommonDjangoConfig.ready`, publishes on `is_active=False`. The state change
  carries its own announcement; no caller has to remember.
- `deactivate_user(uid)`, `lift_deactivation(uid)`, `is_user_deactivated(uid)`.
  Reads fail **CLOSED**, through the same single `STAPEL_BLACKLIST_FAIL_OPEN`
  hatch as the blacklists and the tombstone. TTL is `tombstone_ttl()` — shared
  deliberately, because both answer "how long can a credential naming this uid
  still be presented", and a second knob is how the halves of revocation drift
  apart.
- Consumer-mode verifiers consult it in `get_or_create_user_from_jwt`, before
  any claim is trusted. Issuer mode does not — its database is the account, and
  it pays no cache read.

### Reactivation LIFTS the record — this is NOT the deletion rule

`lift_tombstone` exists only for an operator who deleted the wrong row, because
every automatic reason to lift a tombstone is a way for a token to undo a
deletion. **Deactivation is different on purpose**: suspending and restoring an
account is an ordinary, expected, repeatable operation, so the same receiver
deletes the key when a user is saved with `is_active=True`. An account that
cannot be un-suspended is a bug, not a hardening. Do not copy the tombstone's
no-automatic-lift rule here by analogy.

### Changed — the `is_active` claim no longer writes the local column

**In either direction.** It is not "write only the restrictive direction": a
claim that can write this column at all is a claim that participates in the
decision it is supposed to be judged by. In consumer mode the column now
records only what *that* service decided locally, which a bearer token cannot
overrule; fleet-wide lifecycle lives in the key space. `is_staff`,
`is_superuser`, `staff_roles`, `email`, `phone`, `auth_type` and `is_anonymous`
sync exactly as before (AS-2 unchanged).

Only the authoritative store publishes — the receiver returns early in consumer
mode. A peer broadcasting its own shadow row's state could *lift* the issuer's
deactivation, which is this same failure inverted.

### Upgrading

- **Deployments can drop the "deactivate and ban" procedure.** Existing
  `user_blacklisted:` entries keep working and are untouched.
- **`User.objects.filter(...).update(is_active=False)` still does not
  publish** — Django emits no `post_save` for queryset updates. Call
  `deactivate_user(uid)` alongside it, or deactivate through instances. This is
  the one hole the receiver cannot close, and it is named rather than left to be
  discovered.
- **Consumer-mode shadow rows that a claim previously set `is_active=False`
  will no longer be reactivated by a claim.** In practice there should be none
  (an issuer refuses to mint for an inactive user, so `is_active: false` rarely
  reaches a token at all), but if your peers hold such rows, set them active
  once — the fleet-wide state is the key space now.

## [0.42.0] — 2026-08-24

### Security — the OAuth seam could not ask who a token was minted for

`OAuthProvider.get_user_data(self, access_token)` carried no provider
configuration, so no implementation could verify a token's audience even if it
wanted to. That is not an abstract gap. An OAuth access token is a bearer
credential scoped to the **client** it was issued to; a service that accepts
one straight from a request body and resolves the profile behind it will
accept a token minted for *somebody else's* OAuth app against the victim's
provider account, and log the caller in as the victim. Downstream,
stapel-auth's `POST /oauth/login/` is exactly that endpoint (see stapel-auth
0.27.0).

The seam can now answer the question, and every answer that is not a positive
proof is a refusal:

```python
from stapel_core.oauth import OAuthClientConfig, check_audience, fetch_user_data

reason = check_audience(provider, access_token, config)   # None == accepted
if reason:
    return None                                           # refuse
return fetch_user_data(provider, access_token, config)
```

**Added**

- **`OAuthClientConfig(client_id, client_secret, accepted_audiences)`** — the
  deployment's own client plus every client ID a caller-supplied token may
  legitimately carry. `accepted_audiences` is a **tuple, not a single value**:
  one project routinely owns several clients (Google issues separate Web /
  iOS / Android client IDs), so a native app's token carries a different `aud`
  than the web app's and both are the same deployment. A single-value check
  would have refused every mobile sign-in.
- **`OAuthProvider.verifies_audience`** (default `False`) and
  **`OAuthProvider.verify_audience(access_token, config)`** (default returns
  `False`). **Refuse-if-unverifiable is the default**, so a provider nobody
  taught to introspect fails closed instead of silently passing. Setting the
  flag without implementing the mechanism is the one way to make this seam lie.
- **`check_audience(provider, access_token, config)`** → `None` when accepted,
  else `AUDIENCE_UNVERIFIABLE` (no mechanism), `AUDIENCE_UNPINNED` (nothing
  configured to compare against) or `AUDIENCE_MISMATCH` (a different client).
  An exception inside a provider's verifier is logged and becomes
  `AUDIENCE_UNVERIFIABLE` — a verification step that fails open is not a
  verification step, and a provider outage must not open a door.
- **`fetch_user_data(provider, access_token, config=None)`** — the compat
  caller. `get_user_data` gained an optional `config` parameter; providers
  written against the pre-0.42 one-argument signature are detected by
  introspection and still called with one argument.

### Compatibility

Additive. `get_user_data(self, access_token)` implementations — including
every third-party provider registered through `register_provider` — keep
working unchanged; `tests/test_oauth.py`'s own fake provider still uses the
old signature and is part of the gate. Nothing verifies an audience until a
provider opts in, and nothing calls `check_audience` until a consumer does.

Only tokens a deployment did **not** mint need the check: a token from your
own `exchange_code` (the `/authorize/` → `/callback/` flow) is yours by
construction.

## [0.41.0] — 2026-08-24

### Security — the deletion gate had an authentication half and no mint half

**Upgrade note — affects consumer-mode services
(`JWT_CREATE_USERS_FROM_TOKEN=True`) that also set `JWT_REFRESH_ALLOWED=True`.**

0.40.0 put the deletion tombstone on the authentication path and stopped
there. The re-mint path was left unguarded, and it is reachable: a
consumer-mode service holds a **shadow row** for a user the issuer has since
deleted, so the row is still present locally and `load_user_by_uid` still
found somebody to re-mint from. That service issued a fresh access token for
a deleted account.

The token was then refused at authentication by the 0.40.0 gate, so no
request was ever served — which is why this shipped as a residual rather than
a finding. That reasoning is wrong, and worth writing down rather than
re-deriving: **the token is harmless because of a check somewhere else.** That
is precisely the shape that stops being true after one refactor, and "a second
path to a guarded action that skips the choke point" is the entire failure
history of this seam — it is the class that produced the login bypass, the
stale-claims refresh, the per-service blacklist, and the resurrection bug in
the first place. Closing one door by exact path and leaving the others is how
containment misses.

`load_user_by_uid` now consults the tombstone, and refuses.

**Deliberately not gated on `JWT_CREATE_USERS_FROM_TOKEN`,** unlike the
authentication-side check. Two reasons:

- A guard that reads a mode flag has a config-shaped bypass. The
  misconfiguration this closes — `JWT_REFRESH_ALLOWED=True` on a
  consumer-mode service, which the docs describe as auth-service-only — exists
  *because* settings get copied between services, so the flags cannot be
  trusted to be coherent with each other.
- The cost argument that justified gating the authentication check does not
  apply. That one runs per request; this one runs per refresh, which is
  bounded by the access-token lifetime.

**No new behaviour when the store is unreachable.** The tombstone read fails
closed like every other revocation read, but the refresh path already failed
closed there — `JWTProvider.refresh_access_token` runs the user-ban check
first, and that has failed closed since 0.25.0. A deployment sees no
availability change it was not already seeing.

*What can break:* a consumer-mode service that was re-minting tokens for
users deleted upstream stops doing so. Those tokens did not authenticate
anywhere; they were minted and discarded.

7 tests in `tests/test_deletion_tombstone.py::TestTheMintHalfOfTheDeletionGate`;
5 fail on 0.40.0, covering the loader, the provider, `JWTRefreshView` and the
middleware's proactive refresh. The two that pass on both are the controls —
a live user must still load and still refresh, because a gate that refuses
everyone is not a fix.

## [0.40.0] — 2026-08-24

### Security — a deleted account could re-create itself from its own token

**Upgrade note — affects every service running
`JWT_CREATE_USERS_FROM_TOKEN=True` (consumer/shadow-copy mode).**

Consumer mode exists so a service can materialise a local row for a user it
has never seen: identity lives in the auth service, everyone else
shadow-copies on first contact. The mode cannot tell that case from "a user I
deleted", because both surface as `User.DoesNotExist`. So a deleted user's
still-valid token walked into a consumer service and was re-created from its
own claims — reported live as the profiles service answering for an account
that existed nowhere else. Deletion is the one lifecycle event a bearer token
must never undo, and it was the one the shadow-copy design had no way to
represent.

`stapel_core.django.jwt.tombstone` adds the missing fact. The issuer writes
`user_deleted:<uid>` into the fleet-wide revocation namespace built in 0.39.0,
so every peer reads the same key regardless of its own cache `KEY_PREFIX`.
Three properties worth stating, because each one is a way this could have been
built wrong:

- **Written by the deletion, not by a caller.** A `post_delete` receiver on
  `AUTH_USER_MODEL`, connected in `CommonDjangoConfig.ready()`. A deletion
  therefore cannot happen *without* its tombstone — including cascades,
  `manage.py shell`, the admin, and GDPR erasure jobs. The interim remedy
  ("ban the user as part of deleting them") was a side effect of a different
  mechanism that someone had to remember, and it died when its entry expired.
- **Its own key space.** `user_deleted:` is distinct from `jwt_blacklist:`
  (per token) and `user_blacklisted:` (per user), so "is this token revoked",
  "is this person banned" and "is this account gone" never answer each
  other's question.
- **Consulted before any claim is trusted**, and only in consumer mode.
  Issuer mode already answers correctly by reading its own database and does
  not pay a cache read per request to be told so.

**TTL is derived, and clamped, never merely defaulted.** It comes from the
deployment's own `JWT_REFRESH_TOKEN_LIFETIME`, so a deployment that lengthens
its refresh tokens lengthens its tombstones automatically — the silent drift
this is really guarding against is the one where those two numbers are changed
months apart. `STAPEL_JWT_TOMBSTONE_TTL` may raise it; a lower value is
clamped up *and* refused at boot by `stapel_core.revocation.E002` (Error, not
Warning: unlike the fail-open hatch there is no stance a deployment can hold
here — a tombstone that ends before the credential does is an unclosed hole
with a number on it).

**Store unreachable: fails CLOSED.** An unreachable store answers
"tombstoned", so a deleted principal is not admitted because the thing that
knows they are deleted is offline. This is the more expensive default and it
is chosen deliberately: it costs a consumer-mode service its availability
while its cache is down, rather than costing a deleted person their deletion —
and the degraded state is exactly when a revocation matters most. It is also
consistent with both blacklists, which have failed closed since 0.25.0. The
single documented hatch `STAPEL_BLACKLIST_FAIL_OPEN` flips all three together;
there is deliberately no separate knob, because two knobs are how the halves
of revocation drift apart.

*What can break:* a consumer-mode service whose cache is unreachable now
refuses authentication instead of admitting it. Set
`STAPEL_BLACKLIST_FAIL_OPEN` only with the trade-off understood. Restoring a
user from backup after deleting them requires `lift_tombstone(uid)` — nothing
in the library lifts a tombstone automatically, because every automatic reason
to do so would be a way for a token to undo a deletion again.

### Security — anyone could revoke anyone's session

`JWTProvider.blacklist_token()` decoded with `verify=False`, so the `jti` it
revoked came from an unauthenticated string. Anyone who could observe a
victim's token — any component that logs, proxies or forwards one — could mint
an unsigned JWT carrying that `jti` and `exp` and POST it to the logout
endpoint, which requires no authentication. The victim's live session died. A
denial of service on another user's account, delivered through the revocation
machinery itself.

The decode now verifies the signature: only a token this deployment signed can
revoke anything. An already-expired token still returns `False` exactly as
before (the `expires_in > 0` guard means there is nothing left to revoke), and
logging out late is unaffected — the refresh token beside it is a separate
live credential and is revoked on its own.

*What can break:* nothing legitimate. `JWTLogoutView` ignores the return value
and still clears cookies and the Django session, so a user logging out sees no
difference. A token signed with a retired key is no longer blacklistable —
it also no longer authenticates.

### Security — a session cookie is a browser credential too

`CsrfExemptAPIMiddleware`'s docstring has described the right rule since
0.28.0: a request whose only credential is a cookie is a browser session and
must keep CSRF. The code counted only the **JWT** cookie. Django's session
cookie was not counted at all — so an `/api/` request authenticated by
`sessionid` alone was blanket-exempted from CSRF on every mutating endpoint.

That is not a hypothetical pairing. The JWT middleware calls `login()`, so any
browser that ever authenticated holds a session cookie, and DRF's
`SessionAuthentication` accepts it on its own. Both cookies are counted now.

*What can break:* a same-origin front-end that posts to `/api/` with only a
session cookie and neither a CSRF token nor `X-Requested-With: XMLHttpRequest`
will start getting 403s. That is the CSRF protection working. An anonymous
`/api/` request with no cookie at all stays exempt — there is nothing to forge.

### Left for a dedicated wave

Refresh tokens are neither **rotated** nor **bound to a tracked session row**.
"Log out everywhere" therefore rests entirely on the blacklist, and a stolen
refresh token is usable for its full lifetime by whoever holds it. Closing
that needs a session table, an issuing seam that writes to it, and a migration
path for tokens already in the wild — design, not a patch. Recorded in
`MODULE.md` so it is not rediscovered as news.

36 tests in `tests/test_deletion_tombstone.py`; 14 fail on 0.39.0.

## [0.39.0] — 2026-08-24

### Security — revocation did not leave the service that performed it

**Upgrade note — every split deployment must read this. Any token you
believed revoked before upgrading may still be live on your other services
until it expires on its own.**

Both blacklists wrote through `django.core.cache.cache`. Django builds the
real cache key as `f"{KEY_PREFIX}:{VERSION}:{key}"` from the **deployment's**
`CACHES`, and every service in a split deployment sets its own `KEY_PREFIX`
(`auth`, `stapel_profiles`, ...) precisely so its ordinary caches do not
collide with its peers'. Revocation is the one thing that must collide.

Sharing a Redis is not sharing a namespace. Reproduced on a consumer's stand:
a token blacklisted in the auth service still returned **200** from the
profiles service. Both pointed at `redis://redis:6379/0`; auth wrote
`auth:1:jwt_blacklist:<jti>` and profiles looked for
`stapel_profiles:1:jwt_blacklist:<jti>`, found nothing, and served the
request. So "log out everywhere", "revoke suspicious session" and
password-change revocation were all per-service illusions: a revoked token
kept working on every service **except** the one that revoked it. That is
what made the 0.38.0 login bypass unrecoverable while it was live — there was
no way to kill a token once minted.

`stapel_core.core.revocation_store` is the mechanism. It borrows the
deployment's own cache connection — same backend, same `LOCATION`, same
`OPTIONS`, so the same Redis and the same pool — and forces `KEY_PREFIX` and
`VERSION` to values that are a property of the FLEET rather than of the
service. Any peer running this library against the same store computes the
same key. `KEY_FUNCTION` is dropped for the same reason: a per-service key
function would re-isolate the namespace this exists to share.

Both halves of revocation now use it, so they cannot drift apart again:

- `TokenBlacklist` (per jti) — previously had no bypass at all, which is the
  half that was reproduced live.
- `blacklist_user` / `is_user_blacklisted` (per user) — previously reached
  for `cache.client.get_client()`, a raw django_redis handle, to bypass
  `KEY_PREFIX`. That workaround was right about the problem and wrong about
  the scope: it worked on exactly one backend and fell back silently to the
  broken prefix-scoped path on every other. The namespace replaces it, and no
  backend is special any more.

Two settings, both optional, and **both must match across every peer if
changed**:

```python
STAPEL_JWT_REVOCATION_CACHE = "default"                # alias to borrow
STAPEL_JWT_REVOCATION_NAMESPACE = "stapel_revocation"  # the shared prefix
```

New system checks (tag `stapel_blacklist`), because a namespace that is not
shared fails silently on both sides — the revoking service reports success,
the verifying service reports 200:

- `stapel_core.revocation.E001` — the configured alias is not in `CACHES` and
  there is no `default`: bans are written nowhere.
- `stapel_core.revocation.W004` — the alias is missing but `default` exists.
- `stapel_core.revocation.W003` (security-critical) — a non-default
  namespace. Legitimate for two fleets on one store; the original defect if
  it is one service's local opinion.

*What can break:* the key moves, so entries written before the upgrade are
invisible after it. Those entries are bounded by the token lifetime, but an
operator who revoked something during an incident should **re-issue the ban
after upgrading**. Deployments that relied on the raw-django_redis path are
unaffected in behaviour; the key they write simply moves with everyone else's.

### Security — the safe refresh was opt-in, so consumers opted out by default

0.38.0 fixed core's own `JWTRefreshView` by passing `load_user_by_uid`. That
left the argument optional on `jwt_provider.refresh_access_token()`, which is
the method every consumer's own refresh endpoint calls — and its default
meant "re-mint from the refresh token's own claims", which are as old as the
token (up to `JWT_REFRESH_TOKEN_LIFETIME`, 7 days). Every call site that
omitted the argument resurrected whatever the database had since revoked: a
demoted admin's staff flag, a deactivated account, a deleted user. Core's own
view had been exactly such a call site for as long as it existed.

A safe behaviour that each caller must remember is not a safe behaviour. The
django-layer provider now defaults to the database loader. `None` keeps its
documented meaning — re-mint from the token's claims, the framework-free
`TokenManager` behaviour — but has to be typed out, which makes it greppable
and makes it a decision. There is no legitimate use for it inside a Django
process.

*What can break:* a caller that passed nothing and relied on stale claims now
gets `None` when the database has no active user for the token. That is the
fix. A caller that genuinely wants claim-only re-minting passes `None`
explicitly.

### The deleted user, and why it is not closed here

A consumer also reported the profiles service serving the profile of a
**deleted** user. The verifying path in core does not trust claims — the
middleware, the DRF class, `JWTAuthBackend` and the channels middleware all
resolve their principal from the database through
`get_or_create_user_from_jwt()` — so with the default
`JWT_CREATE_USERS_FROM_TOKEN=False` a deleted user authenticates nobody. With
consumer mode ON, that same function **creates** the user from the token's
claims, and it cannot distinguish "a user this service has never seen" (the
whole point of consumer mode) from "a user this service deleted".

Closing that properly needs a deletion tombstone the issuer publishes and
verifiers consult — design work, routed rather than invented here. What 0.39.0
changes is that the existing remedy now works: banning the user as part of
deleting them (`blacklist_user`) reaches every peer service, because the ban
finally shares a namespace with them.

21 tests in `tests/test_revocation_namespace.py`; the cross-service ones
reproduce the stand exactly — two cache connections differing only in
`KEY_PREFIX` — and fail on 0.38.0 with "a token revoked in one service is
still valid in the next".

## [0.38.0] — 2026-08-24

### Security — the admin login view checked that you had a password, not that you were staff

**Upgrade note — every deployment that mounts `JWTCookieLoginView` (this is
the fleet's admin login) must read this. A consumer had it live in
production.**

`JWTCookieLoginView` (`django/jwt/login_views.py`) is the admin login view:
its template is `admin/login.html`, its redirect target is the admin index,
and its `dispatch()` refuses to *keep* a non-staff session. But it never
named an `authentication_form`, so Django fell back to the plain
`AuthenticationForm` — which checks `is_active` and nothing else — instead of
`django.contrib.admin.forms.AdminAuthenticationForm`, which enforces
`is_staff`. `form_valid()` then called `login()`, `jwt_provider.create_tokens(user)`
and `set_jwt_cookies()` with no staff check of any kind. The three `is_staff`
reads in that file all sat in the already-authenticated branch of
`dispatch()`; the credential-processing branch had none.

At the consumer that meant: **any active account's own username and password
minted a full fleet-wide JWT access/refresh pair.** The tokens are the
deployment's credential everywhere, so this walked past the deployment's
password-login gate, its lockout service (credential stuffing therefore ran
unthrottled), its TOTP step-up, and its tracked-session creation — the
resulting session had no tracked row, was invisible to session listings, and
survived both "log out everywhere" and password-change revocation.

The view is now staff-only, through two independent gates:

- `get_form_class()` resolves to `AdminAuthenticationForm` — imported lazily
  inside the method, because importing `django.contrib.admin.forms` at module
  scope pulls in the User model and raises `AppRegistryNotReady` for any
  project that imports this module before `django.setup()`.
- `form_valid()` refuses a non-staff user **again**, before `login()` and
  before any token is minted, and clears any stale auth cookies on the way
  out.

Both, deliberately. A subclass naming its own `authentication_form` — an
ordinary thing to do, to add a captcha — would otherwise silently reopen a
full authentication bypass; and the form alone would let a permissive
subclass report "logged in" and strand the user. The refusal is worded
exactly like Django's own ("...for a staff account"), so the response does
not confirm to an attacker that the password was correct.

**This is not configurable, on purpose.** A setting that can turn a staff
gate off is a staff gate that is off in whichever environment nobody audited.
A deployment that legitimately needs a non-admin cookie login writes a
different view.

*What can break:* a deployment that was using this view as its general user
login — which is the vulnerability, not a feature — will find non-staff
logins refused. Those users were receiving admin-grade credentials.

### Security — the refresh endpoint re-minted from week-old claims

`JWTRefreshView` (`django/jwt/views.py`) called
`jwt_provider.refresh_access_token(refresh_token)` **without** the
`load_user_by_uid` callback that `django/jwt/middleware.py` passes on both of
its refresh paths — where the comment already said why: otherwise "a revoked
staff role/flag would resurrect on refresh under REPLACE (AS-2)". So the one
*explicit* refresh endpoint was the one path that re-minted from the refresh
token's own claims, for up to `JWT_REFRESH_TOKEN_LIFETIME` (7 days by
default). Revoke an admin's staff flag, and their next refresh handed it
back.

It now passes the loader, exactly as the middleware does. A revocation or a
demotion takes effect on the next refresh, everywhere, with no path exempt.

*Still open, stated plainly:* this endpoint has no tracked-session
requirement and does not rotate the refresh token. Both are design work, not
a patch; "log out everywhere" therefore still rests entirely on the
blacklist.

### Security — an inactive account authenticated on every JWT path, and kept its session

The class behind the two defects above is the same one, one layer down:
`is_active` appeared nowhere in `django/jwt/` as a *rejection* condition —
only as a claim being serialized or written back. `django.contrib.auth.login()`
does not check `user_can_authenticate()`; that lives in `authenticate()`,
which every JWT path bypasses by design, because the credential it verifies
is a signature and not a password. Three consequences, all fixed here:

- **`get_or_create_user_from_jwt()`** (`django/jwt/utils.py`) — the one seam
  the middleware, the DRF authentication class, `JWTAuthBackend` and the
  channels middleware all resolve their principal through — now returns
  `None` for an inactive user. All four already treated `None` as
  "authenticate nobody", so all four inherit the gate and no fifth caller can
  forget it. The check runs *after* the claim sync, so consumer mode still
  reactivates a stale-disabled row from the authoritative claim first.
- **`EmailAuthBackend.get_user()`** (`django/jwt/session.py`) and
  **`JWTAuthBackend.get_user()`** (`django/jwt/backends.py`) — both overrode
  Django's `get_user` and dropped its `user_can_authenticate()` call. That
  method resolves `request.user` from the session on every request *after*
  the one that authenticated, so a deactivated account kept a live session
  for the whole life of the session cookie: deactivation only took effect at
  the next login, which is precisely the login that will not happen.
- **`load_user_by_uid()`** (`django/jwt/utils.py`) — the re-mint loader every
  refresh path now passes — refuses a deactivated user, so a refresh token can
  no longer outlive the account it speaks for.

*What can break:* a deployment that relied on `is_active=False` users
continuing to authenticate. Django's own contract has never allowed that.
`get_or_create_user_from_jwt()` returning `None` is the visible API change:
callers that used it as "sync this row and hand it back" now get `None` for
an inactive user. The write behaviour (GDPR-01: a bearer token never edits
account lifecycle in authoritative mode) is unchanged — read the row, not the
return value.

### The seam, so the next caller cannot reopen it

`MODULE.md` gains **JWT credential seam — who may receive tokens**: the three
choke points (`jwt_provider` for all minting, `load_user_by_uid` for every
re-mint identity, `get_or_create_user_from_jwt` for every resolved
principal), what each refuses, and the four holes of this class that are
*known and not yet closed* — logout blacklisting on an unverified decode,
`CsrfExemptAPIMiddleware` exempting session-cookie-only `/api/` requests, the
absence of refresh rotation and tracked sessions, and
`JWT_CREATE_USERS_FROM_TOKEN=True` being a staff-minting primitive by design
(default off). Listed so they are not rediscovered as news.

26 tests in `tests/test_admin_login_gate.py`; 13 of them fail on 0.37.0.

## [0.37.0] — 2026-08-24

### The serializer seam, written once instead of twenty-four times

`SerializerSeamMixin` is the seam that makes a stapel view swappable without a
fork: a host names a different serializer on a subclass and the library's HTTP
method bodies keep working. It is declared in system-design §8.1, it is quoted
in every library's MODULE.md — and the core never shipped it. So every module
wrote it: twenty-four copies across twenty-three libraries, byte-identical
below the docstring, one of them
inside `stapel-tools`' library template so that every *future* library is born
with the duplicate too.

Twenty-four copies of eight lines is not a maintenance cost worth a release on its
own. What makes it one is what the copies mean. A seam is a promise to a host
project, and a promise re-typed per library is a promise that can drift per
library — quietly, because nothing tests a mixin that only forwards attributes.
Two copies had already drifted (below), and neither drift was visible from any
other module. The framework's job is to make that class of divergence
impossible to write, not to notice it later.

`stapel_core.django.api.views` now carries:

- **`SerializerSeamMixin`** — the canonical superset: the two class attributes,
  the two getters, `None` meaning "this direction carries no serializer" rather
  than an error. Behaviourally identical to the twenty-one copies that agreed;
  a consumer deletes its local class, imports this one, and no call site moves.
- **`StapelAPIView`** — `APIView` + the seam + the two moves the hand-written
  bodies were already making at three hundred call sites:
  `validated_request_data(request)` and `serialized_response(payload)`. A view
  that asks for a request serializer it never declared now raises
  `ImproperlyConfigured`, not a 400: a view bug must not be reported to the
  client as their mistake.

Both are pinned by 23 tests over the semantics consumers actually rely on —
override resolution through the getter *and* through the attribute, per-request
getter overrides, MRO placement left of `APIView`, and the `None` direction.

**What was deliberately not unified.** Three of the twenty-four are real
divergences, not drift, and this release leaves them alone: stapel-auth
synthesizes its getters through `__getattr__` so a view with a dozen
serializers writes none; stapel-listings is a ViewSet module whose mixin hooks
DRF's own `get_serializer_class()` for per-action selection; stapel-mailtrap
declares the response direction only. Averaging those into the canon would have
been the same mistake as the duplication, in the other direction.

Consequently this mixin **never defines `get_serializer_class()`**. DRF's
`GenericAPIView` and every `ViewSet` already define it; a mixin sitting first in
the MRO that shadowed it would silently disable per-action serializer selection
in exactly the modules that need it most. That absence is a contract, and a test
asserts it.

Consumers are not migrated here — each removal is that library's own release.
MODULE.md carries the per-lib recipe (import, delete the local copy, floor-bump
the pin to `>=0.37.0`), including the two libraries that spell it
`SerializerSeamsMixin`, the one that folded it into a base view, and the
`stapel-tools` template that must be fixed or new libraries keep inheriting the
copy.

Additive only: nothing in 0.36.0 changes shape.

## [0.36.0] — 2026-08-24

### Observability, and a paginator that could not walk backwards

Three things, one theme: a signal that exists but cannot be followed is not
a signal.

#### `AnchorPagination` `direction=prev` returned the far end of the window

The bug is one missing `order_by`. A backward page filtered correctly — with
ordering `-id` and anchor 3, `id__gt=3` selects exactly the right rows — and
then ordered that filtered set by the **display** ordering and sliced its
head. On a newest-first list the head of `id__gt=3` ordered `-id` is the
newest row in the table, so paging back from anchor 3 in a ten-row set
returned 8, 9, 10. Not the adjacent page. The rows next to the anchor were
not merely mis-sorted, they were **unreachable**: every hop back landed on
the same extreme, so a client walking `prev` from the bottom of a list could
never arrive anywhere else. Ascending orderings had it symmetrically — the
oldest rows instead of the newest.

The `items[::-1]` a few lines down was the tell. It only makes sense over a
nearest-first fetch, which is what the query was supposed to be and never
was. So the fetch now uses the reverse of the declared ordering and the flip
back into display order becomes what it always claimed to be:

```python
# ordering="-seq", anchor=3, limit=3
# before: [10, 9, 8]   — the far end, and the same answer on every hop
# after:  [6, 5, 4]    — the page adjacent to the anchor, newest first
```

Two facts about the blast radius. First, the correct answer was already in
this repository: `eventstore.anchor.anchor_page` implements the same wire
contract for streams, and its `prev` branch reads ascending, trims, and
reverses — exactly right. One contract had two implementations and they
disagreed; the queryset one was the wrong one. Second, `stapel-chat` is the
only fleet consumer that exercises `prev`, and it had already noticed: its
history test asserts `len(seqs) == 2 and all(s > 2)` where every other test
in that class asserts an exact sequence. A loosened assertion is a defect
report written in the only language a test can write one in. With this
release that test can say `== [4, 3]`, which is what it meant.

Also fixed, in the same place: `prev` **without** an anchor served the head
page in reverse of the declared ordering — the one thing a paginator must
never do. There is no cursor to walk back from, so it now returns the head
page the way `next` would.

#### `stapel_core.observability` — the facade, built once

Every service reinvents four things, and the fleet had four different
answers to each: how a log line is shaped, where a number goes, where an
exception goes, and how any of them are tied together. The border is the one
we draw everywhere else — the framework **emits** through seams; Prometheus,
Grafana, Loki, Sentry and Alertmanager **collect and display**, and belong
to a deployment.

- **Structured logging.** `logging_config(service="chat")` is a `LOGGING`
  dict: one stdout handler, one JSON object per record, a mandatory field set
  (`ts, level, service, logger, msg, trace_id, span_id, correlation_id,
  causation_id, request_id`), exceptions decomposed into `exc_type` /
  `exc_message` / `stack`, and `REDACT_FIELDS` blanked **at the formatter** —
  a structured logger takes whatever `extra=` hands it, so the one place
  redaction cannot be routed around is the last one. `configure_logging()`
  for processes that never see Django settings.
- **Metrics facade.** `metrics.counter/gauge/histogram/timer(name, value,
  labels=…)`. A module instruments itself and never imports a client library;
  `METRICS_BACKEND` decides where the number lands — `PrometheusMetricsBackend`
  (default), `StatsdMetricsBackend`, `LoggingMetricsBackend`,
  `NoopMetricsBackend`, or yours. Two real backends, not one plus an
  interface, because a seam with a single implementation is a wrapper.
- **Error-reporting seam.** `report_error(exc, context=…, tags=…)` over
  `ERROR_REPORTER`, Sentry-shaped (`capture_exception` / `capture_message`
  with `level`, `tags`, `context`) and **no-op by default**. The default is
  the design: a framework that ships exceptions and their context to a third
  party unless you opt out has made a decision it has no standing to make.
  The in-flight trace ids ride along as tags, so the issue in the tracker and
  the lines in the aggregator are joined by `trace_id`.
- **Health/ready.** Not re-implemented. `/api/health/`, `/api/health/ready/`,
  `/api/health/live/`, `/api/metrics/` and `register_dependency_check` have
  shipped in `django.monitoring.health` for releases; they are re-exported
  (lazily) so the observability surface is one import.

Nothing in the facade raises into a caller. A missing client library, an
unreachable statsd, a label set that contradicts an earlier registration, a
reporter that itself fails — each is absorbed, logged once, and dropped.
Instrumentation that can take a request down fails precisely when the system
is already unhappy.

Optional dependencies degrade **with a name**. Without `prometheus-client`
the default backend still constructs, records nothing, reports `available =
False`, and check `W002` says so at `manage.py check` time; without
`sentry-sdk`, `SentryErrorReporter` does the same through `W003`. Never an
`ImportError` on a request path. All four checks (`W001` backend unbuildable,
`W002` unavailable, `W003` reporter, `W004` no `TraceContextMiddleware`) are
gated on evidence of adoption, so a service that never configured
`STAPEL_OBSERVABILITY` is not told about a backend it never asked for.

#### Correlation through the comm envelope — the part an APM cannot do

Generic Grafana and generic Sentry do not know about `stapel_core.comm`. A
request fans out into Actions and Functions across modules and services, and
without an id carried through, that is a scatter of log lines findable only
by reading everything in a time window. So the ids ride in the envelope:
`Event` gains `trace_id` (the whole operation), `span_id` (this hop),
`correlation_id` (the *business* operation, which may outlive one trace) and
`causation_id` (the message that caused this one — what makes a fan-out
reconstructible as a tree instead of a bag).

They fill from the ambient trace context at construction, so `emit()` inside
a request inherits it with no call site passing anything, and they are
`compare=False`: two events are the same event because of what they say, not
because of which trace observed them — every equality assertion written
before correlation existed still holds. `Event.from_json` restores them
explicitly instead of re-stamping with the reader's trace, which is exactly
the outbox relay's situation: it reads a row minutes later, in another
process, and the event still belongs to the operation that wrote it.

The loop closes on the far side. `comm.deliver()` and
`BaseBusConsumerCommand` bind `continue_trace(event)` around the handler, so
a subscriber's logs, metrics and its own emits join the operation that caused
them — no consumer subclass changes a line. `TraceContextMiddleware` starts
the trace at the edge, reading `traceparent` (W3C) or `X-Trace-Id` /
`X-Request-ID` / `X-Correlation-Id`, sanitizing every id it takes off the
wire (closed alphabet, length cap — an id from the network lands in every log
field and metric label the operation touches), echoing them on the response,
and recording `http_requests_total` / `http_request_duration_seconds` labelled
by the URL **pattern**, never the resolved path: a label with one value per
object id is how instrumentation takes down the system it measures.

Facade metrics need no wiring: `observability.exporter` registers the
backend's exposition into the `/api/metrics/` endpoint core already serves,
so a module's counter appears on the URL the deployment already scrapes — no
second endpoint, no second port, no scrape-config change.

Adoption is three lines:

```python
from stapel_core.observability import logging_config
LOGGING = logging_config(service="chat")
MIDDLEWARE = [..., "stapel_core.observability.middleware.TraceContextMiddleware", ...]
STAPEL_OBSERVABILITY = {
    "ERROR_REPORTER": "stapel_core.observability.errors.SentryErrorReporter",
}
```

#### Notes

- New extra `stapel-core[prometheus]` (`prometheus-client>=0.19`), folded into
  `[all]` and into `[dev]` — without it the suite would only ever exercise the
  degraded path of the backend every deployment gets by default.
- `docs/llms.txt` budget 4600 → 6400: the facade adds 25 called symbols across
  four surfaces plus two extension points. Raised, not fitted into by
  shortening intents — a trimmed-to-fit context file reads exactly like a
  complete one.
- Additive throughout. No existing signature, setting default or wire shape
  changed; the only behavior difference outside the new package is that
  `direction=prev` now returns the page it always claimed to.

## [0.35.0] — 2026-08-23

### The sixty lines every data owner writes by hand — `register_gdpr_owner`

stapel-gdpr 0.5.0 turned erasure into a protocol: the orchestrator creates
one `ErasurePart` per owner that claims the subject type, emits
`gdpr.erasure.requested`, and waits for a receipt. Nine libraries now answer
it — workspaces, profile, notifications, recordings, agent, docs, media,
billing, translations — and all nine answer it with **the same code**,
copied. Not similar code: the same receipt id derivation, the same
transaction, the same four guards, the same probe handler beside the same
erasure handler. The ninth copy (billing 0.9.0) was written the day this
release was queued.

A protocol implemented nine times is a protocol that disagrees with itself
nine ways, and the failure mode is not a crash — it is a receipt that says
an erasure happened. So the protocol now lives here, once:

```python
# stapel_recordings/apps.py
def ready(self):
    from stapel_core.gdpr import register_gdpr_owner
    from .erasure import erase_subject

    register_gdpr_owner(
        "recordings",
        ["account", "workspace", "meeting", "recording"],
        erase_subject,
    )
```

The library keeps exactly what is its own: `erase(subject_type, subject_key,
workspace_id) -> counts | None` — idempotent, counting what it removed,
`None` for "this key names nothing of mine". Everything around it is
protocol, and every arm of it is what the copies converged on:

- **`gdpr.erasure.requested`** → erase, then `gdpr.section.erased` carrying
  `counts` and a deterministic `receipt_id`
  (`<owner>:<subject_type>:<subject_key>:<correlation_id>`) **emitted inside
  the erase's transaction**. Derived rather than random, so an
  at-least-once redelivery mints the SAME receipt instead of a second one
  the audit trail cannot follow back; inside the transaction, so the receipt
  leaves iff the erasure committed. An owner that receipts a rollback is
  worse than an owner that stays silent — the orchestrator counts the
  receipt and finalizes.
- **A subject type this owner does not claim** → ignored, no receipt. The
  orchestrator created no part for it; answering would be answering for
  somebody else.
- **A malformed payload** → logged and dropped, not raised: a payload this
  shape will never parse, and raising would redeliver it until the broker
  gives up. **A key `erase` cannot parse** (`TypeError` / `ValueError` /
  `ValidationError`) → logged and **never receipted**; it names no row here,
  so receipting would claim an erasure that never happened. Anything else
  propagates, which is what redelivery is for.
- **`gdpr.owner.probe`** → `gdpr.owner.alive {owner, subject_types}` from
  the same module as the eraser. That co-location is the entire point of the
  probe: the answer is evidence that the erasure subscriber is *consumed*,
  not that a container is running somewhere. It reports the types registered
  in this process — a probe that echoed the host's `DATA_OWNERS`
  declaration back would confirm nothing.
- **`user.deleted`**, the pre-0.5.0 account signal stapel-gdpr keeps
  emitting for one minor (`legacy_user_deleted=True`, and only for an owner
  that claims `account`) → the same `erase("account", …)`. There is no
  second erasure implementation to drift, and when the handler goes no
  erasure logic goes with it.

Registering one owner name twice with the same terms is a no-op — a
`ready()` that runs twice must not double-subscribe; with different terms it
raises, because the second registration would silently win for some payloads
and lose for others.

`stapel_core.gdpr.pseudonymize(value, prefix="erased:")` is the same
collapse for the other duplicated function: the fleet's one keyed-HMAC
funnel (HMAC-SHA256 under `SECRET_KEY`, truncated to 32 hex, `erased:`-
prefixed and therefore idempotent), which stapel-video, stapel-agent and
stapel-billing each carried. A ledger-carrying owner erases the ids that
NAME the person and keeps the economics — the bill is the product's record,
without the person. A `SECRET_KEY` rotation splits pseudonyms; documented
and accepted fleet-wide, the alternative being a second key nobody rotates.

`gdpr.py` is a package (`gdpr/`) now — same import path, same exports, plus
`gdpr/owners.py`. The pre-0.5.0 `GDPRProvider` / `gdpr_registry` /
`GDPRServiceConsumerCommand` surface is untouched.

**Migration.** New owner libraries MUST use the helper. The nine that
predate it migrate on their **next minor** — not in this release: adopting
it bumps their `stapel-core` floor to 0.35.0, and nine floor bumps for a
refactor nobody asked for is not a migration, it is a fleet-wide rebuild.
The migration itself is a deletion: drop the library's `actions.py` GDPR
handlers and its `_receipt_id` / `_emit_receipt` / `pseudonymize` copies,
call `register_gdpr_owner` from `ready()`. MODULE.md ("Data owners") states
this, and the surface entry names it as what to reach for instead of a
hand-written `actions.py`.

### `eventstore.purge` — an erasure has no cut-off date

`purge(stream, older_than=…, filters=…)` has had `filters` since 0.24.0, and
a subject-scoped erasure still had to name a time it did not have: the bound
was mandatory, so "forget everything about this workspace" was written as
"delete everything about this workspace older than now" — a gate whose
correctness rests on a clock.

- `older_than` is optional. `purge("ws.audit", filters={"workspace_id": w})`
  removes that subject's whole history and leaves everybody else's alone.
- At least one bound is required. `purge(stream)` reads like "purge this
  stream" and would delete every row it has ever held, so it raises
  `ValueError` naming both ways to bound it.
- A backend whose `purge` predates `filters` — backends are a public seam
  (`STAPEL_EVENTSTORE["BACKEND"]` / `ROUTES`), and a store written against
  the old signature is still a valid `EventStore` — now raises
  `PurgeFiltersUnsupported` when handed one, instead of the `TypeError` that
  used to surface at the call site. Silently purging by time instead would
  erase rows nobody asked about and keep the ones somebody did. Unfiltered
  retention still reaches such a backend unchanged;
  `purge_accepts_filters(backend)` is the signature check behind it, exposed
  because a caller that must choose deserves to ask.

The Postgres/SQLite backend applies payload filters through the same JSON
lookup `query` uses, so what a filter selects for deletion is exactly what
it selects for reading.

## [0.34.0] — 2026-08-22

### A durable NATS consumer silently ignored every config change after its first boot

**The defect class: a seam that is silent on both sides.** A service adds a
subscription topic. Its worker starts, logs
`consuming durable=chat-service_actions subjects=[…, 'stapel.evt.user.created', …]`
— exactly the widened list the code declares. Publishers publish. The
events reach the stream. The handler never runs, not once, for as long as
the durable lives. Nothing raises, nothing warns, no metric moves; the log
line the operator would check to diagnose it is the one telling the lie.

The cause is in nats-py, and it is one line of control flow:

```python
# nats/js/client.py — pull_subscribe()
if durable:
    await self._jsm.consumer_info(stream, durable)
    should_create = False      # ...and `config` is never looked at again
```

`pull_subscribe(durable=…)` BINDS to an existing consumer and throws away
the `ConsumerConfig` it was handed. A durable outlives the process that
created it, so the consumer keeps whatever `filter_subjects` it was born
with — forever. Every topic added after the durable's first boot is
delivered to a filter that does not match it. This was proven live, hop by
hop, on a client fleet.

Nothing about this is specific to subjects. `ack_wait` drifts the same
silent way (a durable born with the 30s default redelivers messages a
handler is still retrying), and so does `ack_policy` (`none` makes every
`msg.ack()` a no-op).

**The fix — reconcile on bind, or refuse to run.** `NatsJetStreamBus`
now fetches the live consumer config before binding and compares it,
field by field, against the declared one:

- **Reconcilable** (`RECONCILABLE_FIELDS`) — `filter_subject(s)`,
  `ack_wait`, `max_deliver`, `max_ack_pending`, `backoff`, `description`,
  `metadata`, `inactive_threshold`, `num_replicas`, `rate_limit_bps`,
  `sample_freq`, `headers_only`. Drift here is **updated in place**: the
  edit goes through `CONSUMER.DURABLE.CREATE` against the existing durable
  (`js.update_consumer` where the client has one, `js.add_consumer`
  otherwise), which the server applies without touching `delivered` or
  `ack_floor`. Verified on nats-server 2.14.5: publish 3, ack 2, widen the
  subjects — `ack_floor.consumer_seq` stays `2` and the next delivery is
  message #3. The consumer is **never** deleted and recreated; that would
  reset the floor and replay the entire stream through the handler.
- **Immutable** (`IMMUTABLE_FIELDS`) — `ack_policy`, `replay_policy`,
  `deliver_subject`, `deliver_group`, `max_waiting`. The server will not
  change these on a live consumer, so the boot **fails loudly** with
  `ConsumerConfigConflict`, naming the durable, the drifted fields and
  both subject sets. A crash-loop with a named cause beats silent
  deafness; whether to rename the group or accept a replay is an
  operator's call, not a boot sequence's.
- **Start position** (`START_POSITION_FIELDS`) — `deliver_policy`,
  `opt_start_seq`, `opt_start_time` — is compared by neither list. These
  decide where a consumer *starts*; an existing durable is long past that
  point, and a difference is history rather than drift.

Fields the backend does not declare are left alone: an operator who tuned
`max_ack_pending` by hand keeps their tuning.

Whatever the server answers, the reconciliation is verified against it
afterwards (`assert_consumer_matches`), for freshly created durables too —
so a server that accepts an edit without applying it also cannot leave a
deaf worker running. Startup now logs one of

```
NatsJetStreamBus reconciling durable=… in place — drift: {…}. Subjects before=[…] after=[…]
NatsJetStreamBus durable=… verified against the server: subjects=[…]
NatsJetStreamBus consuming durable=… (matched|reconciled|absent) subjects=[…]
```

**Behaviour change** (hence the minor, not a patch): a consumer whose live
config cannot be reconciled now refuses to start where it previously
started and received nothing. Deployments carrying such a durable will see
the crash on the next deploy — which is the point.

New public names in `stapel_core.bus.backends.nats`:
`ConsumerConfigConflict`, `reconcile_durable`, `assert_consumer_matches`,
`consumer_drift`, `subject_set`, `RECONCILABLE_FIELDS`,
`IMMUTABLE_FIELDS`, `START_POSITION_FIELDS`.

## [0.33.2] — 2026-08-22

### Fix — `replay_done` was missing from `RESERVED_FRAME_TYPES`

`stapel_core.comm.signals.RESERVED_FRAME_TYPES` was meant to mirror every
frame type the `stapel-realtime` wire protocol owns, so that `signal()`
refuses a module that tries to name a courtesy frame after one of them. The
substrate's `REPLAY_DONE` (`"replay_done"`, sent to mark the end of a
resumable client's catch-up window) was never added to the core's set —
`stapel-realtime`'s own cross-package test
(`tests/test_envelope.py::TestCoreAgreement::test_the_protocol_owns_exactly_the_names_the_core_reserves`)
pinned this exact gap as `extra == {"replay_done"}`. Left unfixed, a module
could legally `signal(stream, "replay_done", …)`, and a resuming client
would misread that courtesy frame as the end of its own replay.

`replay_done` is now reserved alongside the other ten protocol frame types
(`hello`, `welcome`, `replay`, `live`, `ephemeral`, `ping`, `pong`,
`resync`, `kick`, `error`); `signal()` raises `InvalidSignalType` for it,
matching the other reserved names.

## [0.33.1] — 2026-08-22

### Fix — `Event.to_json()` dropped the partition key

`to_json()` popped `key` before serialising, so a keyed event lost its
routing key on any round trip through a storage/wire boundary — the
transactional outbox is exactly that: `event_json = event.to_json()` on
write, `Event.from_json(row.event_json)` on delivery (`django/outbox/models.py`,
`django/outbox/relay.py`). Once `event.key` came back `None`,
`KafkaBus.publish()` fell back to `event.event_id` — a fresh random UUID
per message — for the producer partition key. Same-key events (e.g. every
`listing.published` for one listing) landed on different Kafka partitions
instead of one, so per-key ordering silently degraded to round-robin.
Direct publishes (no outbox — `OUTBOX_ENABLED=False`, or the in-memory/NATS
transports) never round-tripped through JSON with the key attached, which
is why nothing caught it: NATS partitions by subject, not by this field.

Fix is additive: `key` is now included in the envelope JSON, and
`Event.from_bytes`/`from_json` read it back with `d.get("key")`, so
payloads written before this release (no `key` field at all) still
deserialize with `key=None`, unchanged from today's behavior.

Also noted while reading this path, filed as a separate concern rather
than fixed here: the outbox table (`OutboxEvent`) has no retention/purge —
dispatched rows accumulate forever. Tracked in
`stapel-realtime-design.md` §11.5's adjacent-defects note; no GitHub issue
exists in `usestapel/stapel-core` yet.

## [0.33.0] — 2026-08-22

### Signal — the fourth comm primitive

Action, Function and Task all address **code**. The meaning none of them
covers is the one every module ends up wanting: *"show this to a live
observer, if one is watching."* `stapel-realtime-design.md` §3 names it and
this release lands the emitter half:

```python
from stapel_core.comm import signal

signal(f"recordings:ws:{workspace_id}", "recording.status",
       {"recording_id": str(rec.pk), "status": rec.status})
```

At-most-once and ephemeral: delivery only to whoever is connected at the
moment of the emit, ordering only within one stream key, never ahead of the
transaction it describes (`transaction.on_commit`, no outbox row). Nothing
else is promised — a lost frame is correct behaviour, because the truth stays
in the DB behind REST and a signal is a reason to refetch, not the state
itself. That is exactly what separates it from an Action: an Action is a debt
to the system (outbox, at-least-once, subscribers obliged to handle it), a
Signal is a courtesy to a screen. The canonical bridge runs the useful way
round — an `@on_action` handler turning a committed fact into a `signal()`.

Addressing is canonical and validated on every emit:
`<mod>:<scope_type>:<scope_id>[:<topic>]`, built with `stream_key()`. The
scope is *part of the name*, so a group physically cannot cross a workspace;
a malformed key raises `InvalidStreamKey` even with delivery switched off, so
the no-op default still gates the canon. The wire v1 envelope is
`{"v", "type", "stream", "payload"}` — `stream` optional in the schema but
populated from day one (that field is what makes a multiplexed socket
possible later without breaking the envelope), and deliberately no `seq`:
frame kind is structural, so an ephemeral frame can never be persisted as
journal state.

Delivery is an axis, `STAPEL_COMM["SIGNAL_TRANSPORT"]`, closed by default.
Core ships the emitter only — stdlib, no channels, no redis, no ASGI —
because pulling Channels into core would tax 26 libraries for a surface three
modules have and no host mounts, while putting the emitter in the delivery
library would make `recordings` depend on Channels for one call. Emitting has
to be free or modules quietly stop signalling. The separate `stapel-realtime`
library registers itself into the seam with
`register_signal_transport("channels", …)`; the contract is
`transport(stream_key, frame)`, called after commit, allowed to fail (the
frame is dropped and logged — a courtesy to an observer must never break the
caller). A misconfigured axis would otherwise be the perfect silent failure,
so it is boot-gated: system check **`stapel_core.comm.E003`** fails a host
whose `SIGNAL_TRANSPORT` names nothing importable and callable.

### realtime-check — the border that stops the fifth WebSocket stack

The fleet already has four independent realtime implementations (video lobby,
chat, studio-dialog, runner-protocol); three of them re-invent the same 80% —
JWT on the socket, close codes, resume protocol, group fan-out — and no host
mounts any of the three. CI never noticed, because every library is green in
isolation. Per the canon, the fix is a mechanism, not a paragraph:
`python -m stapel_core.lint.realtime_check .` (wired into CI next to
emit-check) draws the border by asking who is on the other side of the
socket. A human in a browser → `stapel-realtime`, emitting through
`comm.signal()`. Our own process → a named application protocol
(`stapel-runner-protocol`) that owes an answer to "why not a Function/Task".

Errors: **RT001** a Channels consumer, **RT002** hand-rolled socket auth
middleware (the fleet has one home, `stapel_core.django.jwt.channels`),
**RT003** a raw `websockets.serve()` server. Warnings: **RT004** a
hand-rolled SSE endpoint, **RT005** direct channel-layer fan-out instead of
`comm.signal()`. Escape hatch for a genuine one-off:
`# realtime-check: ok — <reason>`. The four existing implementations are
grandfathered by an allowlist qualified by distribution name (the fleet's
flat layout makes a bare `consumers.py` suffix meaningless), where every
entry names the migration phase that deletes it — a debt register that
shrinks and never grows.

## [0.32.0] — 2026-08-21

### emit-check gains EMIT005 — a declared `emit_*` helper nobody calls

`stapel_listings/events.py`'s `emit_listing_updated` was fully written and
schema-backed, and had zero call sites anywhere in the package: an event the
module promised but never actually fired, invisible to CI because the
existing emit-check rules (EMIT001-004) only look at how an emit call is
*wrapped*, never at whether the wrapper itself is *used*. The stapel-search
design doc's contract gate (`stapel-search-design.md` §11) names this the
same "declared ⇒ unwired" disease its own index-lint layer guards against,
and asks for the fix to land in the emit gate directly, ahead of any
stapel-search code.

`lint/emit_check.py` now also flags **EMIT005**: a module-level `emit_*`
function (never bare `emit` — that name is the library primitive, meant to
be called by every *consumer* of a package, not from within it) with no
call site anywhere in the files given to one invocation of the tool. The
check pools every declaration and every call name across the whole scanned
tree first, since the realistic shape is cross-file — the helper lives in
`events.py`, the call site is in a service or view module elsewhere in the
same package. Suppress a helper that is genuinely wired only from outside
the repo with the same `# emit-check: ok — <reason>` pragma the other four
rules already use, appended to the `def` line.

Known limitation, by the same pragmatic-AST-pass design as EMIT001-004: only
module-level `def`/`async def` nodes are seen (a nested function or a class
method named `emit_*` is invisible in both directions), and only actual
`ast.Call` sites count — a helper only ever passed by reference (e.g.
`signal.connect(events.emit_foo)`) reads as unwired and needs the pragma.

## [0.31.0] — 2026-08-21

### `request_notification` gains `telegram_chat_id`, the third direct address

stapel-notifications 0.13.0 made telegram a fourth delivery channel, and its
consumer already reads `telegram_chat_id` off the `notification.requested`
payload alongside `email` and `phone`. Nothing could put it there: the core
producer helper had no such argument, and the emit schema is
`additionalProperties: false`, so a producer publishing the event by hand was
the only way through. The direct-address family was two thirds of the way
across the seam.

`telegram_chat_id` now behaves exactly like the two addresses beside it — a
`str | None` keyword, always present on the payload, `["string", "null"]` in
`notifications/schemas/emits/notification.requested.json`, counted by the
recipient guard (a telegram-only request publishes instead of returning
`False`) and usable as the partition key when it is the only address given.

Additive on both sides: the new schema property is optional, an older
producer's payload still validates, and a consumer that ignores the key sees
what it saw before. The immediate caller is stapel-forms' resend-to-telegram
path, where the destination chat comes from the form's own configuration
rather than from a `UserContact` row.

## [0.30.1] — 2026-08-16

### Fixed — the contract artifacts, which 0.30.0 shipped stale

0.30.0 was tagged with `docs/capabilities.json` still saying 0.29.0: the
version was bumped without re-running `make contract`. Four contract tests
caught it in CI and the release never published. No code differs from 0.30.0;
this is the artifacts catching up. Tracker #169, verbatim.

## [0.30.0] — 2026-08-16

### A configured seam that nothing routes to is not a hole

`check_shipped_scope_provider` takes `surface_mounted` (keyword-only, default
`True`, so callers that have not started measuring keep today's behaviour). When
it is `False` the finding degrades from Error to Warning.

The case is real and the fleet uses it on purpose: a module installed for its
provider seam and its subscribers, with its own URL surface left unmounted,
because the host owns the rooms/boards and the library owns a provider or two.
There the shipped scope provider decides nothing — nothing routes to the code
that would consult it. Refusing that boot demands a provider that provably never
runs. A client hit exactly this on 2026-08-16: `stapel_video.E009` kept the
sandbox backend down over a tenancy hole the deployment does not have, while the
same file's `E008` was already gating on a URLconf walk and passing.

Warning rather than silence, because the measurement is honest about its own
limit: a URLconf walk cannot see a host calling the module's `services` from its
own Python. The reading is "configured open, consulted by nothing today, and
that changes the day you mount it" — and the hint says so.

### `module_urls_mounted` — the walk itself moves into core

`stapel_core.django.mounts.module_urls_mounted("stapel_x")` answers whether any
view from a module is reachable in this deployment's URLconf. Walked, not
reversed: a host may mount an include under any prefix and namespace, and a
`reverse()` by name would read that as "not mounted". An unloadable URLconf
answers `True` — Django's own url checks report that, and a caller must not turn
one defect into two.

It was a private helper copied inside stapel-video. Every module that ships a
scope seam needs the same question, so the mechanism belongs one layer down
rather than re-copied per library.

## [0.28.0] — 2026-08-16

### A one-time code is not a row

`stapel_core.verification.codes.OneTimeCodeStore` — the TTL-scoped, hashed
store an OTP flow keeps its codes in instead of a table. It joins the challenge
and grant stores already in this package: the mechanism lives here, the policy
(lifetime, attempt budget, code length, delivery) stays with the caller and is
passed in on every call.

Two defects of the table are closed by construction. **The code no longer rests
in the clear**: what is stored is an HMAC-SHA256 digest keyed by `SECRET_KEY`
and salted per entry, so a reader of the store holds nothing replayable, and a
six-digit code's million preimages cannot be swept offline without the app
secret — which is what would have made a bare digest decorative. The
identifier is hashed into the key too: cache keys are readable to anything that
can `SCAN` the instance, and a plain one would publish who is signing in right
now. **Expired entries no longer need a sweeper**: the entry's TTL *is* the
code's lifetime, so nothing accumulates and no host has to remember a beat
schedule for it.

**Absence and wrongness are different facts**, and `check()` refuses to fold
one into the other. `NOT_FOUND` means the wait expired — aged out, already
spent, or the cache restarted — and the honest answer is an invitation to start
over, not "invalid code". `MISMATCH` means the digits were wrong. Telling a
user they made a mistake when the system merely stopped waiting is the same
defect as rendering "we could not ask" as "you may not".

**The attempt budget lives inside the entry**, not beside it: one record, one
TTL, one death. A counter outliving its code re-blocks a fresh request; a code
outliving its counter hands back an unlimited guessing budget. The block is
deliberately a separate key with its own lifetime, because a block must survive
the code it killed. A wrong guess bumps the counter without touching the
deadline — guessing must not extend the wait.

**Everything fails closed.** An unreachable cache yields `UNAVAILABLE` from
`check()` and raises `StoreUnavailable` from the write paths; it never yields
`OK`, and `send_wait()` refuses to read an outage as "no limit applies".

Redis is not durable and this is a deliberate acceptance, not an oversight: a
restart drops every pending code, the user requests another, and because a
dropped entry is indistinguishable from an aged-out one, the "the wait expired,
ask again" message is already true for that case.

## [0.27.0] — 2026-08-15

### The layer that lied

A live stand ran twelve hours against an unmigrated schema while reporting
healthy, because every layer was allowed to stay silent. Three of the classes
behind that are closed here.

**The schema probe belongs in the framework.** `stapel_core.django.monitoring
.schema_health` answers "is the running code's schema at head" — lifted from a
product-local copy that was duplicated per service because there was nothing
to import from. `CommonDjangoConfig.ready()` registers it, so a service gets
the answer without wiring anything, and a product carrying its own copy can
delete it. Its earned properties are the point and are pinned by tests: a
determined verdict is cached for 30s while a **non-answer is never cached** (a
pinned "I could not tell" makes a two-second blip outlive itself); a database
error is a `warning` with **no stack** and anything else gets one; and
`schema_at_head` is **omitted** when undetermined rather than dropped to zero,
so a drift alert has nothing to fire on when nobody could ask. Registered
non-critical: drift must not pull every backend out of rotation during a
normal rolling migration.

**The dependency-check contract has a third state.** `register_dependency_check`
did `ok = bool(probe())`, so a sentinel meaning "unknown" coerced to `True`
and rendered as healthy — a third state was not merely unsupported, it was
silently wrong. A probe may now return `None`. `/api/health/` reports it as
`"unknown"`, distinct from `"error"`; `stapel_dependency_up` is **omitted**
for that dependency while the always-emitted `stapel_dependency_probe_ok`
drops to `0`; and — the part that matters most — `readiness_probe` does
**not** 503 on an undetermined critical dependency. An inability to ask is not
proof the dependency is down, and taking a service out of rotation on it
converts a blip into an outage, since every replica loses the same probe at
the same instant. A probe that *raises* is still an error, deliberately: "I
could not ask" is said on purpose, by returning `None`, so it can never be
confused with a bug in the probe.

**A settings list from the environment is refused, not silently mangled.**
`AppSettings._raw` returned `os.environ.get(key)` as a raw string with no
parsing, so `DATA_OWNERS=auth,profiles` was iterated character by character
into thirteen owners named `a`, `u`, `t`, `h`, `,` — every one of them a
`str`, so the type checks passed and erasure was certified against nonsense.
Any key whose declared default is a `list`/`tuple`/`set`/`frozenset`/`dict` now
raises `ImproperlyConfigured` naming the key, the shape and the reason, and
the new `stapel_core.conf.E002` system check finds it at `manage.py check`
time instead of at whatever first read happens in production. Refusing beats
parsing: `DATA_OWNERS` entries are legally a bare name *or* a dict, so any
format chosen here is right for some values and lossy for others. Scalars are
untouched — the environment is what they are for.


### i18n — a monolith's own app can satisfy the registry gate honestly

The pairing gate resolved a package's registry export at `<top-level package
dir>/docs/errors.json` and nowhere else. A monolith's local apps have no such
place: `accounts`, `rooms`, `calendar_app` are apps inside one project, not
wheels with a `docs/` of their own, so a product's four apps produced four
E `no_registry_export` findings for doing nothing wrong. A gate an entire
supported topology cannot satisfy is not a gate, it is a tax.

Where the export lives now follows what the package **is**. A distributable
still carries it inside its wheel — the only place a consumer who installed it
can look — and that is what the resolver reads first. A package with no
installed distribution, living inside the project root, is declared instead by
the project's own export: `<BASE_DIR>/docs/errors.json`, or
`STAPEL_I18N["REGISTRY_EXPORT"]` where a project keeps it elsewhere. That is
the artifact `generate_error_keys` already writes and projects already commit,
so a monolith satisfies the gate with the file it has, not with an exemption.

Both reasons the gate exists survive intact. A library shipping catalogs with
no registry export is still red **inside a project whose export declares every
one of its codes** — something that ships as a wheel carries its own export or
it has none, and no project export stands in for it (pinned against a real
installed distribution, dist-info and all). And the project export answers for
a code only where it attributes that code to that app: it cannot become a
place to launder a neighbour's keys, and a translated key the export does not
claim for its owner is `unexported`. An entry that attributes nothing still
counts — a pre-`owner` artifact declares its codes, exactly as an un-attributed
key counts as owned in `owned_keys`.

`STAPEL_I18N["REGISTRY_EXPORT"]` is env-closed: it decides which file the gate
accepts as a project's declaration of its codes, and a stray variable of that
generic name would turn a red into a green from outside the repo.

Three mechanisms that existed and reached nobody. A predicate with no
consumers, a setting nothing read, and a guard nothing called.

### The third principal state

The fleet's authorization vocabulary has two words — anonymous and
authenticated — and views treat the second as sufficient. It is not. A
registered account with no accepted, unsuspended membership in any workspace
is neither: it is a **guest**, and stapel-workspaces has said so since the
mandate-model vardict (`permissions.is_guest` / `has_active_mandate`). That
predicate had **zero consumers outside its own package**, and in a split
deployment no sibling could reach it: the workspaces comm surface publishes
`check_membership` and `check_capability`, both workspace-scoped, and neither
answers "does this user hold a mandate anywhere".

`stapel_core.django.mandate` is that missing word. `MandateState` has three
values — `ANONYMOUS`, `GUEST`, `MANDATED` — and a fourth outcome that is not
one of them: `MandateLookupUnavailable`, for a question that could not be
asked. A failed lookup is never reported as `GUEST`. `HasWorkspaceMandate`
(`django.api.permissions`) is the DRF gate: three answers, and a 503
(`error.503.mandate_unavailable`) where a caller might have expected a 403,
because an unanswerable authorization question degrades to refusal, not to a
verdict about the user.

**`IsNotAnonymousUser` is untouched and still means what it says.** Widening
it was the option not taken: a class that reads as "is a real user" must not
quietly start meaning "holds a mandate", and that exact confusion is why an
earlier fix missed. The two classes stay two, and the surface index now says
so (`instead_of` names the older one).

The question travels over the comm Function `workspaces.check_mandate` —
reachability decided by `function_unreachable_reason`, so it is right for
every transport — and falls back to the in-process predicate when
`stapel_workspaces` happens to be installed, which is what lets a monolith use
this today. **The provider half belongs in stapel-workspaces** and is not in
this release; `MANDATE_SCHEMA` / `MANDATE_RESULT_KEY` are the contract it
implements.

A deployment wired for neither refuses loudly: every mandated view answers
503, `stapel_core.mandate.E001` names the views and the missing wiring at
`manage.py check` / `stapel_preflight`, and the finding is security-critical
so no blanket line mutes it. Not on the boot-gate roster — it resolves the
URLconf, the re-entrancy trap that list already excludes `stapel_mounts` for.

**Cache:** answers are cached per user for `STAPEL_MANDATE_CACHE_SECONDS`
(default 30, `0` disables). Invalidation is not a TTL alone:
`workspace.member_removed` and `workspace.member_suspended` drop the entry as
they arrive, wired from `CommonDjangoConfig.ready()`. The TTL bounds the bus
failing, not the normal path. Grants may lag by up to the TTL (that direction
fails toward refusal); a non-answer is never cached at all.

### `SILENCED_SYSTEM_CHECKS` becomes visible

Nothing in the fleet read it. stapel-core, stapel-auth, stapel-workspaces and
stapel-tools name it only in check hints ("silence with SILENCED_SYSTEM_CHECKS
if ..."), so any project could mute any library's security check with one line
and leave no signal for an operator, a reviewer or a gate.

`stapel_core.django.check_guard` reports what is being silenced (W001) and
refuses the blanket route for checks a library declares security-critical
(E001). Two halves, and neither can drift from the other:

* **the marking lives with the check** — `declare_security_critical(id, why)`
  returns the id, so the module constant *is* the declaration;
* **the finding refuses to go quiet** — `SecurityCriticalError` /
  `SecurityCriticalWarning` override `is_silenced()`, so
  `SILENCED_SYSTEM_CHECKS` does not apply to them.

The route out is per-check, explicit and greppable, and carries a reason:

```python
STAPEL_SECURITY_CHECK_WAIVERS = {"stapel_auth.E004": "why this deployment is different"}
```

A waiver reports itself at every boot with its reason (W002); a blank reason
waives nothing (E002); a waiver for a non-critical id says so (W003).

**Breaking, on purpose:** four of core's own checks are now marked, so a
deployment silencing any of them by the blanket route goes red —
`stapel_core.cors.E001` (allow-all origins with credentials),
`stapel_core.auth_backends.E003` (a backend that resolves a principal without
checking a secret), `stapel_core.blacklist.W001` (the revocation fail-open
hatch), plus the new `stapel_core.mandate.E001`.

### `guard_secret` stops being a call somebody has to remember

`django/prodguard.py` has shipped `guard_secret` (placeholder prefixes,
`MIN_SECRET_LENGTH = 50`) and `guard_db_password` since 0.8.1, imported by
exactly one thing: the prod settings tier stapel-tools *generates*. A project
not scaffolded by `stapel-create-project`, or scaffolded before the template
grew the call, gets nothing — and nothing detects the absence, because
`manage.py check` cannot report an `ImproperlyConfigured` a settings module
never raised. That is how a six-character `SECRET_KEY` boots production.

The same two functions now run from the check registry every project already
inherits (`stapel_core.django` in `INSTALLED_APPS`), on the boot-gate roster
so they reach gunicorn, where the settings-module call would have run and
didn't. The check *calls* the guards rather than restating their rules. No
finding ever carries a value.

`STAPEL_PRODGUARD` is `"auto"` (default) | `"enforce"` | `"off"`. Auto
enforces in any process that is neither `DEBUG` nor a test run — a library's
own suite configures a short fake `SECRET_KEY` and no `DEBUG`, and a check
that turns every repo's CI red is a check that gets silenced wholesale on day
one. `"off"` reports itself (W001); an unreadable value means auto, never off.
`STAPEL_PRODGUARD_SECRETS` names further settings to hold to `guard_secret`.
The database password is only asked for where the engine has one.

### Added

- `stapel_core.django.mandate`: `MandateState`, `mandate_state`,
  `has_mandate`, `MandateLookupUnavailable`, `mandate_seam_unreachable_reason`,
  `invalidate_mandate_cache`, `subscribe_mandate_invalidation`,
  `MANDATE_FUNCTION` / `MANDATE_SCHEMA` / `MANDATE_RESULT_KEY`.
- `django.api.permissions.HasWorkspaceMandate`, `MandateUnavailable`.
- `stapel_core.django.check_guard`: `declare_security_critical`,
  `SecurityCriticalError`, `SecurityCriticalWarning`, `security_critical_ids`,
  `waivers`, `STAPEL_SECURITY_CHECK_WAIVERS`.
- `django.prodguard.check_production_secrets`, `prodguard_mode`.
- `error.503.mandate_unavailable` (+ ru/es catalogs).
- Boot-gate roster: `stapel_check_guard`, `stapel_prodguard`.

### Upgrade

Two of these can refuse a worker, which is what a minor bump is for. Before
deploying, run `manage.py check` (or `manage.py stapel_preflight`) on each
service and read the findings:

1. `stapel_core.prodguard.E001`/`E002` — a placeholder, empty or under-50
   character `SECRET_KEY`, or the shipped database password. This is a real
   finding about a real deployment; fix the value. `STAPEL_PRODGUARD="off"`
   exists for a staged rollout and reports itself every boot.
2. `stapel_core.check_guard.E001` — a `SILENCED_SYSTEM_CHECKS` entry that is
   now security-critical. Either drop the silencing and fix the finding, or
   move the id to `STAPEL_SECURITY_CHECK_WAIVERS` with a reason.

Nothing else changes behaviour: `HasWorkspaceMandate` is opt-in per view, and
`stapel_core.mandate.E001` is silent until a view uses it.

## [0.26.0] — 2026-08-15

The error registry and the error catalogs are two halves of one contract, and
nothing connected them. An ownership move stripped ten GDPR keys from a
service's catalogs while its registry kept declaring them; the codes existed,
no catalog carried them, and a Russian user read English sentences. No gate
went red anywhere. This release makes that shape impossible.

### The two scopes both stay — they answer different questions

`generate_error_keys` is instance-scoped and stays that way: its companion is
`schema.json`, and a consumer of a service needs every code that service can
emit, including codes owned by co-mounted modules. `translate_catalog` is
ownership-scoped and stays that way: that scoping is what removed 410
duplicated entries. The defect was never either scope. It was that no artifact
and no gate joined them.

### `owner` per registry entry

`build_error_registry()` now emits `owner` alongside `code`, `status`,
`params`, `remediation` and `en`. A consumer can pair a code with the owning
package's catalogs without knowing the mount graph — that implicit knowledge
is what broke.

**Breaking:** the registry shape changed, so every repo's drift gate goes red
until `docs/errors.json` is regenerated. That is deliberate: the gates carry
the migration.

### Two gates, one per direction

`generate_error_keys` refuses to write when a declared code's owner ships a
language that lacks the key. An owner with declared codes and no catalogs at
all is a printed counter, not an error — an owner that never claimed a
language has coverage debt, not a broken translation contract, and blocking it
would make i18n adoption a precondition of declaring error codes.

`check_translation_catalogs` gains the reverse: catalogs for owned keys with
no registry export, and a translated owned key the export omits.

### stapel-core ships its own registry export

41 keys, all owned by core. The common errors moved here by the ownership fix
reached no consumer in any locale, in any repo — any consumer written the
obvious way skipped core entirely, because core published only one half.

### Fixed: registration by import side effect

`stapel_attributes` registered its 12 keys only when a serializer happened to
be imported, so registry emission depended on whether the schema was built
first. The embedding apps force the registration; command-only emission is now
byte-identical to the full pipeline.

## [0.25.0] — 2026-08-15

The hardening wave: every item here is a mechanism that already existed and
sat on the wrong path or guarded the wrong population. Three of the four
change runtime behaviour, and one of them can refuse to start a worker —
hence the minor bump. Read the upgrade notes.

### Security — a revoked access token no longer authenticates

`TokenManager.validate_access_token` held the blacklist it was constructed
with and deliberately did not consult it; its docstring said "caller should do
that separately". Callers split into two populations. The ones that
remembered: `JWTAuthMiddleware`, the DRF `JWTCookieAuthentication`, channels,
and assorted stapel-auth views. The ones that did not: **`JWTAuthBackend`** —
the Django auth backend a client fleet wires — `stapel-auth/sessions/services.py`,
`openid/views.py`, and every future caller of `jwt_provider.validate_token`, a
method that reads as "validate this token" and silently meant "validate
everything except revocation". On those paths a user who logged out kept
authenticating until the token expired on its own: up to a full access-token
lifetime, and on the refresh path up to a week.

**Revocation moved inside the validation seam. `validate` now means valid.**

- `TokenManager.validate_access_token` / `validate_refresh_token` refuse a
  blacklisted jti when the manager holds a blacklist. The jti is read from the
  signature-verified payload, never from an unverified decode. A manager
  constructed with no blacklist behaves exactly as before and touches no cache.
- `JWTProvider.validate_token` additionally refuses a token belonging to a
  blacklisted user — a django-layer concept that stays in the django layer.
  `JWTProvider.refresh_access_token` runs both checks *before* minting: the
  mint is the one operation that outlives the credential presented for it. The
  old "IMPORTANT: Caller MUST check blacklist before calling this" contract is
  deleted, because a contract whose violation is silent admission of a revoked
  token is not a contract.
- `JWTAuthBackend` is deliberately **not** patched. It inherits the fix through
  the provider, and the regression test asserts it fixed without touching it —
  patching the backend would have been the N-patches shape, leaving the next
  `validate_token` caller to reopen the hole.

0.24.0 already made both blacklists fail closed on every backend
(`STAPEL_BLACKLIST_FAIL_OPEN` is the single, W-checked escape hatch), so the
store is trustworthy and the original excuse for keeping the check out of the
validation path is gone. A cache outage now yields 401s on the bypass paths
too — the failure is honest and uniform instead of path-dependent.

Cost: marginal, and mostly already paid. `JWTAuthMiddleware` is in
`COMMON_MIDDLEWARE`, so most fleet requests already do the jti and user-level
cache GETs; for them this adds one duplicate jti GET on the access path
(Redis sub-ms, LocMem µs). The paths that gain a *new* GET are exactly the
paths that until now skipped revocation. That GET is the fix.

**Upgrade note.** Strictly stricter; no schema, no data migration. The only
observable change for a correct deployment is that logout and revocation start
working on every path, immediately. Any caller that relied on `validate_token`
ignoring revocation (none found in-fleet) must stop.

### Added — `manage.py check` names a per-process revocation store

`stapel_core.blacklist.W002` (W-level, tag `stapel_blacklist`, silent under
`DEBUG`). Both blacklists write to the default Django cache. With
`LocMemCache` that store lives inside one worker: a logout served by worker 3
revokes the token in worker 3 and nowhere else, and the next request —
balanced to worker 1 — authenticates the token the user just killed. Nothing
surfaced this; the revocation call returns success either way. Now that
revocation is enforced inside the validation seam, this is the difference
between "revocation works" and "revocation works one time in N".

### Security — the E-gates now run under gunicorn, and can refuse a worker

Django runs system checks for management commands and `runserver`. It runs
**none** for `gunicorn config.wsgi:application` — and that is exactly how every
generated Stapel project boots (stapel-tools emits that CMD and a bare
`get_wsgi_application()`, with no migrate/check step in front of it). The
entire 0.24.0 E-gate wave therefore guarded developer laptops and CI, and may
have guarded production not at all. A gate that only fires where the damage is
cheap is decoration.

`stapel_core.django.boot.BootGateMiddleware`, inserted at **index 0 of
`COMMON_MIDDLEWARE`**. `get_wsgi_application()` builds a `WSGIHandler`, whose
`__init__` calls `load_middleware()`, which instantiates every middleware — so
under gunicorn this runs at worker boot, before any request is served. The
middleware runs an allowlist of check tags in its `__init__` and:

- raises `ImproperlyConfigured` listing **every** ERROR-level finding's id,
  message and hint verbatim (all of them, not the first: an operator who has to
  redeploy to discover the second misconfiguration learns to distrust the
  gate), then
- raises `MiddlewareNotUsed` on success, so Django unhooks it and the
  per-request cost is zero. The gate runs once per worker.

Every project that builds `MIDDLEWARE` from `COMMON_MIDDLEWARE` is covered on
its next core bump, with no entrypoint edit anywhere in the fleet. ASGI and
channels take the same path. `AppConfig.ready()` was rejected as the seam:
`populate()` ordering is not settled there, it would break `shell`/`migrate` on
the box being used to debug the finding, and it would crash `manage.py check`
itself at setup — so the tool whose whole job is printing the diagnosis could
never print it, which is a gate lying about its cause, structurally.

| Setting | Default | Semantics |
|---|---|---|
| `STAPEL_BOOT_GATES` | `"enforce"` | `enforce` refuses the worker \| `warn` logs the same causes and serves \| `off` skips the checks. An unrecognised value means `enforce` — a typo must not open a gate. |

`BOOT_GATE_TAGS` is an explicit allowlist of settings-only, DB-free tags:
`stapel_auth_backends`, `stapel_cors`, `stapel_conf`, `stapel_comm`,
`stapel_bus`, `stapel_captcha`. DB-touching and
URLconf-resolving checks stay in `stapel_preflight` — a boot gate that needs
the database up is a liveness probe wearing a config gate's clothes, and would
turn "Postgres is three seconds behind" into a fleet-wide boot failure.

Two new W-checks (tag `stapel_boot`): `stapel_core.boot.W001` whenever the gate
is not enforcing — an opt-out must stay a stated choice, not become forgotten
configuration — and `stapel_core.boot.W002` when a hand-rolled `MIDDLEWARE`
never picked up the middleware, which is the only way a non-conforming project
learns its E-gates never run under gunicorn.

**Upgrade note, read this one.** A service that today runs happily under
gunicorn *with a configuration its own E-gates reject* will **refuse to boot**
after bumping core. That is the intended meaning of an E-gate and it is not
softened. The compat story is sequencing, not dilution:

1. `manage.py stapel_preflight` — already in the deploy idiom — runs
   `run_checks()` and shows the exact findings **before** the new core is live.
2. The refusal names every finding with its own hint, so the fix is in the
   error message.
3. `STAPEL_BOOT_GATES="warn"` exists for a deployment that must boot tonight,
   as a stated, W-checked choice. It is not the default and will not become one.

**`stapel_config` is deliberately NOT on the roster**, though it was while the
roster was being drafted. Measured across twelve real deployments it is a
no-op — `discover_manifest_path()` reads `STAPEL_CONFIG_MANIFEST` or walks up
from `Path.cwd()` for a `CONFIG.MD`, and no fleet service ships one where that
walk can reach it, so `config_manifest_required_keys` came back empty
everywhere. And on the day a project does the right thing and adopts a
scaffolded `CONFIG.MD`, the check would refuse a *correct* deployment: it
resolves the manifest's key name out of `os.environ` alone, so a service that
supplies its secret as `DJANGO_SECRET_KEY` — with a perfectly valid
`settings.SECRET_KEY` — is rejected (reproduced against
`stapel-example-minimal/CONFIG.MD`). Its verdict is also cwd-dependent: same
image, same environment, same settings, different answer depending on the
directory the process started in. None of that belongs in something that can
refuse a worker. The check stays registered and is still reported by
`manage.py check` and `stapel_preflight`; it can rejoin the roster once
required keys are resolved against the settings the process actually uses and
the manifest is discovered explicitly rather than by walking the cwd.

### Fixed — a wiring check that asked the route table a NATS question

`stapel_core.cdn.E002` ("CDN fields are declared but the cdn module is not
wired up") decided wiring by calling `_route_for("cdn.media_exists")` — a
read of `STAPEL_COMM["FUNCTION_ROUTES"]`, which is **http-only** by
construction. Under the NATS transport the subject *is* the function name and
there is no route table at all, so every correctly wired NATS deployment that
declared a single `CdnImageField` was told its CDN was missing. This is the
third sighting of one defect: the same reasoning was found and fixed twice in
stapel-workspaces (E011, W001) before anyone looked back at the check they had
both been modelled on.

Survivable while `manage.py check` was the only place it fired; not survivable
next to a boot gate. It blocks `manage.py check`, `migrate` and
`stapel_preflight` on a healthy fleet today, and had `stapel_cdn` ever joined
`BOOT_GATE_TAGS` it would have refused every worker in a NATS deployment.

The fix is one shared answer rather than one patched caller:

**`stapel_core.comm.function_unreachable_reason(name) -> str | None`** — "can
`call(name)` actually reach this function here?", asked of the transport
branch for branch, returning the operator-facing reason or `None`:

- `inprocess` — `call()` reads the process-local registry, so a provider must
  be registered in *this* process;
- `http` — `call()` resolves a longest-prefix `FUNCTION_ROUTES` entry and
  never consults the registry, so only a matching route counts. Note this is
  **stricter** than what E002 did before, not weaker: an installed provider no
  longer excuses a missing route, because `call()` would not use it;
- `nats` — wired by construction; nothing at check time can or should prove the
  provider is up, which is what the runtime timeout is for;
- a dotted path — a custom transport does its own addressing;
- anything else — `call()` raises `FunctionRouteNotConfigured` on every call, so
  the seam is as unreachable as an unwired one.

Never a liveness probe: it reads settings and the registry and nothing else.
Any check in any module that asks "is module X wired" should call this instead
of reading `FUNCTION_ROUTES`; a sweep of core found E002 to be the only other
reader.

### Added — one tree-walk helper, so a gate stops accusing the wrong file

`stapel_core.testing.iter_own_sources(root, suffix=".py")` and the separately
exposed predicate `is_foreign_source(path, root)`.

Three incidents in one day, all one shape: a test that wanted "our package's
sources" implemented it as "every `*.py` under the root, minus a hand-written
list of directory names". That list is an open-world enumeration of a
closed-world question. The day someone's virtualenv is called `env312` or
`.direnv/python-3.12`, the walk reads an **installed sibling library's** file
and reports it as this repo's violation — a red on a file the repo does not
own, sending the reader to hunt a defect that is not there.

Foreignness is decided by **marker, never by name-list**:

- a virtualenv is a directory containing `pyvenv.cfg`, whatever it is called;
- a path with a `site-packages` component is installed or vendored code, with
  or without a cfg;
- `build`/`dist` are excluded **only** when they carry packaging markers
  (`build/lib` layout, `*.egg-info`, `*.dist-info`) — a source directory
  legitimately named `build` must not be silently skipped, which would be the
  same stale-list disease inverted;
- `__pycache__`, `.git`, `node_modules`, `.tox`, `.mypy_cache` are never
  sources.

Walking the package's `__path__` instead is not sufficient on its own: stapel
repos are flat (the repo root IS the package directory), so an in-repo `.venv`
and `build/lib/<pkg>/` sit *inside* the package path. The predicate is exposed
separately because in CI there is no in-repo venv — a test that only walked the
real tree would pass vacuously and the exclusion would rot exactly where it
matters, so it is asserted on synthetic paths instead.

Core hosts the helper rather than stapel-tools because every module already
depends on stapel-core and already imports `stapel_core.testing` in its
conftest: it is importable by construction in exactly the population that needs
it. Core's own `tests/test_import_lock_discipline.py` is migrated onto it and
its local skip-list deleted; the fleet sweep of the remaining offenders and the
stapel-tools lint rule ride separately.

### Changed — W001 now reports every environment variable a namespace ignores

`AppSettings.ignored_env_vars()` iterated `import_strings` alone, while
`_env_allowed()` already knew the full truth. So a variable set against a
`no_env` key — stapel-auth's registration and behaviour toggles, core's own
`STAPEL_MEDIA["BACKEND"]` — was dropped with **no warning at all**, reproducing
the very silence W001 was built to end. `no_env` was invented for the same
threat model (its own comment: generic names that could "silently change a
trust/security decision"), and a set-but-ignored variable on such a key is
precisely "the operator believes X is configured and it is not".

The walk now covers **every key where `_env_allowed()` is False** — the
implicit closure over `import_strings`/`resolvers` plus `no_env` — with names
still spelled exclusively by `env_var_names()`. The noise worry (generic names
like `BACKEND` colliding with unrelated variables) is answered by W-level
severity, the per-namespace dedup that was already there, and the fact that the
collision *is* the information: that variable is being ignored. The message
branches on which family closed the key, so a policy toggle is never described
as naming a class. Media's `STAPEL_MEDIA_BACKEND` alias stays correctly
unreported — that variable is honored, and the check must never claim a
variable was dropped when it was read.

**Upgrade note.** Expect new W001 lines at `manage.py check` on deployments
that set generically-named environment variables. Each one is a true statement
about a variable that is not being read; none of them blocks a deploy.

### Added — `resolvers=` on `AppSettings`

`AppSettings(..., resolvers={"PROVIDER": callable_or_dotted_path})`. A value
that is legally "registry short name OR dotted path" cannot go through the base
class's eager `import_string`, so packages either subclassed `__getattr__`
(stapel-notifications) or kept the key out of `import_strings` with a comment
(stapel-auth's `OAUTH_PROVIDER_CLASSES`) — and the second silently drops the
key out of W001's scope. Declaring `no_env` instead would close the door with
no way back out, since `no_env ∩ env_overridable` is a construction error by
design.

A resolver key is **policy-wise a member of the import_strings family**:
implicitly env-closed, reopened only by `env_overridable`, reported by W001
with the class wording. Only the string→object step is delegated, at the same
lazy, cached point where `import_string` runs today. A dotted-path resolver is
itself imported at first use, so a `conf.py` never drags a channel module into
every import of the package. Resolver exceptions pass through with their own
type and message, so a registry's `ImproperlyConfigured` naming the short names
it knows survives instead of degrading to a bare `ImportError`. Declaring a key
in both `import_strings` and `resolvers` raises at construction rather than
picking a winner.

A free-floating `resolve=` callable was **rejected**: divorced from the
import_strings policy family it would be a third kind of key with unspecified
environment semantics — new surface, no gate.

### Security — an unrecognised ASN is no longer asserted to be residential

`MaxMindProvider` ended its kind derivation with "the ASN database has a row
for this address → residential". The only thing standing between a VPS and
that verdict was `HOSTING_ASNS`, a hand-written frozenset of eighteen large
cloud ASNs, and datacenter space changes weekly. A hosting provider nobody had
enumerated therefore came out as the *most permissive* class in every consumer
of the seam — the captcha challenge matrix, rate limits, the login-anomaly
signal all treated it as somebody's home connection. A stale hand-list with a
permissive fallback answers "no evidence" with "safe".

`residential` is now a claim that needs evidence, and the provider has exactly
one source of it: `MAXMIND_ANONYMOUS_DB` — a maintained enumeration of
hosting/anonymiser space — consulted and not listing the address. Absent that
database the kind is `unknown`, with `confidence=None`: no claim at all. The
profile still carries `asn`, `asn_org` and `country`, so a consumer can tell
"nothing is known about this address" from "we know who routes it and not what
it is". `HOSTING_ASNS` can still promote an ASN to `datacenter`; it can no
longer demote one to `residential`.

Traffic impact under the shipped defaults: **none**. `DEFAULT_CHALLENGE_MATRIX`
maps `residential` and `unknown` to the same level (`invisible`), so no user
sees a challenge they did not see before. Deployments that configure
`MAXMIND_ANONYMOUS_DB` are byte-identical.

**Upgrade note for a host that overrides `unknown` in `CHALLENGE_MATRIX`.**
That entry used to describe a sliver of traffic (addresses missing from the ASN
database). On an ASN-only deployment it now describes the bulk of it — most
consumer ISP traffic lands in `unknown`. If you set `{"unknown":
"interactive"}` and run without `MAXMIND_ANONYMOUS_DB`, you are now asking to
challenge nearly everyone: either configure the Anonymous-IP database, or move
that strictness onto the kinds you meant.

### Added — `manage.py check` names an unconfigured IP-intelligence seam

`stapel_core.netintel.W003`. The default `PROVIDER` is `NullProvider`, so out
of the box `classify_ip` answers `unknown` for every address and anything keyed
off `IpProfile.kind` runs blind with nothing saying so.

The warning fires only where the deployment can be shown to expect
classification, because the core cannot see host code that calls `classify_ip`:
either `STAPEL_NETINTEL` configures the seam (`MAXMIND_*`, `HTTP_URL_TEMPLATE`,
`HTTP_API_KEY`, `EXTRA_DATACENTER_ASNS`, `TRUSTED_PROXY_HEADER`) while leaving
`PROVIDER` at the default, or `STAPEL_CAPTCHA` carries challenge rules keyed by
a network class other than `unknown` — rules no request can ever match while
every request is unclassified. Silent in `DEBUG`, silent for a custom
`NullProvider` subclass, and silenceable through `SILENCED_SYSTEM_CHECKS`. The
message names settings, never their values (`HTTP_API_KEY` is a credential and
check output lands in deploy logs).

## [0.24.1] — 2026-08-15

### Fixed — 0.24.0 made passkey and TOTP endpoints staff-only at runtime

`_unpoison_serve_permissions` walked `inspect.getmembers(drf_spectacular.views)`
and rebound `permission_classes` on every APIView subclass it found. That
module does `from rest_framework.views import APIView`, so the walk yielded
DRF's BASE class and the loop rewrote the default for every view in the
process that does not declare its own permissions.

Effect in any service declaring `SPECTACULAR_SETTINGS` — which is every
service using `get_spectacular_settings`: `APIView.permission_classes`
became `IsStaffUserForSwagger`, so passkey authenticate/begin and the TOTP
endpoints answered staff-only. Ordinary users could not complete those
login paths. Making the schema staff-only must cost exactly the schema.

The walk is now restricted to classes drf-spectacular actually defines.

Found by the stapel-example-monolith aggregate: 15 path objects disagreed
with stapel-auth's own contract, and the disagreement was live behaviour,
not a documentation artifact.

## [0.24.0] — 2026-08-14

### Security — an environment variable can no longer choose which class the process loads

**Upgrade note — behaviour change in every module built on `AppSettings`,
including every sibling repo, the moment it picks up this core.**

`AppSettings` resolves each key `settings.<NAMESPACE>` dict → flat Django
setting → environment variable → default, and keys listed in `import_strings`
are dotted paths it imports and instantiates. The two together meant a
same-named environment variable selected the *implementation* of a provider,
backend, policy or audit sink. In a shared pod, anything able to export a
variable — a leaked value, a sibling container's config, a stray line in an
entrypoint — picked the code that runs on the privileged path. Closing it
namespace by namespace, with a `no_env` list per module, made safety depend on
every author remembering a flag; roughly ten fleet repos (booking, calendar,
chat, listings, shop, social, tasks, vault, video and others) declared
`import_strings` with no `no_env` at all.

**A key in `import_strings` is now implicitly `no_env`.** It still resolves
from the project's `STAPEL_<MODULE>` dict, from a flat Django setting of the
same name, or from the default — the project's own settings module is trusted.
The environment is not, and is simply not consulted for such a key. No module
can reopen this by forgetting a flag.

The deliberate opt-out is the new `env_overridable=` argument, for a
deployment that genuinely selects an implementation per environment:

    AppSettings(
        "STAPEL_BILLING",
        defaults={...},
        import_strings=("PAYMENT_PROVIDER",),
        env_overridable=("PAYMENT_PROVIDER",),   # env may pick this one
    )

It is an opt-OUT of the safe default and greppable fleet-wide by that one
name. Declaring the same key in both `no_env` and `env_overridable` now raises
`ValueError` at construction instead of silently picking a winner.

*What can break, and how you are told:* a deployment that was selecting an
implementation with a bare environment variable now **falls back to the
default (or the settings value)** — different code running. That silence is
the actual hazard, so it is not left to a manifest grep: **`manage.py check`
names the variable.** The new system check `stapel_core.conf.W001` (warning,
tag `stapel_conf`, registered by `CommonDjangoConfig`) walks every live
`AppSettings` namespace in the process and reports each environment variable
that is set while the namespace refuses to read it, naming the variable, the
namespace and the key, with both remedies: move the value into the project's
`STAPEL_<MODULE>` settings dict (recommended), or add the key to
`env_overridable=` in that module's `AppSettings` declaration. A warning, not
an error — the process is running the safe implementation; what is wrong is
the operator's picture of it. A namespace is only visible once its `conf`
module has been imported, so run the check on the service, not on an empty
harness.

Inside core, exactly one key changes behaviour: `STAPEL_MEDIA["WATERMARK"]`
(`media/conf.py`) was in `import_strings` but not in `no_env`, so a bare
`WATERMARK` env var used to select the watermark callable and no longer does.
Core's other `import_strings` keys — `access` (`AUDIT_SINK`, `NOTIFY`),
`gateway` (`POLICY_ENGINE`, `RATE_LIMITER`, `AUDIT_SINK`, `NETWORK_VERIFIER`,
`TIER_RESOLVER`), `flows` (`DOC_TRANSLATOR`, `FLOW_DOC_RENDERER`) and `i18n`
(`TRANSLATOR`) — were already `no_env` by hand and are unaffected.

### Security — a ban is enforced on every cache backend, and stops failing open

**Upgrade note — behaviour change on every service that authenticates.**

`stapel_core.django.jwt.authentication.is_user_blacklisted()` decided that an
unreachable, misconfigured or simply different cache backend meant "not
banned". It asked `cache.client.get_client()` — an attribute only django_redis
has — swallowed every exception, and answered `False` when it got nothing
back. Two consequences, both silent:

- On Django's default LocMemCache (what any project that forgets `CACHES`
  gets), `blacklist_user()` logged an error and stored nothing, and
  `is_user_blacklisted()` answered `False` forever. Ban and force-logout were
  unenforceable, and nothing anywhere said so.
- With Redis down or throwing, every banned user was silently unbanned —
  precisely during the incident where a ban is the response an operator
  cannot wait on.

Both halves are closed:

- The user blacklist now falls back to the Django cache framework when the
  backend is not django_redis, so `blacklist_user()` / `unblacklist_user()` /
  `is_user_blacklisted()` work on every backend. (Raw Redis is still
  preferred, because only there can the key bypass `KEY_PREFIX` and be visible
  fleet-wide; the fallback is scoped to the cache and prefix a service
  shares.) `blacklist_user()` and `unblacklist_user()` now **return `bool`**
  instead of `None` so a caller can tell a stored ban from a dropped one.
- `is_user_blacklisted()` **fails CLOSED** on any store error, matching
  `stapel_core.core.token_blacklist.TokenBlacklist`. It honours the same
  existing escape hatch, `STAPEL_BLACKLIST_FAIL_OPEN = True`, rather than
  introducing a second knob — set it only where an unreachable cache must not
  lock users out.

*What can break:* a deployment whose cache is unhealthy will now reject
authentication (401) instead of admitting everyone, at
`django/jwt/middleware.py`, `django/jwt/authentication.py` and the Channels
WebSocket handshake. That is the intended trade; `STAPEL_BLACKLIST_FAIL_OPEN`
restores the old behaviour explicitly.

New W-level boot check `stapel_blacklist`
(`stapel_core.django.blacklist_checks`) reports when `STAPEL_BLACKLIST_FAIL_OPEN`
is on, so the hatch cannot become forgotten configuration.

### Security — the OpenAPI document is staff-only, and the setting that says so now works

**Upgrade note — `/schema/`, `/swagger/` and `/redoc/` stop answering anonymous
callers.**

`SPECTACULAR_SETTINGS["SERVE_PERMISSIONS"]` was
`['rest_framework.permissions.AllowAny']`, so anyone who could reach the
service could read the full API surface: every route, every request and
response shape, and — because `DEFAULT_SCHEMA_CLASS` is
`PermissionAwareAutoSchema` — each endpoint's permission classes, which is a
map of where to push. `JWTAuthMiddleware.SKIP_CONTAINS` skips those paths, so
nothing else was gating them either.

The default is now `stapel_core.django.openapi.swagger.IsStaffUserForSwagger`
(the class this repo already shipped for the purpose). A genuinely public API
sets `STAPEL_PUBLIC_API_SCHEMA=True`, which restores `AllowAny` and is also
exported as a plain boolean setting of the same name.

Found while pinning this: **the setting was decorative anyway.**
`drf_spectacular/settings.py` snapshots `settings.SPECTACULAR_SETTINGS` in its
module body, and its views bind `permission_classes =
spectacular_settings.SERVE_PERMISSIONS` at class-definition time. For any
project written as `from stapel_core.django.settings import *` the snapshot
happens *during* that import, before `SPECTACULAR_SETTINGS` exists — the same
import-order bug `_unpoison_spectacular_settings` already fixed for
`TITLE`/`VERSION`/`DESCRIPTION`, but with a security consequence instead of a
cosmetic one: whatever a project declared, drf-spectacular kept its own
`AllowAny`. `AppConfig.ready()` now forces `SERVE_PERMISSIONS` onto both the
singleton and every drf-spectacular view class. Projects that already set
`SERVE_PERMISSIONS` themselves get the value they asked for, possibly for the
first time.

### Security — a failed clearance check hides the nav link instead of showing it

`stapel_core.django.nav._viewer_allowed` ended its clearance branch with a bare
`except Exception: return True`, commented "mandate not engaged — degrade to
staff". That is right for a build without `stapel_core.access`; it also caught
a broken role source, a malformed clearance level and every other error raised
*inside* the mandate, and answered "allowed" — any failure in the
authorization machinery became a grant.

Only `ImportError` degrades now (the mandate is genuinely absent). A failure
while evaluating the mandate hides the link and logs a warning. An
unrecognized `requires` value no longer falls through to "any staff member"
either.

Blast radius is nav-link visibility only — the targets carry their own
perimeter — but the shape is the one being swept out of the codebase.

### Security — the privilege gateway's third authorization factor is on

**Upgrade note — scope tokens issued without a `network` binding stop working
over HTTP.**

`STAPEL_GATEWAY["REQUIRE_NETWORK_BINDING"]` defaulted to `False`, and
`gateway/network.py` reads it as `if not bound: return not
REQUIRE_NETWORK_BINDING`. So a scope token carrying no network binding was
accepted from anywhere that could reach the container-facing door
(`gateway/http.py`) — while the module's own docstring called network identity
"the third authorization factor". A factor that is off by default is not a
factor; only the token was doing any work.

The default is now `True`. Issue tokens with `issue_token(project,
network=...)` (exact IP or CIDR), which is what a container-manager already
does. `STAPEL_GATEWAY = {"REQUIRE_NETWORK_BINDING": False}` restores the old
behaviour for deployments that deliberately issue unpinned tokens.

### Security — a token no longer creates local users, or grants them staff, by default

**Upgrade note — every downstream service that relies on JIT user creation
must now declare it.**

`JWT_CREATE_USERS_FROM_TOKEN` defaulted to `True`, so a service that never
considered the question got the trusting mode: an unknown `user_id` was
materialised as a local row, and `is_staff` / `is_superuser` / `is_active`
were REPLACED from the token's claims on every request
(`django/jwt/utils.py`). One compromised signing key, or one over-broad claim
from an upstream issuing tokens for a different audience, became a local
superuser — in a service that never decided to consume an external identity
source at all.

The default is now `False`: the local database decides who exists and what
they may do, and a token naming an unknown user is treated as stale
(the existing "authoritative user store" mode, unchanged in behaviour). Both
read sites go through one helper, `_create_users_from_token()`, so the two
halves of the decision cannot drift apart.

*What can break:* a downstream microservice whose users genuinely live in the
auth service will start rejecting first-time logins. Set
`JWT_CREATE_USERS_FROM_TOKEN = True` in that service's settings — consuming an
external identity source is a design decision, and this is where a service
says it made one.

### Security — cookies are TLS-only by default, and a forwarded header is no longer believed on sight

**Upgrade note — affects every service that star-imports
`stapel_core.django.settings`.**

The shipped settings served bearer credentials over cleartext by default and
trusted a client-settable header:

- `JWT_COOKIE_SECURE` defaulted to `False` (`# True in production with HTTPS`),
  and that value propagated into every cookie write in `django/jwt/utils.py`.
- `SESSION_COOKIE_SECURE = False  # set True in prod` — a comment is not a
  mechanism.
- `CSRF_COOKIE_SECURE` was never set at all, so Django's `False` applied.
- `SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")` was set
  **unconditionally**. `X-Forwarded-Proto` is a request header: it is
  trustworthy only where a proxy strips the incoming value and writes its own.
  A process reachable directly — a debug port, a misrouted ingress, a pod
  addressable inside the cluster — let any caller declare its own connection
  secure, which makes every `is_secure()` decision the caller's to make.

Now:

| setting | was | is | opt-out |
| --- | --- | --- | --- |
| `JWT_COOKIE_SECURE` | `False` | `True` | `JWT_COOKIE_SECURE=False` |
| `SESSION_COOKIE_SECURE` | `False` | `True` | `SESSION_COOKIE_SECURE=False` |
| `CSRF_COOKIE_SECURE` | unset (`False`) | `True` | `CSRF_COOKIE_SECURE=False` |
| `SECURE_PROXY_SSL_HEADER` | always trusted | `None` | `STAPEL_TRUST_PROXY_SSL_HEADER=True` |

The library's own fallbacks in `django/jwt/utils.py` (`getattr(settings,
"JWT_COOKIE_SECURE", False)`, twice) now default to `True` as well, so a
service that configures Django by hand does not get a cleartext cookie from an
absent setting.

New `stapel_core.django.prodguard.guard_cookie_security(globals())`, in the
genre of the existing `guard_secret` / `guard_db_password`: call it from the
prod settings tier and it refuses to boot on a cleartext session/CSRF/JWT
cookie, a missing HTTPS redirect or HSTS, or a `SECURE_PROXY_SSL_HEADER` the
deployment never vouched for. It reports every problem at once. An edge that
already redirects and sends HSTS states that with
`STAPEL_TLS_TERMINATED_UPSTREAM = True`.

*What can break:* a deployment genuinely served over plain HTTP loses its
cookies until it sets the flags to `False` explicitly. (Local development is
mostly unaffected: browsers treat `http://localhost` as a trustworthy origin
and accept `Secure` cookies there.) A deployment behind a TLS-terminating
proxy will see `request.is_secure()` return `False`, and `build_absolute_uri()`
emit `http://` URLs, until it sets `STAPEL_TRUST_PROXY_SSL_HEADER=True` — one
environment variable, stating a fact only the deployment knows.

`SECURE_SSL_REDIRECT` and `SECURE_HSTS_SECONDS` are deliberately **not**
flipped in the shared settings: enabling a redirect for a service whose proxy
does not forward the protocol produces an infinite redirect loop, and HSTS is
close to irreversible for a domain. Both are required by
`guard_cookie_security()` instead, where a human is making a per-deployment
decision. `SECURE_CONTENT_TYPE_NOSNIFF` and `SECURE_REFERRER_POLICY` were
already safe by Django's own defaults (`True` / `same-origin`) and needed no
change.

### Security — captcha no longer disables itself when its secret goes missing

**Upgrade note — a deployment naming a captcha backend without a secret will
now refuse to boot.**

`build_verifier(backend, secret)` returned `NoopVerifier` — which returns
`True` for every token — whenever the secret was empty, whatever backend was
named. Every consumer (`CaptchaMixin.validate_captcha_token`,
`_require_captcha_if_configured`, `@captcha_protected`) reads
`isinstance(verifier, NoopVerifier)` as "captcha is off" and waves the request
through. So `BACKEND='turnstile'` with a rotated-away, typo'd or unmounted
`SECRET` was indistinguishable from a healthy captcha, and the brute-force
floor under OTP request, password reset and magic link was gone with nothing
to notice.

- `NoopVerifier` is now returned only when captcha is *deliberately* off: no
  `BACKEND`, or `BACKEND='noop'`. It is never a fallback for a backend that
  was asked for and could not be built.
- A named backend with an empty secret raises the new
  `stapel_core.captcha.CaptchaConfigurationError`.
- New E-level boot check `stapel_captcha`
  (`stapel_core.django.captcha_checks`): E001 for a named backend without a
  secret, E002 for a backend that cannot be built at all (bad dotted path, not
  a `CaptchaVerifier`). An operator meets the misconfiguration at
  `manage.py check`, not as a 500 on somebody's password reset.

*What can break:* a deployment that set `BACKEND` but never mounted `SECRET`
and has, unknowingly, been running with captcha off. Either mount the secret
or set `BACKEND='noop'` — the opt-out is now an explicit statement.

### Security — step-up verification stops reading its policy from the environment

`AppSettings` falls back to `os.environ[KEY]` for any key a namespace does not
list in `no_env`. Every sibling namespace declares one — `access`, `netintel`,
`gateway`, `secrets`, `security`, `media` — and `STAPEL_VERIFICATION` did not,
while owning some of the most generic key names in the fleet:

- `DEFAULT_LEVEL=opt_in` in a container's environment switched every
  `@requires_verification(level=None)` view from mandatory to off.
- `DEFAULT_FACTORS=<anything>` arrived as a `str`, so `list("otp_email")`
  became single characters, `factor_registry.available_for()` returned
  nothing, and `default_on` views passed straight through to the handler.
- `MAX_ATTEMPTS`, `DEFAULT_MAX_AGE`, `CHALLENGE_TTL`, `EXTRA_FACTORS` and
  `POLICY_CACHE_TTL` were equally settable by accident.

All of them are now `no_env`. They still resolve from the
`STAPEL_VERIFICATION` dict, a flat Django setting, or the default — an
environment variable of the same name is ignored.

*What can break:* a deployment that was deliberately configuring step-up
through bare env vars (`DEFAULT_LEVEL=…`) rather than settings. Move those
values into `STAPEL_VERIFICATION` in the settings module.

### Security — cross-service payloads are validated in production, not only in DEBUG

**Upgrade note — behaviour change for every `@function` / `@on_action` with a
registered schema.**

`STAPEL_COMM["VALIDATE_SCHEMAS"]` defaulted to `None`, which meant "follow
`settings.DEBUG`". So payload validation ran where payloads are hand-written by
a developer, and was off in production, where they arrive from another service
over HTTP (`comm/http.py` `FunctionCallView`) or NATS. Dev and prod ran
different code paths and the unchecked one was the one that mattered.

- The default is now `True`, independent of `DEBUG`. Opt out explicitly with
  `STAPEL_COMM = {"VALIDATE_SCHEMAS": False}`.
- A missing `jsonschema` no longer skips validation silently. `_validate()`
  raises the new `stapel_core.comm.exceptions.SchemaValidatorUnavailable`
  instead — the same stance the privilege gateway already takes
  (`gateway/service.py`): a validator that cannot run must not report success.
- `jsonschema>=4.18` moved from the `gateway` extra into the base
  dependencies, because a default-on control has to be installable by default.
  It remains listed under `gateway` for anyone pinning that extra.

New boot check `stapel_comm` (`stapel_core.comm.checks`): E-level when
validation is on but `jsonschema` cannot be imported (caught at
`manage.py check`, not at the first cross-service call), W-level when
validation is off, so the opt-out stays a stated choice.

*What can break:* a service whose emitted payloads have quietly drifted from
their registered schema will now raise `SchemaValidationError` in production
where it previously delivered. That drift was the thing the schema was
registered to catch. Fix the payload or the schema; `VALIDATE_SCHEMAS: False`
is the escape hatch if the fix has to wait.

### Added — the event store reads like a journal, purges like an eraser, and answers for a person

Three mechanisms, one motive: every audit journal in the fleet belongs in the
event store, and three small gaps were what kept consumers building bespoke
tables instead (stapel-workspaces 0.24 built one — see its Unreleased entry
for the deletion).

- `eventstore.query(..., reverse=True)` — newest-first cursor reads
  (`(-ts, -id)`, `after` advances into the past, same id tie-break). Journals
  are written oldest-first and read newest-first; without this every
  journal-shaped consumer had to refetch a stream from the top to show its
  last page — reason enough to keep a bespoke ORDER BY table.
- `eventstore.anchor.anchor_page(stream, *, filters, anchor, direction,
  limit)` — the fleet's `AnchorPagination` wire contract (`{items,
  next_anchor, prev_anchor, has_next, has_prev, count}`, ISO-timestamp
  anchors, `next`/`prev`/`center`) served from a stream. A journal that moves
  its storage into the store keeps its released HTTP shape byte-for-byte.
- `eventstore.purge(..., filters=...)` — subject-scoped erasure. Retention
  never needs a filter; a GDPR delete of one person's audit lines does, and
  without it every module keeps a deletable table just to be able to forget.
  This is the unblock for moving stapel-auth's `AuthAuditLog` (whose GDPR
  provider deletes per user) onto a stream.
- `manage.py audit_trail <person>` — the operator's cross-module window:
  every audit line naming a person (canonical payload keys `subject`,
  `subject_id`, `actor_id`) across every audit stream
  (`STAPEL_EVENTSTORE["AUDIT_STREAMS"]`, or discovered by the
  `audit`/`*.audit` naming convention), merged newest-first. The per-module
  HTTP endpoints each gate their own slice under their own mandate; the
  cross-module question is an operator's, so it lives on the operator
  surface, not on any product API.

### i18n — the two halves of the error contract can no longer drift apart

One contract, two generators, two scopes: `generate_error_keys` exports the
registry *instance-scoped* (every code the deployment can emit — correct, it
is the API companion of schema.json), while `translate_catalogs` writes
catalogs *ownership-scoped* (a package ships only the keys it owns — also
correct). Nothing connected them. Measured result: stapel-auth's registry
declared ten `error.*.gdpr.*` codes whose catalogs live in stapel-gdpr, which
shipped no registry of its own — so a consumer pairing registries with
catalogs rendered ten English sentences in a Russian UI, silently. Core was
the same shape at larger scale: 41 translated keys in
`django/translations/`, no `docs/errors.json`, reachable by no consumer.

Both scopes stay. The seam is now explicit and gated from both sides:

* every `errors.json` entry carries **`owner`** — the package whose
  `translations/errors.<lang>.json` must carry the key
  (`build_error_registry`). The registry is self-describing: a consumer finds
  each code's catalogs without knowing the mount graph;
* `generate_error_keys` refuses to emit a registry whose declared codes an
  owner's shipped language does not translate
  (`check_registry_catalog_pairing`, new): an ownership move that strips a
  translation goes red at the next emission of every instance that mounts the
  key. An owner that ships no catalogs at all in an otherwise translated
  instance is a printed `unshipped` counter, not a blocker — no claimed
  language, no contract to break;
* `check_translation_catalogs` gains the reverse direction: a package
  shipping catalogs for keys it owns must publish a registry export that
  declares them — `no_registry_export` / `unexported` are E-level. The
  export's canonical home is `<top-level package dir>/docs/errors.json`
  (`DOMAIN_EXPORTS`), which package-data already carries in fleet wheels;
* core now ships its own **`docs/errors.json`** (41 keys, all
  `owner: stapel_core`), drift-gated by `tests/test_error_registry_artifact.py`
  — downstream error-catalog compilers can drop their `registry: null`
  special case for core.

**Upgrade note:** the artifact shape grew a field, so every module's committed
`docs/errors.json` drifts until regenerated
(`STAPEL_REGEN_ERROR_KEYS=1 pytest tests/test_error_keys.py`, or
`make contract` in triad repos); shape tests pinning the exact key set need
`"owner"` added. That red is the migration, not collateral.

### Security — an authentication backend must check the secret it is handed

`stapel_core.django.jwt.session.EmailAuthBackend` resolved a user by email and
returned it **without comparing a password**. Its docstring said passwords were
"handled by the JWT tokens", which is true of the JWT middleware and false of
`AUTHENTICATION_BACKENDS`: any project that listed the dotted path handed the
backend every `django.contrib.auth.authenticate()` call in the process, and a
known email address plus any nonempty string became a valid login. The
2026-08-11 client audit found exactly that wiring in production code
(AUTH-01, P0) reachable through stapel-auth's legacy `/token/` endpoint.

The backend now does what its name promises and nothing more — email is the
*lookup* key, credential verification is Django's: `check_password`,
`user_can_authenticate`, an empty/absent password denies, an unknown address
still runs one hash so timing does not enumerate accounts, and an email
matching two rows denies because no single principal owns the secret.

The wider defect is the seam, not the class: the wiring and the backend live in
different repositories, so neither review sees the whole. New E-level boot gate
`stapel_auth_backends` (`stapel_core.django.auth_backend_checks`) fails startup
when an entry in `AUTHENTICATION_BACKENDS` overrides `authenticate()` without
declaring `verifies_credentials = True` — and fails harder when it declares
`False`. Third-party backends, which cannot carry the declaration, are listed
once per project in `STAPEL_SECURITY["REVIEWED_AUTH_BACKENDS"]` (new settings
namespace `stapel_core.security`).

**Upgrade note:** a project whose `AUTHENTICATION_BACKENDS` contains a custom
backend will not boot until that backend declares the attribute or is reviewed
into the allowlist. That is the point of the gate — the decision is being asked
for, once, out loud.

### Security — one SSRF-hardened fetcher for the whole fleet (`stapel_core.net`)

`stapel-cdn` had a genuinely good guarded fetcher: https-only, every resolved
address validated against private/loopback/link-local/CGNAT/metadata ranges
(including the IPv4-mapped, 6to4 and NAT64 re-encodings of them), the socket
pinned to the validated IP so DNS rebinding gains nothing, every redirect
re-validated from scratch, and a byte cap enforced mid-stream. It sat in a
module nothing else depends on, so when `stapel-agent` needed to download
audio it wrote `requests.get(url, timeout=600)` and read `.content` — no
scheme check, no address check, no cap (audit AGENT-01). That is the fleet's
recurring shape: the mechanism was built and the second consumer never picked
it up, because picking it up was not possible.

`stapel_core.net.fetch_bytes` is that fetcher, moved to where every module can
reach it, plus the two controls the audit found missing: a **total deadline**
covering the whole operation and all its redirect hops (a per-socket timeout
alone bounds nothing against a server that trickles one byte per window), and
an oversize `Content-Length` refused before a body byte is read. It also takes
an exact-match `allowed_hosts` allowlist for the common case where the remote
is a known API rather than a user-supplied address, and never sends an
`Authorization` header, so there is nothing to leak across an origin change.
`max_bytes` is mandatory and has no default: a caller that has not decided how
much of its memory a stranger may fill has not finished thinking about the
fetch.

### Security — a bearer token can no longer write account lifecycle

`get_or_create_user_from_jwt` wrote the `is_active` claim into the local user
row in **both** deployment modes, including the authoritative one where that
row *is* the account. Every token minted before an account was closed keeps
carrying `is_active=true` until it expires, so replaying one undid the closure
(audit GDPR-01, P0). Lifecycle now follows the same rule staff attributes
already followed: in authoritative mode it is never written from a claim, and
in consumer mode only when the claim is actually present — an absent claim is
silence, not `True`, and must not reactivate anybody. An absent `email` claim
likewise no longer nulls the stored address.

## [0.23.1] — 2026-08-10

### Fixed — the error reference resolves a key by its owner, not by its directory

0.22.0 gave error keys an owner and stopped demanding that every module
re-translate core's 41 cross-cutting keys. The write side was scoped; the read
side was not. `generate_error_docs --translations <dir>` loaded that one
directory and nothing else, while the reference it renders covers the **whole**
registry — so a module that deleted its duplicates lost 41 Russian rows to
`_(en)_` English fallbacks, with no gate saying so. Measured on stapel-profiles,
the one library that had already pruned: regenerating its committed
`docs/errors.ru.md` produced 41 of 53 rows in English.

That is the same duplication defect wearing a documentation costume — the
mechanism landed and one of its consumers, the doc renderer, never picked it
up — and it made the fleet-wide sweep a choice between a red gate and a
degraded reference.

`module_catalog(domain, language, dir)` (`stapel_core.i18n`) is the read seam:

- the module's own text wins — a declared override is exactly the module
  shipping its own text, and the runtime merge orders it the same way;
- a key the module does not own is read from the catalog of the package that
  does (`owner_catalog()`, over INSTALLED_APPS);
- a key the module **does** own is never back-filled from a same-named package
  installed elsewhere: an owner's own gap is the `missing` coverage error, and
  filling it would hide it;
- a key nobody owns, or whose owner ships nothing in that language, stays
  absent and the caller renders its honest `_(en)_` fallback, as before.

`build_error_docs` goes through it, so pruning is byte-neutral for
`docs/errors.<lang>.md`: the reference a module renders while it still
duplicates core's keys and the one it renders after deleting them are the same
bytes (pinned by `test_pruning_leaves_the_error_reference_byte_identical`, and
verified end-to-end in every library the sweep touched).

The `flows` domain tracks no ownership, so it resolves exactly as before.

## [0.22.0] — 2026-08-10

### Added — core ships its own error catalogs, and a module translates only what it owns

Core registers **41** cross-cutting error keys — `COMMON_ERRORS` (the
HTTP-status generics plus the eleven `error.400.field.*` DRF validation keys),
the six verification step-up keys, the three captcha/network keys — and shipped
**no** `translations/` directory at all, while `CommonDjangoConfig` sat in
every project's INSTALLED_APPS. The loader had a slot for a core catalog and
nothing to put in it.

That absence was not passive. `check_translation_catalogs` took its canon from
`source_texts("errors")` — the *whole* in-process registry — and raised
`missing` for every canonical key absent from the module's own `translations/`
directory. Going green therefore **required** each module to re-translate all
41. Measured across the five libraries that ship catalogs today: 687 entries,
of which **410 are core's keys copied verbatim** (auth 41+41 of 128/127,
workspaces 41+41 of 67/67, profiles and billing 41+41 of 53/53,
notifications 41+41 of 43/43). Divergence across all five, both languages:
**zero**. Not one library ever meant to reword anything — the gate made them
all copy. Seventeen more libraries are queued.

`django/translations/errors.{ru,es}.json` now carries those 41 keys, generated
the same way a module's are (seeded from the curated stapel-translate corpus,
two keys machine-translated) and **byte-identical to what all five libraries
already ship** — so deleting the duplicates is a no-op at runtime, verified:
`load_app_catalogs` returns the same 53 keys for stapel-profiles with its
copies removed. The catalogs live in the `stapel_core.django` app package
because that is what `CommonDjangoConfig.path` is, and they are declared in
`package-data` — verified by installing the built wheel into a clean venv and
loading them back through `load_app_catalogs`, not by assumption.

### Added — key ownership, and a gate that refuses a silent re-translation

`register_service_errors(errors, remediation=None, owner=None)` records which
package answers for a key. `owner` defaults to the caller's top-level package
and is recorded only for a key nobody owns yet — **first registrant wins** — so
re-registering somebody else's key still overrides its en text (the fork-free
override seam of i18n-shipping.md §3 is untouched, and a test pins it) without
taking over the duty of translating it. Core claims its own keys explicitly
where import order would otherwise decide. `error_owners()` / `error_owner()`
read it back; `docs/errors.json` is unchanged, so no downstream artifact moves.

**The loader does not change.** `load_app_catalogs` stays a flat later-wins
merge over INSTALLED_APPS. Pinning core-owned keys inside it would have meant
either breaking the host-app-overrides seam or teaching a file merge about a
registry. Precedence stays positional — core's catalog, then a module's
declared override, then the host app last — and the invariant "nobody shadows
core by accident" is enforced where the accident happens: at write and gate
time.

- `check_translation_catalogs` scopes coverage to the keys the gated app
  **owns** (resolved from its directory against INSTALLED_APPS), and raises
  **E `foreign`** for an entry belonging to another package *that already ships
  that language for that key*. The carve-out is deliberate: covering a key its
  owner does not translate — a host generating one language for the whole
  fleet — is gap-filling, not shadowing, and stays silent until the owner ships
  it, at which point the gate goes red and the copy is deleted or declared.
- `translate_catalogs` will not emit a key the target package does not own. The
  command that manufactured the 410 duplicates can no longer manufacture one.
- A deliberate reword declares itself: `translate_catalogs --declare-override
  KEY…` writes `override: <owner>` into the `.state.json` row — a state
  transition by command, exactly like `--approve`, never a hand-edit. The
  catalog file stays a flat `{key: text}` map, which the runtime merge,
  `gen-errors.mjs` and human readers all depend on. `StateSidecar.set` now
  round-trips fields it does not manage, so a declaration survives the next
  retranslation instead of being silently dropped. A declaration that repeats
  the owner's text verbatim is **W `vacuous_override`** — it protects nothing.
- `STAPEL_I18N["UNDECLARED_OVERRIDES"]` (`"error"` default, `"warn"`) is the
  single policy switch, an escape hatch for a host onboarding a legacy catalog
  it did not write. Fleet libraries run the default.

Ownership scoping engages only where ownership resolves; a domain with no owner
resolver (`flows`) and a directory outside any installed app behave exactly as
before.

**For the five libraries already shipping catalogs**: delete the 41 core keys
from `errors.{ru,es}.json`, prune the matching `.state.json` rows, and raise the
`stapel-core` floor to `>=0.22` — the floor bump is what makes the deletion
safe. The numeric gate for that sweep is 410 → 0. Verified against
stapel-profiles: 82 `foreign` errors before, zero errors after deletion, and
the merged runtime catalog identical either way.

## [0.21.0] — 2026-08-10

### Added — `stapel_core.templates`: a missing template variable stops being invisible

Django's default is `string_if_invalid = ''`: a template that reads a variable
nobody passed renders an empty string and carries on. Fine for a page, silent
data loss for anything generated once and sent away. The measured case is
email — a library renames the context variable behind `{{ code }}`, its own
tests stay green because they render with its own context, and the OTP mail
ships with a blank where the code was. 200 OK, no exception, no log line,
nobody can log in.

The shape is a **sentinel plus an assertion**, not a crash:
`strict_template_variables(TEMPLATES)` substitutes a recognisable marker for an
unresolved variable, and `assert_no_missing_variables(rendered)` fails a test
naming every variable that went missing. `stapel_core.templates.W001` warns
under `DEBUG` when an engine is still silent.

Making the engine *raise* was built first and rejected. Not for the reason
usually given — `{% if var %}` is safe, because `IfNode` catches
`VariableDoesNotExist` itself and never consults `string_if_invalid`, and a
test pins that. What raising actually breaks is `{{ x|default:"y" }}`: with a
non-empty `string_if_invalid` Django returns it *before* the filter chain runs,
so `default` never fires — an exception where nothing is wrong, on stock Django
templates (the admin above all), from an engine-wide setting. A string marker
leaves that call to an assertion instead.

Test settings are the home. Production is deliberately untouched: this package
must not change how a host's mail renders as a side effect of an upgrade. And
the marker is the net, not the closure — it catches the variable a test
happened to exercise. The closure is a template contract asserted in CI
(`docs/templates.json`, `stapel_tools.template_contract` 0.35.0).

## [0.20.2] — 2026-08-09

### Fixed — the error reference renders Spanish as a language, not as a tag

`generate_error_docs --lang es` produced a page titled `# Errors — es` with
English column headers: `LANGUAGE_NAMES` and the header table in
`i18n/errordocs.py` knew `en` and `ru` and nothing else, and an unknown tag
fell back to itself. The catalog machinery was already language-agnostic — the
*document* was not, so the first library to ship a third language would have
committed a reference page that reads as a machine artifact.

`es` is now a first-class entry in both tables (`Español`; `Código / Estado /
Parámetros / Acción / Texto`), which is what the five libraries shipping
`translations/errors.es.json` in this wave generate against. The fallback for
an unlisted tag is unchanged and still renders — a language simply reads
better once it is named.

## [0.20.0] — 2026-08-09

### Fixed — i18n provenance stopped laundering machine output, and `translate_catalogs` stopped writing where nothing reads

Two defects in `stapel_core.i18n`, found while preparing a Spanish wave across
the libraries. Both had the same shape: a command reporting success for work
that had not happened.

**1. `is_reviewed()` counted a curated corpus as human review.** Any origin
other than `llm` was "reviewed", so a translation routed through
`translate_catalogs --seed` — the cheap, obvious path, and the one the fleet
uses for the stapel-translate builtin fixtures — drove the gate's `unreviewed`
counter to zero for text no human had ever read. It surfaced the hard way: an
agent adding Spanish hand-populated the machinery's own `.llm-cache.json` to
keep the provenance honest, i.e. the honest path was the non-obvious one.

Provenance now records **where a value came from**, and a separate predicate
answers **whether a human signed it off**:

* `llm` — machine translation from the `TRANSLATOR` seam;
* `seed:<label>` — lifted from a curated corpus: cheap, paid for, still
  machine-made;
* `imported` — already in the catalog with no sidecar row, authorship unknown
  (this branch used to record `human`, which was the same laundering in another
  place);
* `human` — a person read it and ran `--approve`.

`is_reviewed(origin)` is true for `human` alone and is what the gate's **W**
counter reports. The other axis is `is_curated(origin)` — human, seed or
imported — which answers a different question: may this value be silently
re-derived? No. A stale seed still stays put and is still reported `stale`,
because the corpus was curated against the OLD English and re-seeding would
paper over exactly the drift the gate exists to show. `TranslateResult.unreviewed`
now counts seeded and imported values alongside translated ones, and both
commands print the count.

*Existing catalogues:* `.state.json` files are read as written — no rewrite, no
re-approval, no regeneration, and byte-identical on disk. What changes is the
interpretation. Across `stapel-auth`, `stapel-billing`, `stapel-notifications`,
`stapel-profiles` and `stapel-workspaces` (343 ru keys), the unreviewed count
goes 33 → 339: 306 `seed:stapel-builtin` keys move from "reviewed" to
"unreviewed", which is what they always were. This was chosen over bulk-blessing
them to `human` — that is the laundering being removed — and it costs nothing:
`unreviewed` is a non-blocking **W**, no library gates on warnings or runs
`--strict`, and all five suites stay green. The number is now the honest size of
the review backlog for the Spanish wave to work against.

**2. `translate_catalogs --out` defaulted to a directory the loader never
opens.** The default `translations` resolved against the working directory (a
service root), while `load_app_catalogs` walks the *package* directories of
INSTALLED_APPS. The command wrote the file, printed success, and the catalog was
invisible forever after.

The write target is now derived and checked against the read side:

* default → the app package the command runs from (or the nearest one above the
  working directory);
* `--app LABEL` → that installed app's `translations/`;
* explicit `--out` → accepted only when it is `<root>/translations` for a root
  the loader walks; otherwise `CatalogDirError`, naming the directories the
  loader does read.

Outside any app package there is no defensible default, so it refuses instead of
inventing one. `resolve_catalog_dir()` and `load_app_catalogs()` both go through
the new `catalog_search_dirs()`, so "writable" and "readable" cannot drift
apart. `check_translation_catalogs` resolves its directory the same way — gating
a directory the loader cannot read is as useless as writing into one.

New in `stapel_core.i18n`: `CatalogDirError`, `ORIGIN_IMPORTED`,
`ORIGIN_SEED_PREFIX`, `catalog_search_dirs`, `is_curated`, `is_seeded`,
`resolve_catalog_dir`, `seed_origin`.

`tests/test_i18n_provenance_and_outdir.py` (20 tests) covers both fixes in both
directions: each defect is reproduced by an assertion that fails on the old
behaviour, and each legitimate look-alike — approval clearing the counter, a
library repo regenerating its own catalog with a relative `--out`, a stale seed
staying put — is asserted to stay silent.

## [0.19.0] — 2026-08-06

### Fixed — a Function call no longer dies silently on the transport's size cap

Measured on a client stand (upload path, 2026-08-06): a ``llm.complete`` reply over a
meeting transcript exceeded NATS's 1 MiB ``max_payload``. ``msg.respond()``
raised ``MaxPayloadError`` INSIDE the subscription callback — after the
function had already run. Nothing was sent back, so the caller sat until its
timeout and reported a generic failure; the work was done, the answer thrown
away, and the only line naming the real cause lived in another process's log on
another host.

Both ends of the seam now refuse to fail quietly:

* **Server** (``serve_functions``): the reply size is checked against the
  broker's announced ``max_payload`` and, when it does not fit, a small
  structured marker goes out INSTEAD of the result. ``respond()`` is also
  wrapped — an exception there is, again, a caller that hears nothing at all.
  The size check lives in the module-level ``fit_reply()`` so it is testable.
* **Client** (``nats_function_transport``): an oversized REQUEST is refused
  before publishing (nats-py otherwise raises a bare ``MaxPayloadError`` that
  arrives as an opaque "failed over NATS"), and the server's marker is turned
  back into the same precise exception.

New ``FunctionPayloadTooLarge(FunctionCallError)`` carries the function name,
the actual size, the limit and the direction, and says what to do about it: a
Function is a request/response seam, not a file transfer — return a REFERENCE
the caller resolves. Raising the broker's ``max_payload`` buys headroom, not a
different answer. Subclassing ``FunctionCallError`` keeps existing handlers
working.

## [Unreleased]

## [0.18.0] — 2026-08-03

### Added
- `register_dependency_check(name, probe, *, critical=False)` — the outbound
  dependency lamp, next to the existing `register_metrics_exporter`. A module
  or a product registers a cheap probe for an outbound dependency; the first
  failed call shows up as `checks.<name>` on the health endpoint and
  `stapel_dependency_up{dependency="<name>"}` on the metrics endpoint.

  Motivated by a production incident (`docs/pending/env-address-class-v2.md`
  §3.6): a client's host-kick and room-PIN writes both go through twirp calls
  wrapped in best-effort `try/except`, so an unreachable LiveKit meant those
  two features silently did nothing — for a day, with nothing anywhere saying
  so. Best-effort is a legitimate pattern; best-effort *without a lamp* is how
  a broken dependency becomes invisible. The accompanying canon: a
  swallowed exception is allowed only paired with `logger.error` and a
  registered check.

- `register_dependency_check` and the pre-existing `register_metrics_exporter`,
  plus the four health/metrics views and `get_health_urls`, are now declared in
  the `surface` catalogue — so an agent asking "does the fleet already have a
  way to signal a broken outbound dependency?" gets an answer. Shipping the
  registry without cataloguing it would have repeated the exact defect it was
  built to fix.

### Changed
- `tests/test_contract.py` no longer uses `pytest.importorskip` for
  `stapel_tools`. A drift gate whose emitter is missing was reporting
  `1 skipped` and exit 0 — indistinguishable from "no drift", and invisible
  among the rest of a green run. It now fails hard and says why. Measured
  across the fleet on 2026-08-03: ten gates shared this shape, kept alive only
  by an earlier CI step incidentally installing the tool.

## [0.17.1] — 2026-08-02

### Added
- `docs/capabilities.json` — the core's first contract document: a `surface`
  section cataloguing the permission classes, factories, predicates and
  templates a product is meant to call instead of rolling its own (#183).
- `docs/llms.txt` — the fifth contract artifact, an agent-sized slice of
  `docs/capabilities.json`, wired into `make contract` / `make contract-check`
  and drift-gated in `tests/test_contract.py` (badge-canon §3).
- Badge canon in README, classifier 3.14, `migration-lint` enabled in CI.

### Fixed
- `docs/capabilities.json`, `docs/flows.json`, `docs/errors.json` and
  `CONFIG.MD` now ship in the wheel via `package-data` (#184); `docs/llms.txt`
  likewise, so `--from-installed` tooling actually sees all five contract
  artifacts.

## [0.17.0] — 2026-07-30

### Added
- **`FieldSpec` (`stapel_core.django.fieldspec`) — a copy seam must classify
  every field of its model (#133).** A seam that materializes one row from
  another (recurring series master → occurrence, template → instance, draft →
  published) always begins as a hand-written list of fields to carry over.
  That list is correct exactly once: the next field added to the model is
  silently not carried, and nothing says so. In a real product this dropped
  two of four settings fields from a meeting room, and both losses inverted
  the host's declared intent — an "open" series slammed the door on the first
  join, and a PIN-protected series materialized rooms with no PIN. Found by
  users, not by tests.
- The declaration lives on the model, next to the fields:
  `FieldSpec(copy=(...), recompute=(...), never=(...))`. `spec.values(source)`
  builds the `copy` half as a dict and validates first; `spec.validate(Model)`
  is the same check for a test. Every concrete field must land in **exactly
  one** list — `FieldSpecError` names unassigned fields, declared names that
  are not fields (a rename left behind), and names in two lists. "Forgot"
  becomes "must decide".
- Deliberately small, and honest about its limit: it enforces that a decision
  was made, **not that it was right**. A field wrongly classified `never`
  passes green. What it removes is the field nobody ever classified — the case
  that actually leaked.

## [0.16.1] — 2026-07-30

### Fixed
- **`STAPEL_VERIFICATION["EXTRA_FACTORS"]` was a documented escape hatch with
  no caller (#145).** `load_configured_factors()` is what MODULE.md names as
  the way a host substitutes or adds a verification factor — and nothing in
  stapel-core or stapel-auth ever called it. A host that followed the
  documentation to the letter got a decorative setting, silently: no factor
  registered, no check, no warning. A product hit this on a real security fix
  (a phone factor that sends nothing had to be demoted to `strength="weak"`,
  otherwise `strong_factors()` was non-empty and 2FA enrolment was waived) and
  had to call the loader from its own `AppConfig.ready()` to make the fix real.
  `CommonDjangoConfig.ready()` now calls it, so the declaration is the whole
  wiring — the documentation became true instead of being corrected downwards.
- **The override is now order-independent.** `EXTRA_FACTORS` entries are
  registered *pinned*: the registry keeps the host's factor for that id and
  ignores a later library registration of the same id. Before, "last
  registration wins" meant the overriding app had to be listed **below**
  `stapel_auth` in `INSTALLED_APPS`, and moving it up made the override
  decorative again with no signal. An app that already calls the loader itself
  (the pre-0.16.1 workaround) keeps working and simply re-pins the same class.
- An `EXTRA_FACTORS` dotted path that cannot be imported, or does not yield a
  valid factor, now raises `ImproperlyConfigured` at boot instead of being
  skipped — a broken escape hatch is louder than a silent one.
- `FactorRegistry.register(factor, *, pin=False)` and
  `register_factor(factor, *, pin=False)` gained the keyword; `pinned_names()`
  exposes the host-claimed ids for introspection. Existing call sites are
  unaffected.

### Notes
- Audit of the same defect class across all 28 stapel repos (public,
  documented host-substitution setting whose applying loader is never called
  inside its own shipping unit): this was the **only** truly dead one. The one
  neighbour worth naming is `GDPR_PROVIDERS` — the registry lives in
  stapel-core but the only code that applies the setting is
  `stapel_gdpr/apps.py`, so declaring it without `stapel_gdpr` in
  `INSTALLED_APPS` is inert in the same shape, one repo removed (and it is a
  flat setting outside any `AppSettings` namespace, hence invisible to the
  CONFIG.MD tooling). Not fixed here.

## [0.16.0] — 2026-07-30

### Added
- **Adoption checks — a third genre of system check (tag `stapel_adoption`,
  `stapel_core.django.adoption_checks`).** Config checks (`stapel_nav`) ask
  whether a setting is well-formed; topology checks (`stapel_mounts` E004) ask
  whether a mount is where it belongs. An *adoption* check asks the question
  `stapel-tools`' `adoption_lint` (ADO001) asks from outside the process, from
  inside it: **the project switched an axis on — did the code the axis affects
  actually take a position on it?** Its idiom is three parts, and the third is
  the one that keeps such a check alive: derivable premise → derivable
  obligation → **an explicit waiver instead of silence**.
- The first one is the anonymous axis. Premise: `stapel-auth`'s
  `AUTH_ANONYMOUS` is on, so guest sessions exist and a guest *is*
  `request.user.is_authenticated`. Obligation: a view whose entire gate is a
  bare `IsAuthenticated` therefore admits guests, and its source says nothing
  about whether that was meant. `stapel_core.adoption.E001` reports that
  silence — never the choice. Three ways to be green, all explicit:
  `IsNotAnonymousUser` in `permission_classes`; any other/stronger permission
  class (capability, object, role); or
  `stapel_anonymous_access = ANONYMOUS_ALLOWED` / `ANONYMOUS_DENIED` on the
  view (new constants in `stapel_core.django.api.permissions`).
- The formulation is the substance. A check that demanded `IsNotAnonymousUser`
  everywhere would be wrong on its first real consumer — in a meeting app an
  anonymous guest joining a call is the product, and several views must stay
  open to one — and would be added to `SILENCED_SYSTEM_CHECKS` whole on day
  one. Turning an unwritten assumption into a declared one is also worth as
  much as the protection: "guests may join this call" stops being an unwritten
  property of a permission class that is not there.
- `stapel_anonymous_access` is deliberately hard to set by accident: a
  `stapel_`-prefixed attribute nothing in Django or DRF carries, with a closed
  two-value vocabulary — a misspelled value is reported
  (`stapel_core.adoption.E002`), never read as a declaration.
- Two asymmetries, both about keeping the check un-mutable.
  `stapel_core.adoption.W001` reports a bare-`IsAuthenticated`
  `DEFAULT_PERMISSION_CLASSES` **once, at the setting**, instead of charging
  every view that never wrote a `permission_classes` line for a decision made
  in `settings.py`. `stapel_core.adoption.W002` carries the same finding at
  W-level when the view arrived in an installed `stapel_*` wheel: E-level
  findings become deploy blockers through `stapel_preflight`, and blocking a
  deploy on a file the reader cannot edit is exactly how a whole tag gets
  silenced. Level follows who can act.
- **`stapel_core.django.urlsurvey`** — the one URLconf walk every
  surface-reasoning check shares (`iter_surface()`, `iter_url_patterns`,
  `path_segments`, `callback_owner_app_label`, `view_of`). These lived as
  private helpers inside `django/mounts.py` and served exactly one check; a
  second check needing the same walk is what makes them a mechanism rather
  than a helper. `mounts._iter_url_patterns` / `_path_segments` /
  `_callback_owner_app_label` re-export from there unchanged.

### Notes
- Minor, not patch: a new Error-level check can turn a currently green
  consumer red at `manage.py check` / `stapel_preflight` time. Nothing is
  removed or renamed, so it is not a major. First live run (a client fleet,
  63 findings): 25 E001 in the project's own `rooms`/`recordings`/`accounts`/
  `calendar_app` views, 37 W002 across five installed modules, 1 W001.

## [0.15.12] — 2026-07-29

### Fixed
- The `to_strict_subset` tests no longer import pydantic. Core does not depend
  on it and must not: dataclasses inside, DRF at the HTTP edge, pydantic only
  where untrusted structured text arrives. The test passed locally because the
  shared dev venv had pydantic from a sibling library, and failed in CI where
  the dependency list is the truth — 0.15.11 never reached PyPI as a result.
  The schema shapes are now literals, which is also more honest: a test in core
  should not need pydantic to describe pydantic's behaviour. The companion test
  pinning that premise stays in `stapel-agent`, which has pydantic legitimately.

## [0.15.11] — 2026-07-29

### Added
- **`stapel_core.schema_strict.to_strict_subset()`** — moved here from
  `stapel-agent` 0.6.6 (one day old; `stapel_agent.schema_strict` still
  re-exports it, so nothing breaks). It is a pure JSON Schema transform with no
  provider knowledge in it, and two different sides need it: the transport that
  sends the schema, and any caller that wants to inspect what will actually go
  out *before* paying for the call. With it living inside the transport, the
  second was impossible without importing the LLM library into a service that
  has no business making LLM calls in-process.

## [0.15.10] — 2026-07-29

### Added
- **`stapel_core.hashing`** — `canonical_hash()` / `canonical_json()`: a stable
  version key for a JSON-able artifact. Derived work (a summary, an LLM
  extraction, a user's edit log) has to say which version of its source it was
  built from; a timestamp cannot answer that, because it moves when nothing
  meaningful changed, and a revision counter cannot either, because two writers
  hand the same number to different content.
- The canonicalization is the substance, not the sha256 around it. `json.dumps`
  leaves key order, whitespace and non-ASCII escaping free, and each of those
  changes the bytes without changing the meaning — so two processes that
  disagree on any of them mint different keys for identical content, which
  every reader downstream interprets as "the source changed". All three are
  pinned, and pinned as a compatibility contract: this recipe reproduces a
  digest recorded by an independent implementation over a 107-segment
  transcript (`sha256:798782c1…`, checked 2026-07-29), so relaxing any of them
  invalidates every key already stored.
- Digests carry their algorithm (`sha256:<hex>`). A bare hex string is
  un-migratable — the day another algorithm is needed, nothing distinguishes an
  old value from a new one and every stored key has to be discarded.
- Non-JSON input (UUID, datetime) raises `TypeError` rather than falling back
  to `default=str`. That fallback would hash `repr` output, so a value whose
  representation changed but whose meaning did not would read as changed
  content — a false staleness signal, the failure mode that is hardest to
  notice because nothing errors.

## [0.15.9] — 2026-07-29

### Added
- **`default_language()`** — the fallback language is the project's, not the
  framework's. A framework that hardcodes `"en"` as the final answer imposes a
  product assumption: a service built for a Russian-speaking market wants `ru`
  there, and every English string it falls back to is a defect. Resolution:
  `STAPEL_LANGUAGE["DEFAULT"]` → `settings.LANGUAGE_CODE` → `"en"` only when
  there is no project at all. Preferring Django's own setting means a host that
  already configured its language gets the right fallback without learning a
  second knob — the same reasoning as taking `LANGUAGE_COOKIE_NAME` for the
  cookie name.
- `resolve_language_from_request()` now defaults to it. The pure
  `resolve_language()` keeps its Django-free `DEFAULT_LANGUAGE` so the async
  consumer path can still import it with no settings configured.


## [0.15.8] — 2026-07-29

### Added
- **`stapel_core.language`** — one place every service can ask "what language
  is this for?". Resolution is not a single lookup but a small state machine
  over four independent inputs: the user's explicit choice, whether the device
  may override it, what the device asked for this request, and the last
  language we saw for this user. `app_language` and `use_device_language` stay
  separate on purpose — someone who picked Russian may still want the device to
  win while travelling.

  `supported_languages` has two modes and the difference is real: a set means
  static UI strings exist only in those languages and anything else falls back;
  `None` means accept whatever was asked for, which is what LLM translation
  needs and what no fixed catalogue can express.

  `resolve_language()` takes plain values rather than a request, because the
  caller that needs it most — a notification consumer rendering an email in a
  different process hours later — has no request to read.
  `resolve_language_from_request()` is the thin Django wrapper.

  Restored from the marketplace codebase, where it ran for years and then
  failed to make the trip into the framework. Two things were fixed rather than
  carried over: Accept-Language is now quality-weighted (the original read the
  first entry and ignored `q=`, so `"de;q=0.2,en;q=0.9"` resolved to German —
  the opposite of what the header says), and the region subtag survives when
  the supported set distinguishes it, so `pt-BR` and `pt-PT` stop collapsing.

  Transports, in order of authority: stored preferences → `X-App-Language`
  header (a mobile client or a service-to-service hop has no cookie jar) →
  cookie. The cookie name defaults to Django's own `LANGUAGE_COOKIE_NAME`
  rather than an invented one, so the stock `set_language` view interoperates
  for free; header and cookie names are overridable via `STAPEL_LANGUAGE`.


## [0.15.7] — 2026-07-26

### Fixed
- **`preflight.W002` no longer warns about a peer a monolith never calls.**
  `check_peer_internal_routes()` probed `WORKSPACES_SERVICE_URL` unconditionally,
  but a monolith with `stapel_workspaces` installed answers membership
  in-process — hosts import `stapel_workspaces.permissions.require_role`
  directly and this HTTP client is never reached. The peer URL defaults to a
  service hostname that only exists in a microservice compose, so every
  monolith got a warning about a broken peer that nothing talks to (found on
  a client stand, 2026-07-26), plus a 3s timeout on each preflight run. The check
  now skips when the app is installed locally. A check that warns about a
  topology it never established is the same defect this one exists to catch.

## [0.15.6] — 2026-07-26

### Fixed
- **`stapel_core.mounts.E004` no longer flags a canonical mount as a
  violation.** `_path_segments` stripped regex anchors once across the whole
  path instead of per segment, so a module that registers a `re_path` router
  (stapel-currencies uses `r"api/v1"`) and is then mounted under a host
  prefix produced `currencies/^api/v1/...` — the `^` landed mid-path, the
  segment read `"^api"`, and the §37 containment check reported an error
  against a perfectly correct mount. Every generated project that included
  `currencies` failed its own `manage.py check`. Surfaced by the scaffold's
  own gate, once an unrelated E003 stopped masking it.

## [0.15.5] — 2026-07-26

### Added
- **`stapel_core.django.peers`** — the rule that 0.15.3 and 0.15.4 each
  re-derived locally, extracted so every cross-service client shares one
  copy: `service_answered()` (a view's 404 renders JSON, the URL resolver's
  renders HTML), `get_with_path_discovery()` (candidate mount points
  newest-first, remembering the one that answered) and
  `PeerRouteUnavailable` ("this service and its peer disagree about the
  path" — an explicit failure, never a silent empty result). The fleet sweep
  that followed the 2026-07-26 incident found seven callers of that shape,
  which is three too many for a rule kept in one module's private function.
  `stapel_core.django.workspaces._service_answered` is now an alias.
- Python **3.14** in the CI matrix. The stand runs 3.14; CI tested
  3.11–3.13, so an import-lock inversion that deadlocks only on 3.14 shipped
  and was found by a service answering 502 after every deploy.

### Added — `stapel_core.django.peers`: cross-service calls that cannot mistake a routing 404 for an answer

The rule 0.15.4 introduced inside `django/workspaces.py` (a 404 rendered as
HTML came from Django's URL resolver, a 404 rendered as JSON came from the
view) turned out to be needed by every cross-service client: stapel-translate's
key collectors had the identical pair of bugs — a hardcoded peer path plus a
404 read as "no keys" — and had silently collected nothing since the §60
v1-canon sweep.

- `service_answered(resp)` — the Content-Type discriminator, extracted;
  `workspaces._service_answered` is now an alias of it (no behaviour change).
- `get_with_path_discovery(base_url, candidates, ...)` — GETs the first
  candidate mount point that reaches a *view*, returns `(response, url)`, and
  raises `PeerRouteUnavailable` naming every path it tried when none does.
  Transport errors propagate unchanged (another path cannot help a refused
  connection); a view's own 404 stops discovery, because it is an answer.
- `PathResolver` — remembers the mount point that answered, so the probe
  costs one extra request per process rather than per call.

## [0.15.4] — 2026-07-26

Two more callers of the same shape 0.15.3 fixed, found by sweeping every
cross-service call in the fleet after that incident.

### Fixed
- **`check_cdn_media_exists` was calling a path stapel-cdn stopped serving.**
  The §60 v1-canon sweep moved the CDN API under `v1/` and this caller was
  not swept with it, so every existence check had been hitting Django's URL
  resolver instead of the view. Same treatment as the workspaces client: the
  mount point is discovered rather than assumed (the prefix depends on what
  the HOST chose, so no literal here can be right for every deployment), and
  a 404 that came from the resolver rather than the view is an outage, not
  "the file does not exist".
- **A routing 404 no longer degrades authorization.** The HTTP function
  transport mapped every 404 to `FunctionNotRegistered` — which is a
  *degrade* signal: `require_capability` answers it by falling back to the
  builtin role→capability table, where every client-defined custom role
  denies. So a mis-set `FUNCTION_ROUTES`, or a service that never mounted
  `get_function_urls()`, would silently downgrade authorization instead of
  failing loudly. The function view renders its 404 as JSON; the resolver
  renders HTML — only the former is now read as "no such function".

## [0.15.3] — 2026-07-26

### Fixed
- **A routing 404 from a peer service is no longer read as a verdict.**
  Owner-reported live incident: opening "My meetings" on a client stand
  showed `Forbidden: not a member of this workspace` — to the account that
  OWNS the workspace, with the membership row (`role=owner`, accepted, not
  suspended) sitting right there in the workspaces database.

  stapel-workspaces 0.4.2 moved its whole API under `v1/` (the §60 v1-canon
  sweep). This library's membership client kept requesting the pre-v1 path,
  Django's URL resolver answered 404, and `get_membership` read that as "no
  such membership" — then cached the non-answer for 30 seconds, so every
  caller that renders `None` as HTTP 403 confidently denied the user. Nothing
  logged a cause: the 404 branch was the "normal" path. The same bug silently
  broke `get_or_create_personal_workspace`, so registration produced accounts
  with no personal workspace.

  Three guards, because each one alone would have let this through:
  - The internal API's mount point is **discovered**, newest-first, and
    remembered per process — a mixed-version fleet keeps working in either
    direction instead of reading routing 404s as answers.
  - A 404 is only a verdict when the **view** rendered it. DRF answers
    `application/json`; Django's resolver and proxies answer HTML. A
    non-answer is never cached and never equated with "not a member".
  - `get_membership(..., strict=True)` / `require_role(..., strict=True)`
    raise `WorkspaceLookupUnavailable` instead of returning `None`, so a
    caller that turns `None` into 403 can turn an outage into 503. The
    default stays `None`, so existing callers are unaffected.

### Added
- **`preflight.E004`** — `stapel_preflight` now asks the workspaces service
  whether it actually serves the path this build calls, before a deploy.
  Every system check in this codebase validates a service's OWN urlconf;
  nothing had ever looked outward at a peer, which is precisely where this
  contract broke. Read-only (it asks about a nil UUID, so any answer proves
  the route exists). An unreachable peer is `W002`, a warning — only a
  service that answers on NO known path blocks the deploy.

## [0.15.2] — 2026-07-26

### Fixed
- **A Kafka consumer now provisions the topics it subscribes to.** It
  already declares them — it passes them to `subscribe()` on the next line.
  Requiring somebody to *also* list them by hand somewhere else (a deploy
  script, a runbook, an infra repo) is a second source of truth, and it
  drifted: a client stand ran for weeks with six recordings topics
  missing from its deploy script's list, delivering nothing, on containers
  that reported healthy. The NATS backend never had this failure mode — its
  stream captures `<prefix>.>`, so a new topic needs no broker-side change
  at all; Kafka now matches. Each topic's `.dlq` is created alongside it (a
  poison message with no DLQ to park in is a dropped message).

  Best-effort by construction: an existing topic is the normal case, and a
  broker that refuses creation never blocks a consumer that may already
  have its topics. Deployments where topics are infra-owned and applications
  hold no create ACL set `KAFKA_PROVISION_TOPICS=false`;
  `KAFKA_TOPIC_PARTITIONS` / `KAFKA_TOPIC_REPLICATION_FACTOR` (both `1`)
  size what is created.
- `UNKNOWN_TOPIC_OR_PART` is logged as a single WARNING per topic instead
  of an ERROR on every poll. librdkafka re-reports it on each metadata
  refresh — several lines per second, per topic — which at ERROR buried
  every real failure in the same log.

## [0.15.1] — 2026-07-26

### Fixed
- 0.15.0's own test suite: the "healthy deployment" case asserted that
  `stapel_preflight` finds no errors while running inside a suite that
  deliberately registers check-tripping models — green alone, red in the
  full run, and the tag went out on it. The case now pins the report shape
  and the `ok` flag directly, and a separate test asserts that Django check
  ERRORS are surfaced (using that same pollution as the fixture it is).

## [0.15.0] — 2026-07-26

Minor: the first half of the upgrade-contract work — a deployment can now
be *asked* whether it can take the code, instead of finding out by
crashing.

### Added
- **`manage.py stapel_preflight`** (`--json` for a release harness): a
  read-only pre-deploy check that runs against the real settings, database
  and installed packages. Every check is a failure that took a client
  stand down on 2026-07-25/26, each one predictable from information that
  was already there:
  - `preflight.E001` — an unapplied INITIAL migration whose table already
    exists (the app-rename/extraction hazard that killed `migrate` fleet-wide);
  - `preflight.E002` — `ACTION_TRANSPORT="bus"` on an in-process bus
    backend (consumer processes that no-op and restart forever);
  - `preflight.E003` — a configured transport whose client library is not
    installed (`nats`/`confluent_kafka`);
  - `check.*` — Django's own system-check ERRORS, surfaced BEFORE the
    deploy rather than inside the container's `migrate`;
  - `preflight.I001` — the migrations that would be applied;
  - `preflight.I002` — the OAuth `redirect_uri` this deployment will send,
    since that is a third-party registration no code change can update.
  Findings are structured (level/code/message/fix/context) so a release
  UI can show decisions instead of a traceback; a broken check degrades to
  a warning instead of masking the rest. Exit code 1 = do not deploy.

## [0.14.2] — 2026-07-26

### Fixed
- **A standalone bus consumer refuses to run on an in-process bus** instead
  of exiting silently. `MemoryBus.consume()` drains a queue that lives in
  the PUBLISHER's memory, so a consumer process gets nothing, returns, exits
  0 — and a container restart policy turns that into an infinite quiet
  loop with zero events delivered. 0.11.0 flipped the default backend from
  Kafka to MemoryBus, so every deployment that did not then set
  `STAPEL_BUS_BACKEND` landed there and could not tell (a client stand: all
  actions/consumer workers restart-looping for weeks, cross-service events
  dead). `BaseBusConsumerCommand` now raises `CommandError` naming the
  setting and a broker backend; `--allow-in-process` keeps the
  single-process test path. `BusBackend.in_process` marks such backends.

## [0.14.1] — 2026-07-25

### Fixed
- **The taskstore's initial migration now ADOPTS a pre-rename table**
  (`django/taskstore/migrations/0001_initial.py`). 0.8.0 renamed this
  app's label `stapel_tasks` → `stapel_taskstore` and pinned `db_table`
  to the historical name, so the table never moved — but the migration
  STATE stayed under the old label, so on every database that migrated
  before 0.8.0 the app arrived looking unapplied and its `CreateModel`
  hit `relation "stapel_tasks_taskrecord" already exists`. Result:
  `manage.py migrate` died at container boot for the whole fleet, while
  fresh installs were fine — which is why it stayed invisible until a
  real upgrade (a client stand, three weeks behind). The table and its
  index are now created only when genuinely absent
  (`CreateModelIfAbsent` / `AddIndexIfAbsent`, both driven by the
  HISTORICAL `to_state` model so a fresh database still gets the
  0001-era shape). `replaces=` was not an option: the old label now
  belongs to the real `stapel-tasks` module and claiming its migrations
  would swallow that module's history.

## [0.14.0] - 2026-07-24

### Added — Workspaces Org Program Wave 0 (all additive; unblocks W1-W5)

- **`verification.factors`: factor strength** — `VerificationFactor.strength:
  "strong" | "weak"`, default `"weak"`. Canon: an email code alone is NOT 2FA,
  so a factor is weak unless its registrar explicitly marks it strong
  (stapel-auth will mark `totp`/`passkey`/`otp_phone`). New surfaces:
  `factor_registry.describe()` (`[{"id", "strength"}]`),
  `factor_registry.strong_names()`, and `strong_factors(user)` — the strict
  "does this user have real 2FA" predicate (strong AND available). `register()`
  validates strength against `FACTOR_STRENGTHS`. All exported from
  `stapel_core.verification`.
- **`django.users`: org-provisioned user primitives** on `AbstractStapelUser`:
  - `password_change_required` / `mfa_enrollment_required` booleans (default
    False) — first-login policy flags set by auth's provision flow.
  - `auth_type` choice `"login"` — org-provisioned login/password identity.
  - `username_validator = StapelUsernameValidator()` (new
    `django/users/validators.py`), with the `username` field re-declared to
    carry it: the stock alphabet plus AT MOST ONE `/` as the org-namespace
    separator (`org_slug/local`). Bare usernames validate exactly as before;
    leading/trailing/double slashes and invalid chars on either side reject.
  - **Migration truth**: `AbstractStapelUser` is abstract — the model changes
    materialize per concrete user model. Core's own `users.User` ships
    migration `users.0009_org_program_wave0` (2 AddField with defaults +
    choices/validator AlterFields — expand-only, no data change, no DB
    constraint change). Hosts pointing `AUTH_USER_MODEL` at their own subclass
    must run `makemigrations` in their user app after upgrading and will get
    the same expand-only operations.
- **`django.workspaces`: `require_capability(workspace_id, user_id,
  capability)`** consumer helper — asks the `workspaces.check_capability` comm
  Function (workspaces 0.6+) with the same 30 s cache pattern as
  `get_membership` (verdict cached per ws/user/capability; remote failure is
  fail-closed and uncached). Against an old workspaces without the Function
  (`FunctionNotRegistered`/`FunctionRouteNotConfigured`) it degrades to
  `get_membership` + the builtin role→capability fallback table
  (`BUILTIN_ROLES`, spec §A1 mirror — stapel-workspaces owns the authoritative
  registry; unknown custom roles deny). Wildcards `"*"` and `"prefix.*"`
  supported by the matcher.

## [0.13.0] - 2026-07-22

### Added — source-agnostic image descriptor (`stapel_core.media`)

- `StapelImage` (+ `StapelImageArray`, `ImageSource`): the single contract a
  renderer (`@stapel/image` `<Image>`) consumes for ANY image — a superset of
  `RenderMetadata` with a `source` tag (`cdn`/`file`/`link`) and an
  always-present top-level `url`, so a client renders whether or not a CDN is
  wired. `variants` is the ladder or `[]` (renderer degrades to the url).
- `media.image(source, value)` builder — routes BY the per-value `source` to
  the right provider (`cdn`→CDN comm, `file`→PIL), NOT the deployment's global
  `STAPEL_MEDIA_BACKEND`. Fixes the empty-ladder gap where a pil-default
  deployment described cdn-uploaded avatars with the wrong provider (different
  variant naming → zero variants found).
- `media.drf` — `StapelImageSerializer` / `StapelImageArraySerializer` /
  `RenderMetadataSerializer` + `media.dto` dataclass mirrors, so any
  ref-carrying serializer denormalizes an image next to the ref and
  drf-spectacular emits a stable component.

### Fixed

- `StapelDataclassSerializer`: a `str` field defaulting to `""` now allows the
  blank value (was `required=False` but `allow_blank=False`, rejecting the very
  value it defaulted to). Desynced from `blank=True, default=""` models and
  made "clear field" indistinguishable from "leave unchanged" on PATCH.
  `allow_blank` also joins the `field(metadata=…)` override keys.

## [0.12.5] - 2026-07-20

### Added — `"sso"` identity anchor on `AbstractStapelUser.AUTH_TYPE_CHOICES`

`django/users/models.py`'s `AUTH_TYPE_CHOICES` gains `("sso", "SSO")`,
alongside `email`/`phone`/`oauth`/`anonymous`. Consumers (stapel-auth 0.8.0)
promoting an anonymous guest session via SSO JIT provisioning need an
accurate `auth_type` to record — reusing `"oauth"` or `"email"` for an SSO
anchor would misreport how the account was actually established. Migration
`0008_alter_user_auth_type` — choices-only, no data change.

## [0.12.4] - 2026-07-17

### Changed — CDN fields unfrozen: `image_type` is an open string (cdn-modularity.md §2.1)

`django/cdn/fields.py` `CdnImageField`/`CdnImageListField` no longer raise
`ValueError` at class-definition time against a hardcoded 6-value enum
(`CDN_ASSET_TYPES`/`CDN_IMAGE_TYPES`/`CDN_ALL_TYPES` — a verbatim copy of
the legacy marketplace `ImageType`/`AssetType` TextChoices). That froze
the client half of the stack to a fixed marketplace-specific list while
the server (`stapel-cdn` 0.7.0+) already accepted any configured type —
"half the stack is modular, half isn't, and nothing catches the mismatch"
(cdn-modularity.md §0.1).

- **`image_type`** is now any lowercase slug (`^[a-z0-9_-]+$`) — checked
  eagerly (cheap, config-independent shape check), but no longer checked
  against a frozen enum at import time. Whether a type is actually
  *configured* for this deployment is a lazy, boot-smoke concern (see
  system checks below), never a model-import-time one.
- **New `ref_kind` kwarg** (`"hash"` default | `"slug"`) replaces the old
  implicit `image_type in CDN_ASSET_TYPES` membership test that decided
  whether a ref's `<id>` half must be a 64-hex hash or a free-form name.
  `CdnImageField(image_type="catalog", ref_kind="slug")` replaces what
  used to be inferred from `"catalog"` being a hardcoded "asset" type.
- **New `django/cdn/conf.py`** — `STAPEL_CDN["ASSET_TYPES"]` (default
  `("avatar",)`, the zero-infrastructure default: the one CDN type every
  project plausibly has, nothing marketplace-specific baked in). Single
  source of truth shared with `stapel-cdn`'s own config for the same
  namespace.
- **New `django/cdn/checks.py`** (tag `stapel_cdn`) —
  `stapel_core.cdn.E001`: a declared field's `image_type` isn't in
  `STAPEL_CDN["ASSET_TYPES"]` (would fail `validate()`/`full_clean()` on
  every save attempt). `stapel_core.cdn.E002`: any CDN field is declared
  but no `cdn.*` comm route is configured at all — the class of "design
  shouldn't allow this" bug from a client incident (a `CdnImageField`
  frozen to CDN format with no CDN service behind it, caught only when a
  user clicks "Change avatar" in production).
- Removed `CDN_ASSET_TYPES`/`CDN_IMAGE_TYPES`/`CDN_ALL_TYPES` module
  constants (nothing else in the repo referenced them outside this
  module's own tests).
- Fleet note: this is a behavior change for any code that caught the old
  `ValueError` on unconfigured types (unlikely, unverified across the
  fleet) — run the full suite after bumping.

## [0.12.3] - 2026-07-17

### Fixed — drf-spectacular import-order bug: blank schema title/version

Root cause: `stapel_core/django/__init__.py` eagerly imports
`.openapi.mcp` -> `.openapi.schemas`, and the latter does a *non-lazy*
`from drf_spectacular.openapi import AutoSchema` (needed as
`PermissionAwareAutoSchema`'s base class). Any project whose settings
module opens with `from stapel_core.django.settings import *` (the
documented pattern) triggers that whole import chain *before* the settings
module reaches its own `SPECTACULAR_SETTINGS = get_spectacular_settings(...)`
assignment further down — because importing `stapel_core.django.settings`
requires first fully executing the parent package's `__init__.py`.
`drf-spectacular`'s module-level `spectacular_settings` singleton
snapshots `django.conf.settings.SPECTACULAR_SETTINGS` at that exact
(too-early) instant and never re-reads it, so it stays permanently pinned
to the empty defaults (`TITLE=''`, `VERSION='0.0.0'`) — every schema the
process emits (`/schema/`, Swagger UI, the offline `spectacular` mgmt
command) reports a blank title and `0.0.0` version regardless of what the
project configured, for the rest of that process's lifetime.

- **`stapel_core.django.apps._unpoison_spectacular_settings()`**: called
  from `CommonDjangoConfig.ready()` (which Django only runs after settings
  are fully resolved). Diffs the already-built `spectacular_settings`
  singleton against the project's real `SPECTACULAR_SETTINGS` and, if they
  disagree, corrects it in place via drf-spectacular's own
  `apply_patches` seam — the same in-place object every module that did
  `from drf_spectacular.settings import spectacular_settings` already
  holds a reference to. Idempotent and zero-effect when the import order
  was already correct (or `SPECTACULAR_SETTINGS` isn't set, or
  drf-spectacular isn't installed).
- Regression test (`tests/test_spectacular_import_order.py`) reproduces the
  broken order by force-reimporting `drf_spectacular.settings` while
  `SPECTACULAR_SETTINGS` is absent, then asserts the patch corrects it;
  revert-checked (temporarily neutering the patch reproduces 2 red tests).
- Projects that locally worked around this in their own `AppConfig.ready()`
  (e.g. stapel-example-monolith's `_unpoison_spectacular_settings_cache`)
  can drop the local patch now that the framework fixes it at the source.

## [0.12.2] - 2026-07-17

### Added — §37 surface topology: reserved_paths() + mount-containment check

The live incident: nginx reserved the bare ``/calendar`` prefix for the
backend (because *something* Django-side lives under it) and silently
killed the frontend's SPA page at that same path. Canon (BACKLOG §37) was
already clear — a backend module owns only ``/<mod>/api/`` (versioned
inside), ``/<mod>/swagger/``, ``/<mod>/schema.json``, ``/<mod>/admin/``; a
bare module root or any other suffix is frontend territory — but nothing
machine-checked it, and nothing published it for generators/KB to read.

- **`stapel_core.django.mounts.reserved_paths()`**: for every Stapel module
  actually installed in this process (the same `INSTALLED_APPS`
  introspection `nav.discover_modules()` uses), the fixed set of §37
  sub-surfaces (`MODULE_RESERVED_SUFFIXES` — `api/`, `swagger/`,
  `schema.json`, `admin/`) the backend claims under that module's own mount
  root. Exported on `GET /nav` as the new `reserved_paths` field (keyed by
  module, alongside `modules`/`services`/`sections`) so a frontend router, a
  deploy-config generator (nginx/traefik location blocks — reserve only
  these, never the bare module prefix) and the KB read the one list instead
  of re-deriving the canon by hand.
- **`stapel_core.django.nav.is_stapel_app()`**: public wrapper of the
  existing `_is_stapel_app` marker/pip-package test, for consumers outside
  `nav` that need the same "is this app_config a Stapel module?" answer.
- **System check E004** (`stapel_core.mounts.E004`, tag `stapel_mounts`):
  walks the root resolver depth-first; for every URL pattern owned by an
  installed Stapel module (same ownership test as module discovery, applied
  to the view's `__module__`), flags an Error when no `api`/`swagger`/
  `admin`/`schema(.json)` segment appears anywhere in its full mounted path.
  Host (non-Stapel) URLs are never matched — a project stays free in its
  own paths; this is only about the modules it installed. Skips entirely
  when `ROOT_URLCONF` is unset (standalone package harness).
- **Fleet audit** (manual, `urls.py`/`urls_v1.py` read across every sibling
  module): one live violator — `stapel-translate` mounts its dashboard HTML
  pages at `translate/dashboard/...`, with no canonical segment anywhere —
  exactly the class of bug E004 exists to catch. Every other module (auth,
  billing, calendar, chat, cdn, categories, gdpr, listings, notifications,
  profiles, workspaces, mailtrap, agent, tasks, recordings, geo, video,
  reviews, currencies) mounts entirely under `api/` (nested `admin`
  sub-segments, e.g. auth's `admin_api` gate, stay compliant since `api` is
  present in the same path). Fixing `stapel-translate` is out of scope here
  (its own repo, its own release) — reported to the coordinator.
- Tests: `tests/test_mounts.py` (`TestReservedPaths`,
  `TestModuleSurfaceContainment` — compliant modules, nested-admin-inside-api,
  the translate-dashboard and bare-module-root violations, host URLs never
  flagged, nested `include()` walked, mixed installed-modules report only
  the violators), new fixture `tests/mounts_surface_urls.py`.

## [0.12.1] - 2026-07-17

### Added

- **Redis Streams bus backend** (`stapel_core.bus.backends.redis_streams.RedisStreamsBus`)
  — third standard comm-bus transport alongside Kafka and NATS JetStream.
  Select via `STAPEL_BUS_BACKEND=redis_streams` (or the alias `redis`).
  One Redis stream per topic (`XADD`, optionally capped with `MAXLEN ~` via
  `STAPEL_REDIS_BUS_STREAM_MAXLEN`); one consumer group per subscriber
  (`XREADGROUP`+`XACK`), named after the `group` passed to `consume()` —
  same convention as Kafka's `group.id` / NATS's durable name. Entries left
  pending by a consumer that died mid-handler are reclaimed via
  `XAUTOCLAIM` once idle past `STAPEL_REDIS_BUS_CLAIM_IDLE_MS` (default
  60s) and re-run through the same retry/DLQ path. Delivery semantics
  mirror the existing backends: at-least-once, 3x retry with backoff then
  DLQ (`<topic>.dlq` stream), poison messages DLQ'd raw instead of wedging
  the consumer, fresh consumer groups start at the beginning of the stream
  (matches Kafka's `earliest` / JetStream's `DeliverAll`). New extra
  `redis-bus = ["redis>=5"]` (declared explicitly — redis-py is already a
  transitive dependency via django-redis, but transitivity is not a
  contract); `bus.checks` E001 covers it (`pip install
  'stapel-core[redis-bus]'` hint when `redis` isn't importable). New
  connection settings: `STAPEL_REDIS_BUS_URL` (falls back to `REDIS_URL`),
  `STAPEL_REDIS_BUS_CLAIM_IDLE_MS`, `STAPEL_REDIS_BUS_STREAM_MAXLEN`.

## [0.12.0] - 2026-07-17

Legacy sweep (owner directive: only current code, no backward-compat
shims). **Breaking** — house law: minor bump, no deprecation cycle (alpha
policy: no migrations, clean slate every time).

### Removed

- **`stapel_core.kafka` legacy transport** — `kafka/consumer.py`
  (`BaseKafkaConsumerCommand`), `kafka/producer.py`, `kafka/config.py`,
  `kafka/health.py` deleted; `stapel_core.bus` is the only transport.
  `kafka/__init__.py` no longer re-exports the bus API
  (`Event`/`publish_event`/`get_bus`/`KafkaConfig`) nor the
  `BaseKafkaConsumerCommand` alias — the package now carries only the event
  contract constants (`EventType`, `TOPIC_*`).
- **`EventType.TRANSLATIONS_CHANGED` / `TOPIC_TRANSLATIONS_CHANGED`**
  (deprecated 0.3.x) — the translate→notifications sync is the comm Action
  `translations.changed`; nothing publishes or consumes the Kafka topic.
  `DLQ_PREFIX`/`dlq_topic` also gone from `kafka/topics.py` (the bus backend
  has its own DLQ naming); the `kafka.Event` dataclass (duplicate of
  `stapel_core.bus.Event`) deleted with the transport.
- **Django JWT import shims** — `stapel_core.django.utils`,
  `stapel_core.django.jwt_provider`, `stapel_core.django.authentication`
  deleted; import from `stapel_core.django.jwt.utils` / `.jwt.provider` /
  `.jwt.authentication`.
- **`IRON_HOST`** — env fallback and settings alias removed; `STAPEL_HOST`
  only (settings `__all__` now exports `STAPEL_HOST`).
- **Flat captcha settings** — `CAPTCHA_BACKEND` / `CAPTCHA_SECRET` no longer
  configure anything; `STAPEL_CAPTCHA = {"BACKEND": ..., "SECRET": ...}` is
  the single spelling.
- **Captcha dual `verify()` signature** — the level-kwarg signature sniffing
  (`_call_verifier`) is gone; `CaptchaVerifier.verify(token, ip=None, *,
  level=None)` is the one contract (built-ins updated; custom backends must
  accept the keyword).
- **Language cookie name overrides** — `STAPEL_COOKIE_APP_LANGUAGE` /
  `STAPEL_COOKIE_USE_DEVICE_LANGUAGE` settings removed;
  `stapel_app_language` / `stapel_use_device_language` are hardcoded.
- **`flows.i18n` backward-compat re-exports** — `CATALOG_DIRNAME`,
  `CommDocTranslator`, `DocTranslationCache` import from
  `stapel_core.i18n`; the `STAPEL_FLOWS["DOC_TRANSLATOR"]` default now
  resolves `stapel_core.i18n.CommDocTranslator`.
- **`setup_centralized_admin_logout()`** (deprecated no-op) — use
  `get_admin_logout_urlpattern()`.
- **`JWTStatusView` flat `user` wire block** — the response carries
  `authenticated` + presented `profile` + `tokens`; the legacy auth-identity
  shape (`user.user_id`/`username`/…) is gone from the wire.
- **`RevisionSyncMixin.revision_parameters`** compat alias — use
  `REVISION_PARAMETERS`.

Kept ("legacy"-flagged in the code, but this is live runtime behavior, not
back-compat): DAC behavior when no mandate is engaged (`access/backend.py`),
the `ConfigKeyUnknown` path of `get_config` without `required=`, nav prefix-fallback.

## [0.11.2] - 2026-07-17

Three more owner findings from the same live run, all additive/non-breaking.

### Fixed — validation error params now carry the field's limit (max_length, etc)

DRF's `ErrorDetail` carries only `.code` (e.g. `'max_length'`) — the actual
limit lives on the field that raised it
(`serializer.fields[field_name].max_length`), so a catalog consumer
(frontend i18n) could never render "no more than N characters" for a
`max_length`/`min_length`/`max_value`/`min_value`/`max_digits`/
`decimal_places` field error — `params` was always just `{field}`.

- `StapelDataclassSerializer.is_valid()` now attaches `self` to the raised
  `ValidationError` (`exc.stapel_serializer`); `stapel_exception_handler`
  reads the error code's known limit attribute off that field
  (`_field_limit_params`) and merges it into `params`. A plain
  `rest_framework.serializers.Serializer` that never attaches itself
  degrades to the field-name-only `params` exactly as before.
- Tests: `tests/test_errors.py` (max_length/min_value/max_value errors carry
  their limit when a serializer is attached; a bare `DRFValidationError`
  with no attached serializer stays field-name-only; `is_valid()` without
  `raise_exception` and on valid data behave exactly like stock DRF).

### Added — `error_language` on the error envelope

Live finding: the backend sent a Russian `error` message and the frontend
had no way to know whether that text was safe to show verbatim or needed
translating — `COMMON_ERRORS` templates are always English, but the DRF/
Django-`ValidationError` fallback (`str(detail)`) renders in whatever locale
`LocaleMiddleware`/`Accept-Language` activated, since DRF's own field
messages are `gettext_lazy`.

- `StapelError` gets an additive `error_language` field (the active Django
  locale via `get_language()`, through a `default_factory` so every existing
  construction site — `StapelErrorResponse()`, both `stapel_exception_handler`
  branches — picks it up with no code change there). Canon is unchanged: the
  client still translates by `localizable_error`+`params`; `error` stays a
  fallback/debug string, now with a known language attached.
- Tests: `tests/test_errors.py` (`error_language` present and matching
  `get_language()` by default, follows `translation.override(...)` across
  `StapelErrorResponse` and all three `stapel_exception_handler` tiers).

### Fixed — bus singleton no longer sticks to a stale backend after a settings change

`get_bus()` resolves the backend lazily on first call, but then holds it as
a module-level singleton for the rest of the process. If something called
`get_bus()` once before a later `override_settings(STAPEL_BUS_BACKEND=...)`
(or the pytest-django `settings` fixture, used throughout this suite), the
first resolved backend stuck around regardless of how the setting changed
afterward — the owner caught this live.

- `bus.router` now connects to Django's `setting_changed` signal (the same
  mechanism DRF uses to invalidate its own cached `api_settings`) and calls
  `reset_bus()` whenever `STAPEL_BUS_BACKEND` changes — any runtime
  reconfiguration path (tests first and foremost) invalidates the singleton
  automatically instead of silently keeping the stale backend. Production's
  env-based config needs no such hook (`os.environ` is read once at boot and
  doesn't change without a restart) — the very first `get_bus()` call
  already sees the final value there.
- Tests: `tests/test_bus_nats.py` (`override_settings` and the `settings`
  fixture both invalidate a previously-cached backend; an unrelated setting
  change leaves a live backend instance untouched).

## [0.11.1] - 2026-07-17

### Added — config-manifest required/optional semantics enforced at boot, code-sourced metadata

Follow-up to the 0.11.0 postmortem: `get_config`'s `Required: yes` was only
ever enforced (`ConfigUnavailable`) the first time some code path actually
called `get_config(key)` — possibly deep in a request handler, possibly
never for a key nothing reads through the config seam yet. Separately,
CONFIG.MD's `Purpose`/`Required`/`Default` cells are hand-maintained and can
silently drift from the code's actual default — exactly what had just
happened to `STAPEL_BUS_BACKEND`'s row (still said `...kafka.KafkaBus` after
0.11.0 moved the real default to `...memory.MemoryBus`; fixed in this
release too).

- **New system check** `stapel_core.config.checks` (tag `stapel_config`,
  E001): walks every key marked `required` — CONFIG.MD rows **and**
  call-site declarations (below) — and fails `manage.py check` /
  boot-smoke with `config 'X' is required — needed for: <purpose> — see
  CONFIG.MD` when it has no value and no default. A required key with a
  default never fails (the default is deliberately how "required, but the
  default is safe" is expressed) — only a required key with *nothing* to
  fall back on blocks boot. Registered from `CommonDjangoConfig.ready()`.
- **`declare_config(key, *, source=, purpose=, required=, default=)`** /
  **`declared_config_entries()`** / **`clear_declared_config()`**
  (`stapel_core.config`): call-site metadata registration (first-declaration-
  wins, mirrors `stapel_core.django.swappable.declare_swap`) — a code-sourced
  registry a future CONFIG.MD regenerator can read instead of trusting the
  hand-written table to already be in sync. Never overrides a real CONFIG.MD
  row for the same key (the table stays authoritative); only fills in keys
  the table does not know about yet.
- **`get_config(key, ..., purpose="", required=None)`**: passing these
  kwargs records the same metadata via `declare_config` as a backstop (the
  same "declare explicitly, or record lazily on first use" shape as
  `declare_swap`) — free for any existing call site, no behavior change when
  omitted. One behavior addition: `required=True` explicitly at a call site
  whose key has no CONFIG.MD row yet still fails closed (`ConfigNotDeclared`)
  on a missing value instead of the generic `ConfigKeyUnknown` — required is
  required, declared in the table or not.
- Fixed CONFIG.MD's stale `STAPEL_BUS_BACKEND` default cell (kafka →
  memory), and documented both mechanisms in CONFIG.MD's own preamble.
- Tests: `tests/test_config.py` (`declare_config` registration/first-wins/bad
  source, `get_config`'s new kwargs incl. the unknown-key-but-required
  fail-closed path and backward compatibility when omitted).
  `tests/test_config_checks.py` (required-missing fails, required-present
  passes, optional-missing never flagged, partial-missing reports only the
  missing key, a call-site-only declaration is still gated, CONFIG.MD wins
  over a conflicting call-site declaration for the same key, sanity check
  against core's own real shipped CONFIG.MD).

## [0.11.0] - 2026-07-17

### Changed — BREAKING: bus default backend kafka → memory (in-process)

Live run finding (a client stand): `request_notification` (OTP emails) silently
never left the process — `STAPEL_BUS_BACKEND` defaulted to
`stapel_core.bus.backends.kafka.KafkaBus`, `confluent-kafka` was not
installed, and every `publish()` raised `ModuleNotFoundError` deep inside
`KafkaBus._get_producer()`, swallowed by the (by-contract) fail-soft
`except Exception: logger.exception(...); return False` in
`notifications.request_notification`. Nobody was watching that log.

- **Default backend is now `stapel_core.bus.backends.memory.MemoryBus`**
  (`bus/router.py`, `django/settings.py`) — synchronous, in-process delivery
  to subscribers of *this* process, the correct semantics for a dev box or a
  monolith with no broker. Kafka/NATS are explicit opt-in via
  `STAPEL_BUS_BACKEND` (env var or Django setting) — a deployment that
  already sets it (to anything, including kafka) is unaffected. A
  deployment that relied on the *implicit* kafka default with no explicit
  `STAPEL_BUS_BACKEND` must now set it explicitly to keep cross-process
  delivery — hence the minor bump, not a patch.
- **`stapel_core.bus.publish()` logs loudly on a missing transport
  library**: an `ImportError`/`ModuleNotFoundError` out of the backend
  (kafka/nats without their extra installed) is now logged at `ERROR` with
  topic/event_type and a `pip install 'stapel-core[kafka|nats]'` hint,
  *before* re-raising — callers that fail-soft on publish errors (like
  `request_notification`) still leave a loud trace instead of a silent one.
  Other failures (broker unreachable, etc.) propagate unchanged — no new
  fail-open behavior.
- **New system check** `stapel_core.bus.checks` (tag `stapel_bus`, E001):
  `manage.py check` now fails when the *effective* `STAPEL_BUS_BACKEND`
  names `kafka`/`nats` but the corresponding client library
  (`confluent_kafka`/`nats`) is not importable — caught at boot-smoke time
  instead of the first (silently swallowed) `publish()` in production.
  Registered from `CommonDjangoConfig.ready()`.
- Tests: `tests/test_bus_checks.py` (check clean/error on
  memory/routing/custom/kafka/nats, env-over-setting resolution, loud
  publish-time logging + re-raise, non-`ImportError` failures still
  propagate unchanged). `tests/test_cov_infra_bus.py`'s
  `_resolve_backend_path` default-resolution tests updated for the new
  default.

### Added — admin/API navigation between installed Stapel modules (BACKLOG §37)

A monolith was blind to its own installed apps in the admin: no in-app way
to jump from one Stapel module's admin section to another's, or to a
module's Swagger/schema — only the pre-existing cross-*service* "Services"
menu (STAPEL_SERVICES, admin-suite AS-4), which a monolith doesn't seed
(§37 clarification: "a monolith doesn't seed env — it sees its own apps directly").

- **`stapel_core.django.nav.discover_modules()` / `build_modules()`**: pure
  `INSTALLED_APPS` introspection, no deploy-config seed required. An
  AppConfig counts as a Stapel module when it carries `stapel_module = True`
  (the explicit marker a project's own local app sets to opt in) or its
  `name` follows the published `stapel_*` pip-package convention
  (auto-detected; `stapel_core` itself and its `stapel_core.django.*`
  internal apps are always excluded — framework, not content). Each entry
  resolves `admin_url` (the stock Django per-app admin index,
  `/admin/<app_label>/`, mounts-registry-aware fallback when
  `ROOT_URLCONF` can't resolve it), `swagger_url`/`schema_url` (prefers a
  per-module Swagger mount when the module has one — the §37
  `/<mod>/swagger/` canon — else the deployment-wide Swagger when mounted;
  `None`, never a guessed 404, when introspection is off).
- **Admin index "Apps" block**: `admin/base_site.html` (the existing
  template-override seam) gained an Apps dropdown next to the Services one,
  linking every discovered module to its admin section, Swagger, and
  schema. Wired via the existing `stapel_services` context processor
  (`stapel_modules` key).
- **`GET /nav`** (`stapel_core.django.nav_views.get_nav_urls()`): staff-gated
  JSON aggregate of modules + services + extra nav sections, for a future
  frontend to consume the same navigation the admin renders.
- Tests: `tests/test_nav_modules.py` (marker/pip-convention/core-exclusion
  filtering, 2-3 mocked modules with correct admin/swagger/schema links incl.
  the per-module-vs-deployment-wide-fallback branch, the single-module case,
  the context processor, the `/nav` view incl. staff gating, and a
  template-level render of the Apps block incl. hidden-when-empty).

## [0.10.4] - 2026-07-16

### Added — §55 slice 2: swap declarations, presenter auto-catalog, reference consumer

- **`declare_swap(key, default)` / `declared_swaps()`**
  (`stapel_core.django.swappable`): import-time registration of a swap
  point, independent of the first `get_model()`/`get_presenter()` call
  (which now also records its default lazily, as a backstop). Declarations
  survive `clear_swap_cache()` — they describe the library's swap surface,
  not the host's override state.
- **Presenter auto-catalog** (`stapel_core.django.api.catalog`, spec §4):
  pure introspection of the two registries — declared STAPEL_SWAP points +
  every concrete `Presenter` subclass (now tracked by
  `Presenter.__init_subclass__`; `all_presenters()` exposes it) — rendered
  into `PRESENTERS.MD`: swap key → default class → DTO → field table
  (name/type/source/description, descriptions straight from DAO
  `help_text` / `PresenterField.help_text`). Public API for the scaffold
  wave: `autodiscover_presenters()` (imports `<app>.presenters`
  django-admin-style), `presenter_catalog()`, `render_presenters_md()`,
  `write_presenters_md()`.
- **`manage.py presenter_catalog [--out PRESENTERS.MD] [--check]`**:
  regenerate the catalog, or `--check` it against the file (REL-freshness
  gate — stale/missing catalog exits 1). Core's own `PRESENTERS.MD` is
  committed at the repo root and ships in the wheel (package-data), like
  `CONFIG.MD`.
- **Reference get_presenter() consumer** (`JWTStatusView`): the status
  payload now carries `profile` — the presented user DTO built through
  `get_user_profile_presenter()` (never a direct `UserProfilePresenter`
  import), so `STAPEL_SWAP["USERS_PROFILE_PRESENTER"]` reaches the endpoint
  with no core fork. `null` when anonymous. The flat legacy `user` block is
  unchanged (wire compatibility). `users/presenters.py` now declares its
  swap point at import time (`DEFAULT_PRESENTER` single-sources the dotted
  path) — previously the swap key was invisible until first resolution.
- Docstring updates: the SWAP001 lint is no longer "next wave" — it shipped
  in stapel-tools (`stapel_tools.swap_lint`, part of `stapel-verify`).
- Tests: `tests/test_presenter_catalog.py` (declarations incl.
  first-wins/copy/cache-clear semantics, catalog entries for the users
  pilot, markdown rendering, write, management command incl. `--check`
  fresh/stale/missing, and the status-view `profile` block: presented DTO,
  anonymous `null`, honors STAPEL_SWAP).

## [0.10.3] - 2026-07-16

### Added — `stapel_core.media`: one media interface, two storage paths (images-and-cdn.md §1, §61)

Presenters/serializers call `stapel_core.media.describe(ref)` and get the
immutable render-metadata snapshot (§5: `{mime, bytes, width, height,
aspect, duration_ms, preview_b64, square, variants[]}`) regardless of where
the pixels live. Switching backends is configuration, never a code branch
in the caller.

- **`RenderMetadataProvider` Protocol** + two providers: `pil` (default —
  plain Django `ImageField`/storage, zero infrastructure) and `cdn`
  (delegates to the stapel-cdn service's `cdn.describe` comm Function; the
  recommended production opt-in). Dotted-path escape hatch for custom
  providers.
- **`STAPEL_MEDIA` namespace / `STAPEL_MEDIA_BACKEND`** (flat setting and
  env var honored): `BACKEND` (`"pil"` default), `THUMBNAIL_SIZES`
  (`16/32/64/120`), `PREVIEW_SIZES` (`160/240/480/560/720/1080`),
  `WEBP_QUALITY`, `WATERMARK` (dotted-path PIL engine, off by default),
  `SQUARE_EPSILON`.
- **Reusable ladder core** (`stapel_core.media.variants`) — the tier
  semantics extracted from `stapel_cdn.services` as a library, not a
  copy-paste: pure plan math (`plan_variants`, `scaled_size`, `is_square`,
  `variant_name`) — min-side thumbnails (§3.4), w/h preview branches
  (§3.2), square dedup (§3.3), no upscaling — plus `generate_variants`,
  the PIL engine writing `<stem>__<tier><branch>.webp` siblings through the
  field's own storage. Persisting the returned `VariantMeta` list and
  scheduling (post_save / Celery) are the host's hooks, not this library's
  pipeline. stapel-cdn keeps its pyvips engine over the same semantics.
- **`RenderMetadata` / `VariantMeta` TypedDicts** (`media.types`) — the
  §5 form, hand-mirrored in TypeScript by `@stapel/image`.
- New optional extra: `stapel-core[media]` → `Pillow>=9.0` (only the PIL
  backend needs it; the facade and cdn provider import nothing heavy).

### Changed
- `CdnImageField.get_<name>_url(variant='720', branch=None)` — the URL
  template is unified with stapel-cdn 0.6.0 (images-and-cdn.md §0.1
  finding: this was a second, drifted template). Preview tiers (> 120)
  resolve to their branch file (`{tier}w.webp` default, pass
  `branch="h"` for the height branch); thumbnail tiers stay `{tier}.webp`;
  the base prefix is overridable via `STAPEL_CDN_MEDIA_URL` (default
  `/cdn/media/`). Old call sites keep working and now point at files that
  actually exist under the new cdn semantics.


## [0.10.2] - 2026-07-16

### Added — Projection local mode: colocation semantics (projections-and-composition §1)

One `Projection` declaration now works in two modes; the mode is a property
of the TOPOLOGY at process start, never of business code:

- **`Projection.live_query`** (new field) — the owner's keyed batch Function
  for the local-mode read path. Contract: `{"keys": [<str>, ...]}` →
  `{key: {..fields..}}`.
- **`Projection.force_mode`** (new field) — optional `"local"`/`"remote"`
  override of the auto-detect (e.g. a test exercising the remote path in a
  monolithic dev environment).
- **`resolve_mode(proj)`** — `"local"` when the owning app is installed in
  this process, `"remote"` otherwise. The owner is derived from the first
  `consumes` topic prefix and looked up by *app label* via
  `apps.get_app_config(label)` — NOT `apps.is_installed()`, which compares
  dotted module paths. Relies on the convention "app_label == bus namespace
  prefix" (topology §37).
- **`comm.projections.read(name, keys)`** — the ONE mode-blind accessor
  business code uses instead of querying the `ProjectionModel` directly
  (a direct ORM query silently hard-wires remote mode into the caller).
  remote: one `projection_key__in` query, bookkeeping columns stripped;
  local: one synchronous `call(live_query, {"keys": [...]})`. Identical
  result shape either way: `{key: fields}`, stringified keys.
- **`validate_registry()`** now branches on the resolved mode: a local
  projection is valid without `model` but must declare `live_query`; a
  remote projection must declare `model` (unchanged checks otherwise).
- **`wire_projections()`** skips local-mode projections — no bus
  subscription (the owner applies its own events in-process already; there
  is no table to feed).
- `rebuild`/`drift_check`/`projection_status` remain remote-only (local data
  is live by construction — there is nothing to backfill).

### Added — real `info.version` in OpenAPI (api-versioning plan, step 0)

- `get_spectacular_settings()` gains `package="stapel-<mod>"`: resolves
  `info.version` from the installed distribution's metadata when `version`
  is not passed explicitly. An explicit `version` wins; with neither, the
  historical `"1.0.0"` default is kept (an unknown package logs a warning
  and falls back rather than crashing settings.py). Closes the
  placeholder-version finding: modules passed nothing, so Swagger UI and
  emitted `docs/schema.json` lied about the version.

## [0.10.1] - 2026-07-14

### Fixed — `users_user.avatar` URLField truncation on OAuth signup (500)

- `stapel_core.django.users.User.avatar` widened `URLField` 200→500
  (migration `0007_widen_user_avatar`, expand-only). Django's
  `URLField` defaults `max_length` to 200; real OAuth provider avatar URLs
  (Google/GitHub) routinely exceed that, so the implicit default degraded
  from "wrong length" to `StringDataRightTruncation` on `INSERT` — a 500 on
  signup, not a validation error, since Postgres enforces the column width.
  Belt-and-suspenders companion fix in `stapel-auth` (0.5.5) drops an
  over-long provider avatar rather than crashing.

## [0.10.0] - 2026-07-11

### Added — Projection: event-carried read-models over Action (module-communication §10, Q2)

A fourth comm primitive alongside Action/Function/Task. A cross-domain read
(a catalog listing showing a like count owned by an engagement module) is
served by a **local read-model table** filled from the owner's Action events
— no synchronous call on the read path. The pattern was previously
re-invented per table (idempotency hand-rolled as a unique constraint,
backfill as a one-off script, counters drifting when a bulk `update()`
skipped a `post_save` signal); `Projection` formalises it.

- **`stapel_core.comm.Projection`** — declare `name`, `consumes` (Action
  topic[s]), `model` (a `ProjectionModel` table), `source_key` (payload field
  = row identity), `source_of_truth` (owner Function for rebuild) and an
  optional `sequence_field` ordering token; override `apply(event)` to map an
  event to the upserted fields. Declaring a subclass registers it.
- **`stapel_core.django.projections`** app — the abstract
  **`ProjectionModel`** base (carries `projection_key` unique + `projection_seq`
  + `projection_event_id` + `projection_updated_at`; a concrete read-model
  adds only its projected columns) and the `rebuild_projection` command. No
  migrations of its own (the base is abstract).
- **Generated idempotency + ordering.** The consumer runner upserts a row
  only when the event's position (`sequence_field`, else event timestamp) is
  strictly newer than the row's, so a redelivered duplicate is a no-op and a
  reordered/stale event never overwrites fresher state — idempotency by event
  id + unique source key, no per-table bespoke constraint.
- **Wired through the ordinary action registry** — same in-process
  `on_commit` delivery in a monolith, same bus consumer across services; the
  projection code does not change when modules split.
- **First-class rebuild.** `manage.py rebuild_projection <name>` (or
  `comm.rebuild(name)`) re-derives the whole table from the owner's
  `source_of_truth` Function — batched, all-or-nothing, with progress —
  replacing hand-written backfill scripts; `--check` (`comm.drift_check`)
  compares local vs source row counts without writing; `comm.projection_status`
  reports row count / last sequence / lag.
- **Loud config validation** at app ready (`ProjectionConfigError`): one table
  = one source (no two projections target the same model), the model must
  derive from `ProjectionModel`, required attributes present — a misdeclared
  read-model fails at startup, not on the first stale read.

### Added — Channels JWT auth middleware: WebSocket auth over the same `jwt_provider` (gap G14)

Realtime services no longer hand-roll a WebSocket auth middleware. The HTTP JWT
stack (`middleware.JWTAuthMiddleware` / `authentication.JWTCookieAuthentication`)
now has an ASGI/Channels counterpart that reuses the **same**
`jwt_provider` — same signing config, same token- and user-level blacklists,
same `get_or_create_user_from_jwt` user sync — so a token that authenticates an
HTTP request authenticates a WebSocket identically.

- **`stapel_core.django.jwt.channels`** — `JWTAuthMiddleware` (plain ASGI
  middleware) plus a `JWTAuthMiddlewareStack(inner)` factory for call-site
  symmetry with Channels' `AuthMiddlewareStack`. On success it populates
  `scope["user"]` (the Django user, carrying the transient staff-roles claim)
  and `scope["stapel_claims"]` (the validated token payload) — the WebSocket
  mirror of `request.user`. DB/cache work runs through
  `channels.db.database_sync_to_async`.
- **Two token conventions, documented precedence** (first match wins):
  `Authorization: Bearer <token>` header → `Sec-WebSocket-Protocol` subprotocol
  (both `"bearer.<token>"` and `["bearer", "<token>"]` shapes; schemes
  `authorization`/`bearer`/`access_token`/`jwt`/`token`) → `?token=<jwt>` query
  param. Header first (not logged), query last (lands in access logs).
- **Reject before accept, silently.** A missing/malformed/expired/blacklisted
  token — or any error during validation — closes the handshake with
  application close code **4401** (`CLOSE_CODE_UNAUTHORIZED`, the WebSocket
  analogue of HTTP 401) before `websocket.accept`; the consumer is never
  invoked. Failures log at DEBUG only, so a flood of bad tokens can't spam the
  error log.
- **Optional dependency (`stapel-core[channels]`).** The submodule is never
  imported on a normal HTTP-only Django start (nothing in `stapel_core` /
  `stapel_core.django` imports it); importing it without `channels` installed
  raises a clear `ImportError` pointing at the extra.
- Tests: `tests/test_jwt_channels.py` (27) — token extraction from all three
  channels + precedence, the valid/expired/missing/blacklisted-token and
  banned-user paths, 4401-before-accept, silent (no-error-log) rejection on
  exception, non-websocket pass-through, and the optional-dependency contract
  (not-imported-on-start subprocess check + helpful ImportError when absent).

### Added — Gherkin projection of flows: `.feature` + playwright-bdd step-defs (flow-system.md §3)

The flow is the source, the `.feature` is a projection (wish #3): the
`generate_flow_docs` family gains a Gherkin generator, so one flow now fans
out to SA-doc, flows.json **and** an executable BDD suite — no second source
of truth to drift.

- **`stapel_core.flows.gherkin`** — `render_feature` turns a flow into a
  localized Gherkin `Feature` (one happy-path `Scenario`; positional
  Given/When/Then over the resolved i18n step notes, consecutive keywords
  folded to `And`; non-English languages emit the `# language:` header +
  localized keywords — ru built in, unknown → English). `render_step_defs` /
  `render_fixtures` emit the matching **playwright-bdd** step library
  (first-instance runner decision for all pairs): HTTP steps drive the
  codegen typed client (`@stapel/core` `createStapelClient`, the `stapel`
  world fixture); human/UI steps are honest `TODO(testid)` stubs (the flow
  model carries no testid plan yet — system-design §7.20); action/function/
  task steps are pending side-effect assertions; parametrized/unrouted
  endpoints get explicit pending stubs. Nothing is invented.
- **`manage.py generate_flow_features --out features [--languages] [--llm]`**
  — one self-consistent bundle per project language (`<flow_id>.feature` +
  `steps/flows.steps.ts` + `steps/fixtures.ts`); step-def regexes are the
  resolved notes of that language, so each bundle runs in the project
  language. Byte-stable ⇒ the release-gate drift check (regenerate +
  `git diff --exit-code`) works exactly like the SA-doc trees. i18n
  resolution is the standard chain (catalogs → `translate.resolve` →
  `--llm` DOC_TRANSLATOR with the content-hash cache).
- **`load_flows_json`** — rebuild `(flows, endpoint index)` from an exported
  `flows.json` (inverse of `export_json`): the projection can run from the
  committed machine artifact without booting the producing Django instance;
  never touches the global registry. `write_language_bundle` is the shared
  bundle writer; a parity test proves json-loaded and live-registry flows
  render byte-identical output.
- **Reference artifacts** — `docs/examples/auth-flow-features/`: the three
  stapel-auth flows as committed en+ru bundles generated from a committed
  snapshot (`source/flows.json` + catalogs), gated by
  `tests/test_flow_feature_reference.py` (regenerate-and-diff;
  `STAPEL_REGEN_FLOW_FEATURES=1` to refresh).
- Tests: `tests/test_flow_gherkin.py` (18) + the reference drift gate (2) —
  keyword mapping/dialects, JS-regex escaping, Django→OpenAPI path
  conversion, typed-client step bodies, honest-TODO paths, i18n-resolved
  regexes, bilingual byte-stable bundles, loader round-trip.

### Added — step-up on HIGH admin operations + access audit forwarding (admin-suite AS-6)

Step-up is now part of the standard preset, not opt-in (Q8a): a HIGH-required
admin mutation — `delete` in `@access.standard`, or any operation a model
declares HIGH — needs a *fresh* verification grant on top of the mandate. The
mandate (AS-1) decides whether a role *may* act; step-up decides whether it was
re-proven recently.

- **`stapel_core.access.stepup`** — the policy: `STAPEL_ACCESS["STEP_UP"] =
  {"ENFORCE": True, "LEVELS": ["high"], "SCOPE": "sensitive", "MAX_AGE": 900}`
  (all `no_env`). `ENFORCE` is `True` by default. **Convergence, no auth
  hook**: the grant checked is a `stapel_core.verification` grant — the same
  store stapel-auth's step-up flow and the legacy `/totp/step-up/` bridge write
  to (scope `sensitive`/max_age `900` match on purpose); completing step-up
  anywhere satisfies the admin gate.
- **Enforcement in `StapelModelAdmin`** — `has_{add,change,delete}_permission`
  deny a gated operation without a fresh grant (closing the direct URL, the
  bulk delete action, and inline saves uniformly); the add/change/delete
  *views* return an **educational 403** (core has no web verification flow, so
  this honest 403 telling the user how to obtain the grant is the contract,
  §3.8). MID/LOW operations are never gated; a bare `admin.ModelAdmin` still
  enforces category visibility through the backend but not step-up.
- **Degradation (§3.7)** — step-up self-disables when no verification factor is
  registered (no stapel-auth, no host factor): a grant would be unobtainable,
  so enforcing would brick every HIGH operation. Behavior falls back to the
  AS-1/AS-3 mandate alone; `W005` (`stapel_access`) flags the degraded state.
  Q8a's `ENFORCE=True` only takes effect once the mechanism is present.
- **Audit forwarding (`stapel_core.access.audit`)** — a receiver wired from
  `CommonDjangoConfig.ready()` forwards the two access signals as events:
  `dac_escalation` → `access.dac_escalation`, the new
  `step_up_denied` → `access.step_up_denied`, both to
  `STAPEL_ACCESS["AUDIT_SINK"]` (default the core eventstore, stream
  `AUDIT_STREAM`, gateway-shaped `callable(stream, payload, *, project,
  container)`) and then the optional `NOTIFY` alerting shim. **Best-effort**
  unlike the gateway (whose audit *is* the authorization record): the durable
  record already exists (backend/admin logs) and `dac_escalation` fires inside
  `has_perm`, so a sink failure is logged and swallowed, never raised — a
  telemetry outage must not lock admins out.
- **`access_report`** gains a `step_up` section: enforce/capable/active state,
  scope/max_age/levels, the gated-model × action list, and an *aggregate* of
  how many active staff hold a fresh grant (counts only — no grant material).
- **System checks** — `E004` (malformed `STEP_UP`), `W005` (enforced but
  degraded). No migrations (policy + signals + admin behavior only).
- Tests: `tests/test_access_stepup.py` (31) — policy parse/normalize/reject,
  degradation on/off, HIGH-delete denied without grant / allowed with a fresh
  one, MID/LOW untouched, `ENFORCE=False`, superuser under step-up (A5),
  educational-403 view, `step_up_denied` signal, audit forwarding to sink +
  NOTIFY, sink-failure swallowed, idempotent wiring, report section, checks.

### Fixed — explicit `service_dashboard` flag for `current_dashboard_url` (admin-suite AS-4 follow-up)

The AS-4 review flagged the original `current_dashboard_url` heuristic
("first admissible `dashboards`/`tools` link under the current `URL_PREFIX`")
as too implicit for a mechanism contract — it guesses ownership from URL
shape instead of being told.

- `register_nav_link(..., service_dashboard: bool = False)` — a module now
  declares explicitly that a link *is* its service's dashboard; the
  `STAPEL_ADMIN["NAV_LINKS"]` overlay accepts the same key (full add or
  partial patch).
- `current_dashboard_url()` selects the first admissible flagged link, in
  registry order, when one exists. **Backward-compatible fallback**: with no
  flagged link, it falls back to the original prefix-matching heuristic
  unchanged — existing registrations (pre-flag) keep working.
- **`stapel_core.nav.W003`** (tag `stapel_nav`) warns — does not block — when
  more than one link carries `service_dashboard=True`; the first one in
  registry order still wins, matching the resolution `current_dashboard_url`
  already applies.
- Tests: `tests/test_nav.py` (flag wins over the heuristic and over a
  matching prefix, flag ignores the current prefix, admissibility gating,
  settings-overlay flag, fallback preserved with no flag, first-of-two
  ordering, duplicate-flag warning). MODULE.md navigation section documents
  the selection order.

### Added / Changed — cross-service navigation registries (admin-suite AS-4)

Service navigation is no longer hardcoded in the framework — the legacy
`STAPEL_SERVICES` list in `core/config.py` and the Tools/Monitoring/dashboard
links baked into `admin/base_site.html` + the Swagger inject were policy in a
mechanism (§2.1). Both move to deploy-config:

- **`STAPEL_SERVICES` — deploy-config env-JSON** (§2.2), read by
  `stapel_core.django.nav.get_services`:
  `STAPEL_SERVICES='[{"name":"Auth","prefix":"auth"},{"name":"Billing","prefix":"billing"}]'`
  (a Django-setting list of the same shape also works). Written by the project
  generators (`stapel-create-project` seeds it, `stapel-new-service` appends a
  row — the same discipline as `STAPEL_BUS_ROUTES`), never by the framework. A
  monolith leaves it unset: a single implicit service is derived from
  `URL_PREFIX` and the "All Services" section collapses. **The hardcoded
  `stapel_core.core.config.STAPEL_SERVICES` list is removed** — consumers read
  the registry.
- **`STAPEL_ADMIN["NAV_LINKS"]` — two-channel merge-registry** (§2.3) for the
  Tools/Monitoring/Dashboards sections: a module registers its own dashboard in
  `AppConfig.ready()` via `register_nav_link(key, section=..., title=...,
  url=..., requires="staff", external=False)` (channel 1, re-exported from
  `stapel_core.django.admin`); the project adds/patches/removes via the setting
  (channel 2 — a partial dict patches a code link, a full dict adds one, `None`
  removes). Sections (`tools`, `monitoring`, `dashboards`) are fixed by the
  mechanism; contents are policy. The framework ships **no** monitoring links —
  those are three lines of the project's deploy config.
- **Two render gates**: every link is filtered by the viewer's admissibility
  (`requires` — staff / superuser / an AS-1 clearance level; the target's own
  perimeter — nginx `auth_request`, `IsStaffUserForSwagger` — still guards the
  destination), and the **Swagger links respect the introspection env-gate** —
  they render only when this deployment actually mounts the schema
  (`get_dev_urls` mounts `/swagger/` only for `DJANGO_ENV in {local, dev}`,
  detected by reversing `swagger-ui`).
- **Surfaces**: the admin `base_site.html` and the Swagger UI inject
  (`CustomSpectacularSwaggerView`) both render from the registries via the
  `stapel_services` context processor / `nav_sections` — the hardcoded sections
  are gone.
- **System checks** (tag `stapel_nav`): `E001` malformed `STAPEL_SERVICES`
  env-JSON, `E002` malformed `STAPEL_ADMIN["NAV_LINKS"]` overlay — the render
  layer fails soft (never 500s the admin), so the check is what surfaces the
  misconfiguration at deploy time.
- Tests: `tests/test_nav.py` (registry/merge/env-JSON, render gating for
  staff/superuser/non-staff/anonymous, empty registry, monolith vs
  microservices, malformed-config checks).

### Added — admin visibility by access category (admin-suite AS-3)

Builds on AS-1 (`stapel_core.access`): the `@access` category of a model now
drives what the Django admin shows. Enforcement is the **backend, not app-list
filtering** — `MandateBackend.has_perm` answers every admin permission check,
so a direct `/admin/app/model/` URL is closed exactly like the index entry
(§1.3). How each category lands:

| category | backend (AS-1, unchanged) | admin layer (new) |
|---|---|---|
| `business` | view/add/change/delete per declared levels | nothing — plain ModelAdmin behavior |
| `ops` | `view=HIGH` → invisible below clearance HIGH; mutations FORBIDDEN | read-only **even for superusers** (A5 bypasses the mandate, so the journal contract is re-imposed here); `SHOW_OPS_MODELS` reveals to any staff, still read-only |
| `secret` | every operation SUPERUSER-only | secret fields masked: excluded from forms, rendered as a placeholder — plaintext never reaches the response, even for the superuser |

- **`StapelModelAdmin`** (`stapel_core.django.admin`) — declaration-aware base
  ModelAdmin: ops read-only, secret-field masking (name-pattern autodetection
  on `secret` models, or an explicit `secret_fields` tuple that masks on any
  category), masked fields stripped from forms/`list_display`/`search_fields`
  (icontains probing is an oracle). A bare `admin.ModelAdmin` keeps working —
  the backend still enforces visibility, only the cosmetics are lost.
- **`STAPEL_ADMIN` conf namespace** — merge-registry `MODELS` (dict patches,
  `None` unregisters the admin entirely — direct URL 404; `admin_class` swaps
  the registered admin) and `SHOW_OPS_MODELS` (env-readable dev toggle). The
  access-shaped keys of a `MODELS` entry feed `effective_access` — **one
  resolution** with `STAPEL_ACCESS["MODELS"]` (§3.7), so
  `{"category": "business"}` on an ops journal is real visibility through the
  backend, not cosmetics. A `category` key re-bases the declaration on that
  category's preset (that is what "show to every staff" means), remaining
  level keys patch on top.
- **Ops admins for the core tables, out of the box** (§1.3 — outbox debugging
  no longer needs dbshell): `OutboxEvent`, `TaskRecord`, `EventRecord`,
  `EventRollup`, `PendingAction` are declared `@access.ops` and registered
  read-only; `ScopeToken` is `@access.secret` with `token_hash` masked.
  Attribute-only declarations — **no migrations**.
- **Q9 — django.contrib service tables are ops by convention:**
  `CONTRIB_OPS_LABELS` (auth.Group, auth.Permission, sessions.Session,
  contenttypes.ContentType, admin.LogEntry) default to the ops category while
  undecorated. `auth.Group` is re-registered under a declaration-aware admin
  (groups are the DAC surface — read-only in the admin now; the classic
  editable Group is one override away:
  `STAPEL_ADMIN = {"MODELS": {"auth.Group": {"category": "business"}}}`),
  `sessions.Session` gets a masked read-only admin. Both hidden by default,
  revealed read-only by `SHOW_OPS_MODELS`.
- **Registration hooks** run from `CommonDjangoConfig.ready()` (list
  `stapel_core.django` after `django.contrib.admin`); exotic layouts can call
  `stapel_core.django.admin.registration.setup_admin_visibility()` directly.
- **System checks** (tag `stapel_admin`): E-level for a malformed
  `STAPEL_ADMIN["MODELS"]` registry or unimportable `admin_class`, W-level for
  cross-service labels and for a settings overlay downgrading a declared
  `secret` model (§1.4 — honored, never silent).

### Changed / Security — staff shadow-sync is now REPLACE, not upgrade-only (admin-suite AS-2)

Consumer half of the staff-role transport (producer lives in stapel-auth
[Unreleased], AS-2 — wording aligned). Auth is the single source of truth for
staff status; the sync-down in `get_or_create_user_from_jwt` switches from
**upgrade-only** to **REPLACE from the claim** (c.3).

- **`staff_roles` field on `AbstractStapelUser`** (`JSONField(default=list)`,
  migration `users/0006`): the shadow copy of the `staff_roles` JWT claim.
  Auth is the single writer (A2); consumers only mirror it.
- **`serialize_user_to_jwt_data` emits the `staff_roles` claim** on
  staff/superuser tokens only, sorted for a stable ordering. Present-but-empty
  is authoritative "zero roles"; absence means the model has no field (pre-AS-2)
  and consumers must not touch local state.
- **`get_or_create_user_from_jwt` sync-down REPLACE (c.3, breaking on the
  consumer side):** `is_staff` / `is_superuser` are now REPLACED from the token
  (a cleared flag DOWNGRADES a local staff/superuser — revocation finally
  lands, A3). `staff_roles` is REPLACED **only when the claim is present**;
  absence = no information (never grant, never revoke from silence). The old
  "upgrade-only" rule is gone. Migration path for services relying on *locally
  assigned* staff flags on shadow users: recreate those staffs in the auth
  service before upgrading; after the upgrade a fresh-token login overwrites
  local `is_staff`/`is_superuser` with the auth-side values. Old tokens without
  the claim change nothing, so mixed fleets degrade safely during rollout.
- **Security — re-elevation hole closed.** On the auth service / monolith
  (`JWT_CREATE_USERS_FROM_TOKEN=False`) a token now writes **no** staff
  attributes into the canonical store at all. The pre-AS-2 upgrade-only rule
  wrote into that store, so a replayed stale staff token could re-elevate a
  demoted admin; that is gone.
- **Bridge to AS-1 (`stapel_core.access`):** the validated claim is stamped
  onto the request user as the transient `CLAIM_ATTR`, so `MandateBackend`'s
  `claim_roles` source reads the fresh token, not a stored field.
- **Resurrection window closed at refresh:** the JWT middleware's proactive and
  fallback refresh now re-mint via `load_user_by_uid` (fresh DB) instead of the
  refresh token's own up-to-7-day-stale claims, so a revoked role/flag cannot
  resurrect on refresh under REPLACE.

### Added — `stapel_core.i18n`: bilingual content shipping (i18n-shipping wave 0)

- **`stapel_core.i18n`** — the flow-i18n contour generalized to arbitrary
  content **domains** (i18n-shipping.md §1). A domain `D` (`"flows"`,
  `"errors"`, …) ships per-app catalogs `<app>/translations/D.<lang>.json`
  (flat `{key: text}`), discovered over INSTALLED_APPS and merged
  **later-wins** — a host app (last) overrides any module text **without a
  fork**, the same merge-over-builtins semantics as every other registry.
  `load_app_catalogs(domain, language)`, `CommDocTranslator` and
  `DocTranslationCache` moved here; `flows.i18n` is now the `"flows"` domain
  over it and re-exports them (backward compatible).

- **`register_service_errors` override contract pinned** — the global error
  registry is `dict.update`, so a later (host) registration overriding an
  earlier en text is the *en tier of the fork-free override seam* (§3), not an
  accident. Fixed by `tests/test_error_i18n_contract.py` so it is never
  "hardened" into a duplicate check. `docs/errors.json` stays en-only /
  language-agnostic; localized error texts live in
  `translations/errors.<lang>.json`.

- **`STAPEL_I18N`** (`i18n/conf.py`) — a thin cross-domain namespace:
  `LOCALES` (default `["en","ru"]`), the single "project languages" knob that
  `STAPEL_FLOWS["DOC_LANGUAGES"]` now delegates to (`project_languages()`,
  soft — an explicit `DOC_LANGUAGES` still wins); `EXTRA_CATALOG_DIRS` (catalog
  roots outside the apps); `TRANSLATOR` / `SOURCE_LANGUAGE` (the
  domain-agnostic machine-translation seam, the `llm.translate` comm Function
  by name — core never imports the agent package).

- **`translate_catalogs --domain D --lang X`** — write-time catalog generation
  with a `.state.json` **provenance sidecar** (`{key: {hash: h(source_en),
  origin}}`). Per key: keep (source hash unchanged) → seed from a curated
  corpus (`--seed`, `origin: seed:<label>`) → the translator seam (`--llm`,
  content-hash cached, byte-stable, `origin: llm` = machine/unreviewed) → left
  missing (fails the gate). `--approve KEY… | --approve-all` flips reviewed
  keys to `origin: human` without retranslating. Editing the en canon
  auto-staleness-marks exactly the affected key.

- **`check_translation_catalogs --domain D [--strict]`** — CI gate (module
  pytest wraps `check_translation_catalogs(...)` like `check_flows`): **E** on
  a missing key, a stale one (en changed, translation didn't), a `{param}`
  mismatch vs the canon (a client override MUST preserve the placeholders), or
  a non-byte-stable file; **W** counts unreviewed (`origin: llm`/unknown)
  values (`--strict` makes them fatal, for after the first review pass).

- **`generate_error_docs [--lang X]`** — the human-readable
  `docs/errors.<lang>.md` reference (i18n-shipping.md §4), a byte-stable table
  joining the error registry with the language catalog (uncovered keys marked
  `_(en)_`). Gate it with the same regenerate-and-diff pattern as the flow
  docs.

### Added — `stapel_core.secrets`: secret-provider seam (arch-stapel-vault Part 1)

- **`stapel_core.secrets`** — secret resolution as a core *mechanism*, not a
  backend. `get_secret(name, default=…)` resolves a secret through a
  dotted-path provider seam `STAPEL_SECRETS["PROVIDER"]` (like `AUDIT_SINK` /
  `ROLE_SOURCES`). Provider duck type: `get(name) -> str | None`. The default
  is `EnvSecretProvider` (`os.environ`) — local dev, the `minimal` preset and
  every unconfigured project behave exactly as before, with **zero new
  dependencies**. Pointing `PROVIDER` at `stapel-vault`'s
  `VaultSecretProvider` (separate OSS module) is what moves production secret
  storage off the environment into OpenBao / HashiCorp Vault. Decision
  2026-07-06: env for prod secrets is unacceptable — this is the seam that
  closes it.

- **Per-process cache with TTL** — a resolved value is memoized for
  `STAPEL_SECRETS["CACHE_TTL"]` seconds (default 300) so the hot path never
  re-hits a remote store per request. The TTL doubles as the rotation re-read
  window; `invalidate_secret(name=None)` forces an eager re-read after a
  rotation (stapel-vault's rotation hook). Positive-only cache — a miss is
  never cached, so a just-added secret is visible immediately. `CACHE_TTL=0`
  disables caching.

- **Fail-closed** — a provider returning `None` with no caller `default`
  raises `SecretUnavailable` (a missing production secret is a loud boot
  failure, never a silent `None`). The env provider is the deliberate
  exception (`fail_closed = False`): missing env var + no default → `None`,
  preserving the `os.environ.get` semantics existing settings modules rely on.

- **Bootstrap-tolerant** — production settings modules resolve `SECRET_KEY`
  before `django.setup()`, so provider selection cannot depend on
  `django.conf.settings`. When settings are unreadable, the provider is taken
  from the explicit `STAPEL_SECRETS_PROVIDER` env var (the generic `PROVIDER`
  key stays `no_env`). `stapel_core.django.settings` now resolves `SECRET_KEY`
  and `JWT_SECRET_KEY` through `get_secret(...)` with their existing defaults —
  transparent under the env provider, Vault-backed when configured, no config
  change required.

- **prodguard compatibility** — the SEC-4 guards operate on the *resolved*
  value: `guard_secret("SECRET_KEY", get_secret("SECRET_KEY"))` catches a
  placeholder/short/empty secret identically whether it came from env or
  Vault; the guard needs no provider knowledge (documented in
  `django/prodguard.py`).

- **System checks** (tag `stapel_secrets`) — W-level (the env default always
  works): W001 provider not importable, W002 resolved value is not a
  provider. Deliberately does not probe connectivity.

### Added — `stapel_core.access`: staff mandate — computed admin rights (admin-suite AS-1)

- **`stapel_core.access`** — mandatory access control for staff/admin
  (docs/admin-suite.md §3): staff permissions are a *computed function* of
  (model declaration × role clearance), not accumulated `auth_permission`
  rows. Declarations: `@access(view=…, add=…, change=…, delete=…,
  category=…)` with presets `@access.standard` (business; view=LOW,
  add/change=MID, delete=HIGH — also the implicit default of every
  undecorated model), `@access.sensitive`, `@access.ops` (read-only journal,
  view=HIGH, mutations forbidden), `@access.secret` (superuser-only). The
  declaration is a plain class attribute — no `Meta.permissions`, no
  migrations; a decorator change takes effect on deploy (A1, no drift by
  construction). Admin category (business/ops/secret) lives in the same
  declaration, ready for the AS-3 visibility layer.

- **`MandateBackend`** (auth backend): `has_perm("app.change_model")` is
  evaluated at call time — parse codename → effective declaration
  (decorator merged with the `STAPEL_ACCESS["MODELS"]` overlay) → max
  clearance of the user's roles (with per-app scopes) → level comparison.
  Superuser is outside the mandate (A5); non-staff and inactive users are
  never granted; custom (non-CRUD) codenames are left to DAC. Roles resolve
  through the **`ROLE_SOURCES` seam** — an ordered chain `(user) ->
  list[str] | None`, default: JWT-claim attribute (AS-2 transport stamps
  `_stapel_staff_roles_claim`) → local `staff_roles` field → Django groups
  named `role:<name>`; the first non-`None` answer is authoritative, even
  when empty (a revocation synced down must not be resurrected by stale
  groups). With no roles resolvable the mandate disengages — existing
  projects keep today's behavior until the first role is assigned (opt-in).

- **Role registry `STAPEL_ACCESS["ROLES"]`** — merge-registry over builtins
  `viewer`(LOW) / `editor`(MID) / `admin`(HIGH): patch per key, define new
  roles (`clearance` required), `None` disables. App scopes shipped in v1
  (Q7): `{"accountant": {"clearance": "low", "apps": {"stapel_billing":
  "high"}}}` — the scope entry replaces the base clearance inside that
  app_label. Definitions are deploy config, assignments belong to the auth
  service (A2); a runtime-definitions mode is *reserved* behind
  `RUNTIME_ROLE_DEFINITIONS` with a written mini-design (`access/roles.py`
  docstring), not implemented.

- **DAC overlay with audit (A4)** — `AuditedModelBackend`, a drop-in
  `ModelBackend`: manual point-grants keep working; a grant used *above*
  the user's mandate is logged (`stapel_core.access` logger) and emits the
  `dac_escalation` signal — allowed by default, never silent.
  `STAPEL_ACCESS["STRICT"] = True` makes the mandate a ceiling (escalation
  denied for staff; superuser and custom codenames unaffected).

- **`access_report` management command** (`--json`) — the audit surface:
  role × model × operation matrix, every DAC grant above the mandate (incl.
  grants of role-less staff), models without an `@access` declaration.

- **System checks** (tag `stapel_access`): E001/E002 malformed
  ROLES/MODELS policy, E003 STRICT requested but unenforceable (plain
  `ModelBackend` in the chain), W-level hints for a configured-but-not-
  installed backend, unaudited DAC, unknown model labels (legal in shared
  microservice deploy configs), and the reserved runtime-roles flag.

- Out of AS-1 scope, staying on the roadmap: JWT `staff_roles` claim +
  sync-down + `StaffRole` assignments in stapel-auth (AS-2), admin
  visibility / `StapelModelAdmin` / secret-field masking (AS-3), step-up on
  HIGH operations (AS-6). `ensure_staff_group_permissions` (`groups.py`)
  remains the documented non-mandate legacy path.

### Added — `errors.json` codegen artifact + declarative remediation (error-remediation)

- **`errors.json` — the backend companion of `schema.json`/`flows.json`.** New
  management command `generate_error_keys --out docs/errors.json` emits the
  language-agnostic registry of every `error.<status>.<name>` key the instance
  can raise: a JSON array of `{code, status, params, remediation, en}`, sorted
  by code, byte-stable (a no-op regen is a no-op diff — drift-gate ready). The
  shape matches what the frontend `gen-errors.mjs` currently produces by parsing
  `errors.py` directly, so a pair can migrate onto the emitted artifact without
  a format change (frontend follow-up). The command populates the registry
  deterministically — `autodiscover_modules("errors")` for every INSTALLED_APP
  plus the cross-cutting core mechanisms (`stapel_core.verification.errors`,
  `stapel_core.django.captcha`) and any `settings.STAPEL_ERROR_MODULES` — rather
  than relying on whichever view/serializer happened to be imported.

- **Declarative `remediation` on the error registry
  (`stapel_core.django.api.errors`).** `register_service_errors(errors,
  remediation=None)` gains an optional `code -> remediation` map — a
  machine-readable "what to do" hint from the finite `REMEDIATION_VOCAB`
  (`retry`, `wait_and_retry`, `reauthenticate`, `verify`, `fix_input`,
  `contact_support`, `bug`). It is validated at registration (every key must be
  in the accompanying `errors` map and carry a vocabulary value). Undeclared
  keys fall back to `default_remediation(code, status, params)`, a status+name
  heuristic ported byte-for-byte from the frontend, so the artifact carries a
  remediation for every key by construction. `build_error_registry()` projects
  the global registry into the `errors.json` structure. The `verification` and
  `captcha` mechanisms now declare their own remediation (e.g. a lost
  verification challenge → `verify`, a network block → `contact_support`).

- **Captcha error text aligned to the canonical (fuller) copy.**
  `stapel_core.django.captcha` now registers `error.400.captcha_invalid` /
  `error.400.captcha_required` with the same wording consumers use
  (`"Captcha verification failed. Please try again."` / `"Captcha token is
  required."`), so a service that re-declares these keys produces an
  order-independent `errors.json`.

### Added — hardened prod-guard for generated-project settings (SEC-4/SEC-6)

- **`stapel_core.django.prodguard`**: `guard_secret(name, value, min_length=50)`
  and `guard_db_password(password)` — the prod-only startup checks
  `stapel-tools` templates now call from `core/settings/prod.py` (monolith /
  microservices) and the minimal preset's `DJANGO_ENV=prod` branch
  (docs/security-programme.md gaps B2/B6). The old inline guard only rejected
  an empty `SECRET_KEY` or one starting with `django-insecure-`; a shipped
  `.env.example` placeholder (`change_me_to_a_long_random_string`) or the
  default `POSTGRES_PASSWORD=stapel`/`change_me` sailed straight through into
  a live deployment. `guard_secret` now also rejects any `change_me*`-prefixed
  value and anything shorter than 50 characters (raised or lowered per call
  via `min_length`); `guard_db_password` rejects the library's dev-only
  Postgres default and the placeholder value, case-insensitively. Both raise
  `django.core.exceptions.ImproperlyConfigured` (fail-closed, same shape as
  the existing DEBUG/JWT-secret checks). Pairs with SEC-6 in `stapel-tools`,
  which now writes freshly generated secrets into `.env` at project creation
  so these guards only ever fire on the "deployed as downloaded" mistake, not
  on a normally-configured project.

### Added — `stapel_core.django.mounts`: canonical URL mounting (arch-monolith-mounting)

- **`stapel_core.django.mounts`** — the mount registry: where modules live in
  *this* deployment, merge-over-builtins like every other Stapel registry
  (`STAPEL_MOUNTS` setting; builtins: local `admin` with URL namespace
  `admin`, external `auth` at `f"{STAPEL_AUTH_SERVICE_PREFIX}/"` when that
  setting is non-empty). Local mounts resolve with `reverse()` (correct under
  include-prefix mounting *and* `SCRIPT_NAME`/`FORCE_SCRIPT_NAME`); external
  mounts (sibling services behind the same proxy) are script-prefix +
  declared prefix. API: `get_mounts` / `get_mount` / `mount_path` /
  `mount_reverse` / `admin_login_url` / `admin_index_url` +
  `lazy_admin_login_url` / `lazy_admin_index_url` for settings modules.
  Root cause fixed (found live on a sub-path-mounted project): `LOGIN_URL`
  and every cross-module target were hardcoded root-relative, so a project
  mounted whole under a prefix redirected anonymous users to
  `/admin/login/` → `/auth/admin/login/` → 404.

- **`LOGIN_URL` / `LOGOUT_REDIRECT_URL` defaults are now lazily derived**
  from the registry instead of the hardcoded `"/auth/admin/login/"`.
  Backward compatible: with default settings the derivation evaluates to
  exactly the old value; a monolith sets `STAPEL_AUTH_SERVICE_PREFIX = ""`
  and gets `reverse("admin:login")`, which follows any mount prefix. The
  same derivation now feeds `AdminLoginRedirectMiddleware`,
  `JWTCookieLoginView`'s post-login fallback (was hardcoded
  `/auth/admin/`), `setup_centralized_admin_login()` /
  `get_admin_logout_urlpattern()` (now script-prefix aware), and the
  admin/swagger cross-service navigation (`django/admin/context.py`,
  `django/openapi/swagger.py` — URLs built through `get_script_prefix()`).

- **System checks (tag `stapel_mounts`, `django/checks.py`)** —
  `stapel_core.mounts.E001/E002`: `LOGIN_URL` / `LOGOUT_REDIRECT_URL` /
  `LOGIN_REDIRECT_URL` pointing at a path this URLconf cannot `resolve()`
  (and matching no declared external mount) is a **deploy-time error**, not a
  user-facing 404 after redirect; URL-name values are `reverse()`-verified.
  `E003`: malformed `STAPEL_MOUNTS`. `W001`: Django's untouched stock
  defaults (`/accounts/login/`, `/accounts/profile/`) that don't resolve —
  warning only, a pure-API service that never redirects there should not be
  blocked.

- **Module convention pinned (MODULE.md)**: a stapel module never emits an
  absolute URL path — only `reverse()` / URL names / the mount registry.
  URL-target settings should be URL names (`LOGIN_REDIRECT_URL =
  "admin:index"`) or lazy derivations.

## [0.8.0] - 2026-07-06

### Changed — taskstore Django label renamed (frees `stapel_tasks` for the tasks module)

- **`stapel_core.django.taskstore` app label: `stapel_tasks` → `stapel_taskstore`.**
  The internal comm-**Task** persistence app (records for async named
  background operations — module-communication §2.1) historically claimed the
  Django label `stapel_tasks`. The new generic user-facing task/kanban module
  **stapel-tasks** (0.1.0) owns that canonical label, and two apps cannot share
  a label in one `INSTALLED_APPS` (`ImproperlyConfigured: Application labels
  aren't unique`). Core vacates to `stapel_taskstore` so both coexist
  (docs/tasks-module.md §2/§11). The two are unrelated: "comm Task" = a
  background function; "stapel-tasks" = boards/cards/kanban. Renaming a label
  is part of the public app contract, hence a **minor** bump.

- **The physical table name is unchanged.** `TaskRecord` now pins
  `Meta.db_table = "stapel_tasks_taskrecord"` (its historical auto-derived
  name). This makes the rename **label-only**: no `ALTER TABLE`, no data
  movement, lowest risk for existing deployments. Table names are internal
  (not a contract); the label is what collided. `makemigrations --check` is
  clean — no new migration is generated.

- **Migration note for existing projects.** Django keys applied migrations and
  content types by app *label*. After upgrading, relabel the history so Django
  recognizes the app as already migrated (nothing physical changes):

  ```sql
  UPDATE django_migrations   SET app       = 'stapel_taskstore' WHERE app       = 'stapel_tasks';
  UPDATE django_content_type SET app_label = 'stapel_taskstore' WHERE app_label = 'stapel_tasks';  -- if contenttypes is installed
  ```

  Alternative (no SQL): `python manage.py migrate stapel_taskstore --fake`
  (leaves harmless stale `stapel_tasks` rows in `django_migrations`).
  Projects that key `MIGRATION_MODULES`/`DATABASE_ROUTERS` by the old label
  must update the key `stapel_tasks` → `stapel_taskstore`. Fresh installs need
  nothing — they create `stapel_tasks_taskrecord` under the new label directly.

## [0.7.0] - 2026-07-06

### Added — `stapel_core.gateway`: privilege gateway mechanism (Studio SN-4)

- **The security primitive behind "capability, not credentials"**
  (system-design §5.9; studio-design §2.3): untrusted code in a project
  container calls declared **verbs** through one known endpoint; every
  key/password/script stays behind the gateway in the control plane (S1).
  This module is the OSS mechanism only — concrete verbs and policies are
  the deployment's (Studio's) business.
- **Verb declaration** — name + mandatory JSON schema for arguments +
  policy `{tiers, rate_limit, require_confirmation, audit_stream}` +
  handler (dotted path or callable): `register_verb()` / `@gateway.verb`
  in `AppConfig.ready()`. **Merge-registry** with
  `STAPEL_GATEWAY["VERBS"]`: settings entries patch a code-declared verb
  per key (policy merges per field), declare settings-only verbs, or
  disable a verb with `None`. **Deny-by-default**: an undeclared verb
  does not exist (404, no capability enumeration).
- **Scope tokens** (`issue_token` / `verify_token` / `rotate_token` /
  `revoke_token` / `purge_expired_tokens`) — project-scoped, short-lived
  (`TOKEN_TTL`, 1h). Contract decision: **opaque, stored as sha256 only**
  (per the flow-mcp trade-off — tokens are few, verification is one
  indexed lookup, and instant revocation beats saving it; a signed token
  needs a revocation table anyway). `sgw_` prefix for secret scanners;
  optional bindings to a `container` and a `network` (exact IP or CIDR).
  Rotation keeps bindings, kills the old token (optional grace window).
- **Network identity check** — three-factor authorization on the HTTP
  door (project id = addressing, token = right to speak, network = the
  physical caller): `STAPEL_GATEWAY["NETWORK_VERIFIER"]` seam;
  the default enforces the token's bound IP/CIDR from `REMOTE_ADDR`
  (never a forwarded header — proxy trust belongs in a custom verifier);
  `REQUIRE_NETWORK_BINDING` makes unbound tokens unusable over HTTP.
- **Two call surfaces** — HTTP for containers
  (`gateway.get_gateway_urls()` → `POST api/_gateway/<verb>/`,
  `Authorization: Bearer sgw_…`, statuses 200/202/400/401/403/404/429/
  502/500) and comm Functions for control-plane callers
  (`gateway.invoke`, `gateway.confirm` — registered by the
  `stapel_core.django.gateway` app, which is opt-in, not in
  `COMMON_INSTALLED_APPS`: a privilege surface is mounted deliberately).
- **Audit without holes (S6)** — exactly one line per invocation outcome
  (executed ok/failed, denied by any check incl. token/network/config
  errors, parked pending, confirmed, rejected, expired) with who/what/
  when/channel/ip/token/args (fingerprinted over `AUDIT_ARGS_MAXLEN`).
  Sink is a dotted-path seam (`AUDIT_SINK`), default appends to
  `stapel_core.eventstore` stream `audit` (per-verb `policy.audit_stream`
  override). Sink failure is fail-closed and fail-noisy (`AuditFailure`).
- **Policy engine** — `STAPEL_GATEWAY["POLICY_ENGINE"]` seam; the default
  checks tiers (unresolvable tier on a restricted verb **denies**;
  `TIER_RESOLVER` seam) and rate limits (`"30/m"`-style, fixed window,
  counted per `(verb, project)`; `RATE_LIMITER` seam, cache-backed
  default; malformed limit = config error, never "unlimited").
- **Two-phase confirmation** — `require_confirmation` parks the validated
  call as a `PendingAction` row (TTL `CONFIRMATION_TTL`, 15 min) and
  returns `202 {confirmation_id}`; execution takes `gateway.confirm(id,
  approved_by=…)` — comm/Python only, deliberately absent from the
  container surface (a hijacked agent must not confirm its own
  destructive action). The confirmed leg re-runs schema + policy, is
  claimed atomically (no double-execute), and stamps `confirmed_by` into
  context and audit.
- Optional extra `stapel-core[gateway]` (jsonschema) — verb-args
  validation is mandatory and fails **closed** when the validator is
  unavailable (S5).
- Root export `stapel_core.gateway` (lazy). 86 new tests (1221 total).

## [0.6.0] - 2026-07-06

### Added — `stapel_core.eventstore`: append-only stream primitive (Studio SN-3′)

- **One seam for the many high-volume append streams** (LLM-call ledger,
  gateway audit, analytics, delivery logs) — written often, read as
  aggregates, grow without bound, out of band with business transactions
  (docs/data-storage-and-observability.md §1; studio-design §3, three storage
  contours). Modules write through the facade, never a backend.
- **`EventStore` ABC + backend seam** — `STAPEL_EVENTSTORE["BACKEND"]`
  (dotted path); default `PostgresEventStore`. Per-stream override via
  `STAPEL_EVENTSTORE["ROUTES"]` (merge-routing by stream name, like
  bus-routing). ClickHouse is the documented scale-out evolution point — the
  ABC already permits it; not implemented here.
- **Facade API** — `append(stream, payload, *, ts, project, task, container)`,
  `append_batch`, `query(stream, *, after, limit, time_range, filters)` →
  `EventPage` (cursor read, `(ts, id)` tie-break so bursts never skip/repeat a
  row), `rollup(stream, *, group_by, sum_fields, into=…)` → `RollupRow`s,
  `purge(stream, *, older_than)`, `flush()`.
- **Append-only rows** — `{stream (indexed), ts (indexed), payload jsonb,
  project/task/container (generic, nullable, indexed)}`. Identity columns are
  promoted out of the payload for cheap slicing; the framework does not ascribe
  meaning to them.
- **Write buffer** — batch-flush by size or interval (`BUFFER_SIZE` /
  `BUFFER_INTERVAL`); flush runs the DB I/O outside the lock. `BUFFER_SYNC`
  write-through fallback for tests/low-volume; reads flush first
  (read-your-writes). `atexit` flush so buffered events are not lost.
- **Generic rollup helper** — group-by (identity columns or payload keys) +
  sum-fields, aggregated in Python so it is identical on every engine
  (bool/non-numeric values skipped from sums). Optional `into=` upserts the
  buckets into a rollup table with replace (recompute) semantics; concrete
  rollups are the consumer's business.
- **Per-stream retention** — `STAPEL_EVENTSTORE["RETENTION"]` /
  `["RETENTION_ROLLUP"]` (raw ≠ rollup), applied by
  `manage.py sweep_eventstore` (cron/beat).
- **PostgreSQL time-partitioning** — `django/eventstore/partitions.py` SQL
  generators (`parent_ddl` range-partitioned parent, `ensure_partitions_sql`,
  `create/drop_partition_sql`) driven by `manage.py eventstore_partition`
  (idempotent, `--dry-run`). **SQLite minimal profile degrades to one plain
  table, no partitions** (documented); the partition command reports skipped
  rather than erroring.
- App `stapel_core.django.eventstore` added to `COMMON_INSTALLED_APPS`
  (models `EventRecord`/`EventRollup`, migration `0001_initial`).

Tests: append/cursor paging + tie-break, identity/payload filters, half-open
time ranges, buffer (size/interval/sync/flush), rollup (group/sum/into/replace),
retention purge + sweep command, stream routing, cursor token round-trip,
partition SQL generation (structural — Postgres not available locally) and
SQLite plain-table degradation. Base 1101 → 1133.

## [0.5.1] - 2026-07-05

### Fixed — RevisionMixin: phantom revision on `save(update_fields=...)` + duplicate issuance under concurrency (review H-3)

- **Phantom revision.** `save(update_fields=["draft"])` used to bump the
  in-memory `revision` (and every post_save receiver / emitted event carried
  it) while the DB kept the old number — the next content change reused the
  phantom number and a sync client that had stored it from the event skipped
  that change forever. New contract: `update_fields` **without** `"revision"`
  means a scoped non-synced write — **no bump**; DB row, instance and
  post_save events stay consistent on the current revision. Passing
  `update_fields=[..., "revision"]` is the explicit opt-in to bump-and-persist
  (that path already worked and is unchanged). Plain `save()` is unchanged.
- **Duplicate issuance.** The docstring promised `select_for_update`, but no
  lock existed: two concurrent saves read the same `MAX(revision)` and shared
  a number, so `get_changes_since` lost one of them. Issuance is now
  serialized: PostgreSQL — `pg_advisory_xact_lock` keyed on the table, held
  to COMMIT (unique **and** commit-ordered numbers across processes); other
  backends (SQLite minimal profile, where `SELECT ... FOR UPDATE` is
  unavailable) — a process-local mutex per (db alias, table) around
  issue+commit. Documented caveat: outside PostgreSQL the mutex releases
  before an *outer* `transaction.atomic` commits — multi-threaded writers
  with long outer transactions should use PostgreSQL (or SQLite
  `"transaction_mode": "IMMEDIATE"`).
- `save()` now respects `using=` / the DB router when issuing revisions
  (`transaction.atomic(using=...)` + `.using(...)` aggregate).

Tests: update_fields persist/event consistency, H-3 sync-loss repro, one-shot
iterable `update_fields`, nested-atomic regression, threaded uniqueness
(8 threads × 5 saves — doubles as the sqlite-compatibility check).

## [0.5.0] - 2026-07-05

### Added — flow SA-document renderer: mermaid + endpoint tables + bilingual trees (flow-system.md §4)

`generate_flow_docs` now renders a **pretty SA-document** through the new
`STAPEL_FLOWS["FLOW_DOC_RENDERER"]` seam (dotted path; default
`DefaultFlowDocRenderer`). Per flow: a GitHub-native `mermaid` step diagram
(human = stadium node, HTTP = rectangle, action/function/task = subroutine;
sequential edges), the numbered steps, and an **Endpoints** table carrying
request/response serializers and the step-up **verification contract**
(`scope` + factors). A module swaps the whole look by pointing the seam at
its own class — no fork.

- **Renderer chrome is localized** (`## Steps` / `## Шаги`, `Actors` /
  `Актор(ы)`, table columns, `User action`) via a `language` argument, while
  the *content* still resolves from i18n keys. Unknown languages fall back to
  English chrome. This closes the piece deferred from 0.4.0 (§2 left the
  chrome hardcoded). `render_flow_markdown` / `render_index_markdown` gained
  an optional `language` parameter (default English — literal-only callers
  are unaffected in wording except the scaffolding is now English, matching
  `DOC_SOURCE_LANGUAGE`).
- **`generate_project_docs`** — new management command: one **byte-stable
  doc tree per `STAPEL_FLOWS["DOC_LANGUAGES"]`** language (`["en", "ru"]` by
  default) from the single language-agnostic `flows.json`. Layout
  `docs/flows/{flows.json, README.md, en/…, ru/…}`; the root README links
  every language tree. Deterministic output makes the release-gate drift
  check (`generate_project_docs` + `git diff --exit-code`) meaningful —
  regeneration without source changes = zero diff.
- New settings: `FLOW_DOC_RENDERER`, `DOC_LANGUAGES`. New public API:
  `DefaultFlowDocRenderer`, `get_flow_doc_renderer`, `render_flow_markdown` /
  `render_index_markdown` (now re-exported from `stapel_core.flows`).

Additive: existing `generate_flow_docs`, `flows.json` schema and literal-only
flows are unchanged.

### Fixed — deterministic endpoint enumeration (docs + check_flows)

`iter_api_endpoints` now skips the framework-auto `HEAD`/`OPTIONS` verbs on
DRF ViewSets. DRF binds an auto `HEAD` (mirroring `GET`) into the view's
`actions` mapping at *request* time, so whether an endpoint had been hit at
runtime leaked into the rendered docs and the endpoint-coverage check — a
byte-stable render (and the release-gate drift check) cannot depend on that.
HEAD/OPTIONS are never business steps.

## [0.4.1] - 2026-07-05

### Fixed — netintel circuit-breaker concurrency + log hygiene (defensive)

- `netintel._breaker_*` now take `_provider_lock` for all breaker state access.
  The failure counter is a shared read-modify-write (`state[0] += 1`); under a
  concurrent fail-open flood on N threads the unlocked increment dropped counts,
  so the breaker opened *later* than its threshold. The module comment claiming
  the state was "guarded by `_provider_lock`" is now true. Behaviour change is
  strictly a faster, exact trip on the Nth real failure; no API change.
- `_reset_state` now clears `_warned_providers` too. Previously the
  once-per-provider fail-open warning stayed suppressed for the whole process
  even across `setting_changed` / `override_settings` reconfiguration — a config
  change now re-warns. Logging only.

## [0.4.0] - 2026-07-05

### Added — flow i18n: keys instead of literals (flow-system.md §2, first-instance)

Flow texts are now i18n keys; the in-code literal stays the canonical
English source text and the render fallback, so **existing literal-only
flows keep working unchanged** (the keys are derived implicitly).

- `Flow` carries `title_key`/`description_key` (implicit
  `flow.<id>.title` / `flow.<id>.description`; explicit kwargs override);
  every step carries `note_key` (implicit `flow.<id>.step.<order>.note`;
  `note_key=` kwarg on `@flow_step` and `Flow.action/.function/.task/
  .human` overrides). `_stapel_flows` memberships include `note_key`.
- `flows.json` (`export_json`) now includes `title_key`,
  `description_key` and per-step `note_key` alongside the literals —
  the artifact is language-agnostic: keys + structure + API bindings are
  one contract, language lives on the presentation layer. Additive for
  existing consumers.
- New `stapel_core.flows.i18n` — the resolution engine
  (`resolve_flow_texts(flows, language, ...)`), chain:
  1. committed per-app catalogs `<app>/translations/flows.<lang>.json`
     (merge over INSTALLED_APPS, later apps win);
  2. `translate.resolve` comm Function (best-effort, host DB values, only
     keys the catalogs don't cover);
  3. `STAPEL_FLOWS["DOC_TRANSLATOR"]` dotted-path seam (opt-in `llm=True`)
     — default `CommDocTranslator` calls `llm.translate` by comm name
     (core stays L0-clean); guarded by a content-hash cache
     (`DocTranslationCache`, committed file): regeneration without source
     changes = zero LLM calls and zero diff (byte-stable, like
     `dump_translations`);
  4. the source literal — rendering never breaks.
  `STAPEL_FLOWS["DOC_SOURCE_LANGUAGE"]` (default `"en"`) declares the
  literal language. Public exports: `resolve_flow_texts`,
  `flow_source_texts`, `load_app_catalogs`.
- `generate_flow_docs` gained `--lang X`, `--llm`, `--llm-cache FILE`:
  markdown is rendered with resolved texts; `flows.json` stays
  language-agnostic. (`render_flow_markdown` / `render_index_markdown`
  accept an optional `texts` mapping.)
- `check_flows`: new error when several steps of one flow share an i18n
  note key (colliding implicit keys — same `order` twice — would silently
  share one catalog entry).

Reference migration: the three stapel-auth flows (en literals + en/ru
catalogs) — the pattern every module copies. Full bilingual doc trees,
README links and the release gate are flow-system.md §4 (next step).

## [0.3.3] - 2026-07-05

### Added — outbox atomicity as a seam (docs/module-extension-gaps.md §"Systemic pattern")

Two module repos independently broke the outbox guarantee ("the event
leaves iff the surrounding transaction commits") the same two ways
(categories C1: swallowed emit failure; listings L2: save and emit in
separate transactions). This release turns the discipline into mechanism:

- `stapel_core.comm.mutate_and_emit(using=None, savepoint=True)` — context
  manager for the canonical mutation+emit pattern: everything in the block
  (ORM writes and outbox rows) commits or rolls back as one unit. Yields an
  emit callable with the exact `emit()` signature (0..N calls; refuses to
  run after the block exits); plain `emit()` / `emit_*` helpers inside the
  block get the same protection, so `with mutate_and_emit():` without `as`
  is a valid form. Root lazy export `stapel_core.mutate_and_emit`.
- Runtime guards in `emit()` (outbox mode):
  - emit *outside* `transaction.atomic()` now warns by default (the outbox
    row would commit detached from the mutation; also fires for emit inside
    `on_commit` callbacks). New `STAPEL_COMM["EMIT_OUTSIDE_ATOMIC"]`:
    `"warn"` (default) | `"error"` (raises new `EmitOutsideAtomicError`) |
    `"allow"`. Set `"error"` in module test settings to make it a gate.
  - a failed emit inside an atomic block marks the transaction
    rollback-only before propagating — even a caller that swallows the
    exception (the C1 anti-pattern) cannot commit the mutation without its
    event.
- `stapel_core.lint.emit_check` — AST-based CI gate
  (`python -m stapel_core.lint.emit_check [paths]`, also runnable as a
  standalone file): EMIT001 emit in `except` handler, EMIT002 emit
  swallowed by broad except (C1), EMIT003 mutation+emit in one function
  without a shared atomic construct (L2), EMIT004 emit in an `on_commit`
  lambda. Suppression: `# emit-check: ok — <reason>`. Purely lexical by
  design — see the module docstring for limitations; the runtime guards
  cover what the static pass cannot. Wired into this repo's pre-commit /
  pre-push hooks and CI.

### Fixed

- The emit-check gate flagged five instances of the L2 bug class in core
  itself; all now go through `mutate_and_emit()`:
  - `comm.tasks.start()` — task record and `task.requested` event were in
    separate transactions when the caller held no atomic block (a crash
    between them left a PENDING task that was never announced);
  - `comm.tasks.execute()` — DONE state + `task.completed` event;
  - `comm.tasks` retry path (new `_requeue()` helper) — PENDING reset +
    re-announce, previously emitted inside the except handler;
  - `comm.tasks._park()` — FAILED state + `task.failed` event (signature
    change: internal helper, no longer takes `emit`);
  - `manage.py sweep_tasks` — per-record FAILED state + `task.failed`.

## [0.3.2] - 2026-07-05

### Added
- `stapel_core.netintel` — IP intelligence seam (docs/geo-network-trust.md
  §0): `classify_ip(ip) -> IpProfile{kind, asn, asn_org, country,
  confidence}`, `country_of(ip)`, `client_ip(request)`. Provider is a
  dotted-path replace seam (`STAPEL_NETINTEL["PROVIDER"]`, default
  `NullProvider` — always `unknown`); built-ins: `MaxMindProvider` (offline
  GeoLite2/GeoIP2 mmdb, new optional extra `stapel-core[netintel-maxmind]`)
  and `HttpJsonProvider` (generic ipinfo/IPQS-style HTTP lookup with a
  response-mapper seam). Results cached in the Django cache
  (`CACHE_ALIAS`/`CACHE_TTL`, key prefix `stapel-netintel:`); fail-open —
  provider errors log once per provider class and return `unknown`, never
  5xx. W-level system checks on the provider path. Root lazy exports:
  `classify_ip`, `country_of`, `IpProfile`.
- Tiered captcha challenge policy (docs/geo-network-trust.md §2):
  `stapel_core.captcha.policy` with ordered levels `none < invisible <
  interactive < interactive+ratelimit < block`, `ChallengePolicy` ABC and
  the default `MatrixChallengePolicy` (netintel ip-kind →
  `STAPEL_CAPTCHA["CHALLENGE_MATRIX"]` merged over builtin defaults →
  `ACTION_OVERRIDES` `{action: {kind: level} | "+1"}`). Policy swappable via
  `STAPEL_CAPTCHA["CHALLENGE_POLICY"]` (dotted path).
- `@captcha_protected(action=...)` view decorator (`django/captcha.py`):
  `none` passes, `block` → 403 with new registered key
  `error.403.network_blocked`, other levels verify the captcha token; the
  challenge level is passed to backends that opt into an optional `level`
  keyword on `verify()` (legacy backends unchanged). Sets
  `request.stapel_challenge_level` for rate-limit middleware (captcha does
  not rate-limit) and logs every decision at INFO
  (`ip_kind, action, level, allowed`).
- `STAPEL_CAPTCHA` settings namespace (`captcha/conf.py`) with legacy
  fallback: flat `CAPTCHA_BACKEND` / `CAPTCHA_SECRET` keep working;
  `error.400.captcha_invalid` / `error.400.captcha_required` are now
  registered error keys.

### Compatibility
- No behavior change without configuration: with the default `NullProvider`
  every request classifies as `unknown` → challenge level `invisible`, which
  reproduces the historical binary captcha exactly (pass when no secret is
  configured, verify the token when a backend is configured). `CaptchaMixin`
  and existing `CaptchaVerifier` subclasses are untouched.

## 0.3.1 — 2026-07-04
### Added
- `notifications/schemas/emits/notification.requested.json` — the
  `request_notification` payload is now a declared contract, including the
  optional `content_html` / `content_text` raw-content escape hatch.
  Validation is split across the seam (documented in the schema): core
  validates payload shape at the edge, the notifications module validates
  type-registry membership in its consumer and `check_notifications` lint.
- `request_notification(..., content_html=, content_text=)` — raw body
  threaded through the event payload for ad-hoc notifications without a
  registered type/template. The function now raises `ValueError` early on
  a malformed request (empty `notification_type`, non-string content).

### Deprecated
- `kafka.topics.TOPIC_TRANSLATIONS_CHANGED` and
  `kafka.events.EventType.TRANSLATIONS_CHANGED` — the
  translate→notifications sync moved to the comm Action
  `translations.changed` (thin invalidation) + the `translate.resolve`
  Function (pull). No stapel module uses the legacy Kafka contract anymore;
  the constants stay for deployments that pin it.


## 0.3.0 — 2026-07-03

### Added
- `stapel_core.verification` — step-up verification framework:
  `@requires_verification(scope, factors, max_age)`, structured 403
  challenge envelope, server-side grants per user+scope (or stateless
  X-Verification-Token), `STAPEL_VERIFICATION` policy overrides, factor
  registry, OpenAPI annotation.
- `bus/backends/routing.py` — per-topic transport routing behind the
  BusBackend facade (e.g. some topics to NATS, others to Kafka/memory).

### Changed
- comm task dispatch and action/config refinements.


## 0.2.2 — 2026-07-02

### Fixed
- Flows/verification OpenAPI postprocessing hook resolves ViewSet action
  handlers (`x-stapel-flows` / `x-stapel-verification` now annotate
  @action endpoints, not only plain http-verb handlers).

All notable changes to stapel-core. Versioning: semver; 0.x may break
minor-to-minor, breaking changes are always listed here.

## [0.2.1] - 2026-07-02

### Fixed
- Declare `django-cors-headers` as a dependency — COMMON_INSTALLED_APPS /
  COMMON_MIDDLEWARE require it, but pip installs of the wheel did not pull
  it in (worked only in vendored checkouts whose requirements listed it
  explicitly).

## [0.2.0] - 2026-07-02

### Added
- comm layer: Action (`emit`/`on_action`) with transactional outbox,
  Function (`call`/`@function`) with in-process / NATS request-reply /
  HTTP / dotted-path transports, Task (`start`/`status`/`@task_handler`)
  for async named operations with persistent state, retries, deadlines
  and completion events.
- NATS JetStream bus backend (`STAPEL_BUS_BACKEND=nats`) with DLQ,
  publish dedup (`Nats-Msg-Id`) and durable pull consumers.
- `stapel_core.conf.AppSettings` — per-package settings namespaces with
  dotted-path import strings.
- `stapel_core.signals` — business-milestone Django signals.
- `AbstractStapelUser` — subclass to customize the user model without
  forking; feature modules reference `settings.AUTH_USER_MODEL`.
- Schema autoload: JSON Schemas from app `schemas/` dirs are registered
  with the comm registries (enforced when `VALIDATE_SCHEMAS` is on).
- `manage.py serve_functions`, `dispatch_outbox`, `sweep_tasks`.

### Changed
- `STAPEL_HOST` replaces `IRON_HOST` (legacy env still honored).
- Auth-service prefix is configurable: `STAPEL_AUTH_SERVICE_PREFIX`
  (admin login redirect, JWKS discovery).
- `STAPEL_SERVICES` admin catalog is overridable via Django setting.
- CSRF: `/api/` requests are exempt only for header-token/service-key
  clients; JWT-cookie browser sessions require the CSRF token or
  `X-Requested-With: XMLHttpRequest`.
- Token blacklist fails CLOSED when the cache is unavailable
  (`STAPEL_BLACKLIST_FAIL_OPEN=True` restores the old behavior).
- Kafka consumer: poison messages go to the DLQ instead of wedging the
  partition; offsets commit only after handler/DLQ success.
- HS256 JWT refuses to start outside DEBUG with a missing/default secret.
- Django floor raised to 5.1.

### Fixed
- Timing-safe service API key comparison.
- `OAuthUserData.email_verified` for safe merge-by-email.
