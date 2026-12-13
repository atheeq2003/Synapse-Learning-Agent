# Synapse API

FastAPI app and workers. Setup and commands are in the root [README](../../README.md).

## HTTP API

- **Versioned paths.** Every documented route is under `/v1`. The OpenAPI document is served at
  `/v1/openapi.json` and the interactive docs at `/v1/docs`. Only the health probes `/livez` and
  `/readyz` live at the root, outside the document.
- **One error shape.** Every error response is RFC 9457 `application/problem+json`:

  | Field | Meaning |
  |-------|---------|
  | `type` | `urn:synapse:problem:<code>` |
  | `title` | The HTTP status phrase, for example `Not Found` |
  | `status` | The HTTP status code |
  | `detail` | A fixed, safe sentence; never exception text or user input |
  | `request_id` | The same id as the `X-Request-ID` response header |
  | `code` | Stable snake_case code to branch on, for example `not_found`, `validation_failed`, `internal_error` |
  | `errors` | Only on `validation_failed`: a list of `{loc, type}` (no messages, no input) |

  Services raise subclasses of `synapse.errors.DomainError` (a `code` and a `detail` each), never
  `HTTPException`. `synapse/http/problems.py` maps each code to its HTTP status, once; a test fails
  for any domain error without a mapping.
- **Effects.** Every route declares what it may do with `openapi_extra=effects(...)` from
  `synapse/http/effects.py`: one or more of `read`, `write`, `llm`. They appear as
  `x-synapse-effects` in the OpenAPI document, and a test fails for any route without them.
- **Instance flags.** `GET /v1/instance` returns the mode, eight feature flags and the sign-in
  providers. Flags follow `INSTANCE_MODE` (all on for `hosted`, all off for `self_host`); set
  `FEATURE_<NAME>=true|false` to override one (see `.env.example`).

### Regenerate the client

`packages/api-client` holds the OpenAPI document and TypeScript types generated from it. After any
route or model change, run from the repository root:

```sh
cd apps/api && uv run synapse openapi --output ../../packages/api-client/openapi.json
cd ../.. && npm run generate -w @synapse/api-client
```

Commit both files. CI regenerates them and fails if they differ from the committed copies.

## Accounts (`/v1/auth`)

Email and password sign-up, address confirmation, password reset, sign-in and sign-out. Of these
routes, only sign-out needs a session. Provider sign-in is in the next section.

| Route | Body | Answer |
|-------|------|--------|
| `POST /v1/auth/sign-up` | `{email, password}` | 202 |
| `POST /v1/auth/confirm-email` | `{token}` | 204 |
| `POST /v1/auth/confirm-email/resend` | `{email}` | 202 |
| `POST /v1/auth/password-reset` | `{email}` | 202 |
| `POST /v1/auth/password-reset/confirm` | `{token, new_password}` | 204 |
| `POST /v1/auth/sign-in` | `{email, password}` | 200 `Me`, sets the session cookies |
| `POST /v1/auth/sign-out` | none (session + CSRF header) | 204, clears the cookies |

- **Never says whether an address has an account.** Sign-up, resend and reset requests always
  answer 202. Signing up with a taken address sends that address a "you already have an account"
  email instead.
- **Passwords** are 12 to 128 characters with no other rules, stored as argon2id hashes. Emails are
  trimmed and lower-cased.
- **Links** go to `{WEB_BASE_URL}/confirm?token=…` (valid 24 hours) and
  `{WEB_BASE_URL}/reset-password?token=…` (valid 1 hour). Each works once, and a new link replaces
  the older ones. The database keeps only each token's SHA-256. A completed reset also confirms
  the address.
- **Token errors** are 400 problems: `token_invalid`, `token_expired` or `token_used`. A route that
  needs a confirmed address answers 403 `email_not_confirmed`.
