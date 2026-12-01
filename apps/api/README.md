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
routes, only sign-out needs a session.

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