- **Email settings.** With `FEATURE_EMAIL` on (the default when hosted), the API sends mail through
  [Resend](https://resend.com) and will not start without `WEB_BASE_URL`, `RESEND_API_KEY` and
  `EMAIL_FROM`. With it off, no links are made or sent and new accounts are confirmed at sign-up,
  so turning email on later locks no one out. Without email there is also no way to reset a
  forgotten password: `POST /v1/auth/password-reset` still answers 202 but sends nothing. Mail
  goes out after the response; a failed send is logged (`email_send_failed`) and reported to
  Sentry, and the answer stays the same.

## Sign in with GitHub or Google (`/v1/auth/oauth/{provider}`)

A provider is on when both its client id and secret are set (`GITHUB_CLIENT_ID`,
`GITHUB_CLIENT_SECRET`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`), and `API_BASE_URL` is set;
`GET /v1/instance` lists the providers that are on. Register this callback with the provider:
`{API_BASE_URL}/v1/auth/oauth/{provider}/callback`. An off or unknown provider answers 404.

| Route | What it does |
|-------|--------------|
| `GET /v1/auth/oauth/{provider}/start` | 302 to the provider; sets the `synapse_oauth_state` cookie |
| `GET /v1/auth/oauth/{provider}/callback?code&state` | 303 to `WEB_BASE_URL` (or `/`) on success |

- **Flow.** The browser itself visits both routes. `start` uses PKCE (S256) and keeps the flow in
  Redis for 10 minutes under the SHA-256 of a random `state`; `callback` accepts that state once,
  and only from the browser that holds the matching cookie. Anything else (denied, replayed, wrong
  provider, a refused code, no usable email) is 400 `oauth_failed`, with no provider text.
- **New account.** A provider-verified email creates a confirmed account, an `oauth_accounts` row
  and a session (the same two cookies as sign-in). An unverified one is created unconfirmed and
  follows the password sign-up path: a confirmation link when the instance sends email, confirmed
  at once when it does not. GitHub's primary verified address is preferred.
- **An email that already has an account** is never linked on the provider's word: the callback
  answers 409 `oauth_email_in_use` and writes nothing. The person signs in with their existing
  method and, while signed in, runs `start` again: with a working session cookie the flow is a
  *link* for that user, and the callback adds the row (no new session). A provider account linked
  to someone else, or a second account of the same provider, is 409 `oauth_account_in_use`. After
  linking, the provider signs that account in.
- **No password.** An account made through a provider has `password_hash` NULL: password sign-in
  answers the usual 401 `invalid_credentials`, and a password reset can set one.
- **Privacy.** Provider access tokens are used for the profile read and dropped. Logs carry
  `oauth_started`, `oauth_signed_up`, `oauth_signed_in`, `oauth_linked`, `oauth_email_in_use` and
  `oauth_failed` with the provider name, never an address, code, state or token.

## Sessions and cookies

- **Sign-in** answers 200 with `Me` and sets two cookies, both `Secure; SameSite=Lax; Path=/`:
  `synapse_session` (HttpOnly) holds a random 256-bit token, and `synapse_csrf` (readable by the
  web app) holds a value derived from it. The database keeps only the token's SHA-256. A wrong
  password and an unknown address get the same 401 `invalid_credentials`. Unconfirmed accounts may
  sign in; `Me.email_confirmed` tells the web app, and routes that need a confirmed address answer
  403 `email_not_confirmed`.
- **`GET /v1/me`** needs a session and answers 200 `Me` = `{id, email, email_confirmed,
  created_at}` for the signed-in account.
- **Every authenticated call** looks the session up. No cookie, an unknown token, or a revoked or
  idle session all answer the same 401 `not_authenticated`. A session ends after 30 days without
  use; each use keeps it going (recorded at most every 5 minutes). The cookies' `Max-Age` is the
  browsers' 400-day cap: the server decides when a session ends.
- **CSRF.** `POST`, `PUT`, `PATCH` and `DELETE` calls with a session must send the `synapse_csrf`
  cookie's value in the `X-Synapse-CSRF` header, or get 403 `csrf_failed`. Routes used before
  sign-in (sign-up, sign-in, confirmation, reset) need no header.
- **Ending sessions.** Sign-out revokes that session and clears both cookies. A completed password
  reset revokes every session of the account.
- **Cookie settings.** `COOKIE_DOMAIN` (unset: host-only cookies) shares the cookies with
  subdomains. `COOKIE_SECURE=false` is only for a local setup over plain HTTP; browsers drop
  `Secure` cookies there.

## Audit log and rate limits

- **Audit log.** `audit_events` records sign-in success and failure, session created and revoked,
  password changed, and OAuth linked: time, event type, actor (a user id, or null when the attempt
  names no account), result and a keyed hash of the client IP. Never an email, a raw IP or text.
  `audit.service.record` is the only writer; event types are the enum in `audit/core/events.py`.
  The app role has `SELECT` and `INSERT` only, so Postgres refuses `UPDATE`, `DELETE` and
  `TRUNCATE`; a user sees only their own rows. Success rows commit with the change; a refused
  sign-in is written in a transaction of its own.
- **Rate limits.** Sign-in, sign-up, password reset and confirmation resend are limited per client
  IP and, where the body has an email, per address. The two token routes (confirm email, confirm
  password reset) and the OAuth start and callback are limited per IP only, which also bounds how
  fast refused callbacks can add audit rows (`config/limits.yaml`, one rule per route and
  subject; a mistake stops startup naming it). Over the limit: 429 `rate_limited` with
  `Retry-After` in seconds. Redis holds a sliding window per subject under
  `syn:rl:<route>:<ip|account>:<hash>`; only keyed hashes are used. If Redis cannot be reached the
  request goes through and `rate_limit_unavailable` is logged.
- **Client IP.** `TRUSTED_PROXY_HOPS` says how many proxies sit in front of the API (Railway: 1).
  The client is the entry that many places from the right of `X-Forwarded-For`; with 0 the header
  is ignored. `LIMITS_FILE` swaps in another limits file (the tests use one).

## Isolation between users

- **Every route is classified.** `tests/integration/isolation.py` lists each served route as
  `Owned` (one user's resource by id), `OwnOnly` (the caller's own data, no id), `PreAuth` (works
  before sign-in, with a secret or the account's password) or `NoUserData`. A test fails and names
  any route missing from the list, so a new route needs an entry; an `Owned` entry brings a
  factory that creates the first user's resource through the API and returns its path params.
  The module docstring lists each kind's fields (expected `status`, request `body`, `reason`).
  Run these tests with `uv run pytest -m integration tests/integration/test_isolation.py`.
- **What the harness checks.** It signs in users A and B and calls each route as B: an `Owned`
  route given A's ids must answer 404 `not_found` (never 403 or 200), no response holds A's id or
  email, and A's rows in every user table are the same after the call as before.
- **User-owned tables.** A table with `user_id` or `owner_user_id` needs that column `NOT NULL`,
  row-level security on, a policy `USING (<owner column> = app_current_user_id())`, and no other
  permissive policy for the app role that lets other rows through (in `USING` or `WITH CHECK`).
  A schema test fails and names any table that misses one.

## Background jobs and the map build worker

Celery 5 on the Redis broker. A job is a database row (status, unique idempotency key, the
`traceparent` and `request_id` of the request that made it); the message carries only the row id
and is sent after the row's transaction committed. Workers acknowledge late, retry infrastructure
errors with exponential backoff, and do nothing for a row that is done or held by a live lease.

```sh
uv run celery -A synapse.worker.app worker -Q map -c 1 -l info      # base-map builds
uv run celery -A synapse.worker.app worker -Q default -l info       # everything else
uv run celery -A synapse.worker.app beat -l info                    # exactly one Beat
```

- **Roles.** Workers need `CONTENT_DATABASE_URL` (shared graph writes) and `SCHED_DATABASE_URL`
  (sweepers, role `synapse_sched`, which reads only the id-only `pending_jobs` view). The
  account-deletion job also needs `MAINT_DATABASE_URL` (role `synapse_maint`).
- **A map build** (`graph.service.request_map_build`, then the `synapse.map.build` task): one
  `running` build per topic concept; later requesters attach to it. The worker renews its lease
  every 10 s, sends each accepted node and edge to the Redis Stream `syn:mapbuild:{build_id}`
  (`map.node`, `map.edge`, `map.progress`, then `map.done` or `map.failed`, each with `v: 1`), and
  commits the base map in one transaction only while its lease is still its own. It stops at
  `MAP_MAX_DEPTH` or `MAP_MAX_NODES`, and a build still running after `MAP_BUILD_TIMEOUT_SECONDS`
  fails. A passing database or Redis error hands the row back so the task's retry takes it, and a
  redelivered message takes over a build whose lease ran out. Beat runs `synapse.sweep` every 30 s, which fails builds
  whose lease expired.
- **After a commit**, `MapBuilder.on_commit(hook)` lets later features react to a new base map.
- **More depth** (`graph.extensions.request`, `POST /v1/topics/{id}/extensions`, then the
  `synapse.map.extend` task): one running or done extension per learner, map and concept. The
  request carries a concept id and a depth (at most `MAP_EXTEND_MAX_DEPTH`, which is 2 by default;
  at most `MAP_EXTEND_MAX_NODES` new concepts). The worker asks the `large` role level by level,
  keeps what `graph.core.extend` accepts (no loops, no repeats, no edge between two concepts already
  on the map), and streams it to `syn:mapextend:{id}`. A shared result (the instance key) writes its
  concepts and edges to the shared graph; a learner-key result writes only the learner's own rows.
  The model call is charged to the learner's budget, or to their own key.
  The worker registers one: a `question_fills` row for each concept of the map that has none, then
  a `synapse.questions.fill` message on the `default` queue.
- **A question fill** (`learning.questionfill`): generates questions with the `large` role as
  `draft` shared rows, checks each multiple-choice key with a separate `small`-role prompt, and
  sets `checked` or `rejected`. Only `checked` questions are served. Serving a question
  (`learning.service.serve_questions`) asks for another fill when fewer than 3 checked questions
  remain; a running fill, or one that began in the last hour, means no new row.

## Streaming the map

`GET /v1/topics/{topic_id}/map/stream` is server-sent events for the signed-in owner of the
`user_topics` row (another user's topic is a 404; a topic still waiting for a meaning is a 409
`topic_not_resolved`). `POST /v1/topics` and `POST /v1/topics/{id}/sense` start the build when the
resolved concept has no base map (`map_status`: `cached`, `started` or `attached`) and send the
job message once the request's transaction has committed.

- **Frames.** The first bytes are a comment, then `: ping` after every 15 s of silence. A live
  build is read from its Redis Stream from `0-0` or after `Last-Event-ID`; the entry id is the SSE
  `id`, so a reconnect gets nothing twice. A map already in Postgres is sent as a snapshot with no
  `id`, with no worker and no model call.
- **Expired or lost.** When the build's stream is gone the client gets `map.reset` and then a
  snapshot. On every quiet tick the stream also reads the build row, so a `map.done` or
  `map.failed` that never reached Redis still ends it (`map.failed` code `not_started` when no
  build exists).
- **Events** (`map.node`, `map.edge`, `map.progress`, `map.path`, `map.reset`, `map.done`,
  `map.failed`, each with `v: 1`) are components in the OpenAPI document and the generated client;
  `MapStreamEvent` is their union. Nothing emits `map.path` yet.
- **Metric.** `synapse.map.first_node.duration` (seconds) runs from the API receiving the stream
  request to the first `map.node` written, queue wait included.

## Deleting an account

`POST /v1/me/deletion` (body `{"confirm": "delete"}`) sets `users.status = deleting`, revokes every
session and queues the `synapse.account.delete` task. Signing in to a deleting account answers 409
`account_deleting` and creates nothing. The job (`memory.service.run_deletion`, role
`synapse_maint`, one user at a time through `maint_tx(user_id)`) waits until the user's running
tutor replies have ended, erases the user's Langfuse traces by `user_ref` and queries again to
confirm none remain, then in one transaction deletes the rows of every table in `memory.registry`
in its delete order, anonymises the user's audit entries and records a tombstone (the keyed hash
of the user id, never the id). It is idempotent, and it retries with backoff; Beat sends the
message again for an account still `deleting` 15 minutes after the request.

A new table with `user_id` or `owner_user_id` needs an entry in `synapse/memory/core/registry.py`
(delete order before the tables it points at) and `GRANT SELECT, DELETE` to `synapse_maint` in its
migration; `tests/integration/test_account_deletion.py` fails otherwise. To delete accounts again
after restoring a backup, `synapse maint reapply-deletions --tombstones FILE` deletes again every
restored account whose `user_ref` is on the list or in the restored `deletion_tombstones`. The
restore script (`infra/compose/restore.sh`) runs it; see [self-hosting](../../docs/self-hosting.md).
