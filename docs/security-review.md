# Security review: sign-in, sessions, isolation, deletion and agent tools

This review reads the code for the paths that protect a learner's account and data before the
v1.0 release: sign-in and sessions, OAuth linking, CSRF, rate limits, row-level security, the unit
of work, bring-your-own keys, export, account deletion, the agent tools and the streams that
carry them. Each finding has a severity, and each is either fixed with a regression test or
accepted with its reason. Every critical and high finding is fixed.

It is a code review plus the automated tests named below. It is not a penetration test, and no
hosted instance was probed. Items that need a running deployment are listed under
[What was not checked](#what-was-not-checked).

## Findings

Severity: **high** means a learner's account or data can be reached by someone who should not reach
it, or a stated guarantee does not hold. **medium** means a guarantee is weaker than documented or a
hardening step is missing. **low** means a small gap with a clear bound.

| # | Severity | Area | Finding | Status | Regression check |
|---|---|---|---|---|---|
| 1 | high | Sessions and streams | A revoked, idle or deleted session kept an open stream. The map, extension, agent run and tutor reply streams authenticated only when they opened, so a session signed out, reset or deleted could keep receiving a learner's data until the work behind the stream ended. | Fixed. Each stream asks the session between reads and ends when the session no longer works. A tutor reply asks at most every five seconds, both when text arrives and while the model is silent. The review found that a silent model kept a reply open after revocation until its next piece, so the reply now waits in bounded steps. | `tests/unit/test_stream_signed_in.py`, `tests/unit/test_agents_stream.py` (live stream ends when the session stops working), `tests/integration/test_tutor_api.py` (a reply stops when the caller is signed out while it streams, and a stalled reply ends when the caller is signed out), `tests/integration/test_security_review.py` (a session stops working when it is signed out) |
| 2 | high | OAuth linking | A provider account linked to an address the provider did not verify survived the owner's password reset. The reset proved the address and revoked sessions, but left the provider link, so the first claimant could sign in again after the owner took the account back. | Fixed. A reset of an unproven address unlinks the provider accounts made on it. Migration `0049` grants the app role `DELETE` on its own `oauth_accounts` rows, which the row policy already limits to the signed-in user. | `tests/integration/test_oauth.py`: `test_a_reset_unlinks_a_provider_account_made_on_an_unproven_address`, `test_a_reset_keeps_the_provider_accounts_of_a_proven_address`, `test_app_role_can_only_read_insert_and_unlink_provider_accounts` |
| 3 | high | Account deletion | Deletion did not stop or wait for an account's agent runs. A running run kept calling the model and writing steps after its rows were removed. A run's event stream and its waiting request text stayed in Redis for up to an hour after deletion. | Fixed. The job asks running runs to stop and ends queued ones (committed before it waits), waits while any run has a live worker lease, and deletes the run streams and request keys before the rows go. | `tests/integration/test_account_deletion.py`: `test_a_running_agent_run_is_asked_to_stop_and_the_job_waits_for_its_worker`, `test_a_running_run_whose_lease_ran_out_does_not_hold_the_deletion`, `test_a_queued_run_ends_and_its_stream_and_request_are_forgotten` |
| 4 | medium | Export | The export left out the agent step rows, and the study plan rows lacked their status, start day and acceptance time. The export must include the run, step and plan rows. | Fixed. `agent_steps` is exported as counts, tokens, cost and tool name (no digests, no text). `agent_runs` carries the run's answer. `study_plans` carries status, daily minutes, start day and acceptance time. The export schema document lists all three. | `tests/integration/test_exports.py`: `test_the_archive_holds_the_runs_steps_and_plans_of_the_learner` |
| 5 | medium | Headers | The web app sends `Referrer-Policy` only. It sends no `X-Frame-Options` or `frame-ancestors`, no `X-Content-Type-Options` and no Content-Security-Policy, so its pages can be framed by another site. | Open, accepted for v1.0 as medium. Deletion needs a typed confirmation, which limits what framing can do. The headers are a follow-up: the fix must be checked against the end-to-end run, to confirm that Next.js and Sentry still load. | none yet |
| 6 | medium | Streams | The number of streams one learner may hold open is not capped. Each stream is limited per open (30 a minute for the map), but nothing caps the streams held at once. | Open, accepted for v1.0 with the per-open limit. A revoked session now ends its streams, which bounds how long they run. The cap is a follow-up. | none yet |
| 7 | low | Deletion and traces | Langfuse ingests traces asynchronously. A trace that arrives after the deletion's last confirmation pass is not re-checked, because the job does not run again once it reports `deleted`. | Accepted. In-flight work (tutor replies and agent runs) is waited for before the traces are checked, so only ingestion lag remains. | none yet |
| 8 | low | Sessions | A session's CSRF value and cookie are host-only. There is no `__Host-` cookie prefix. | Accepted. The API runs on one origin with no shared cookie domain, so the sibling-host case cannot occur. | none needed |

## What was checked and found sound

These checks needed no change. Where a test holds the behaviour, it is named.

**Sessions and sign-in**

- The session token is 256 random bits. Only its SHA-256 is stored (`identity/tokens.py`).
- Sign-in creates a new token each time, so a session cannot be fixed from outside.
- The session cookie is `HttpOnly`, `Secure` by default, `SameSite=Lax`, and host-only. Its browser lifetime is a cap; the server ends the session.
- A session ends at sign-out, after 30 idle days, on a password reset (all sessions) and on an operator reset. An idle session is revoked on its next use.
- A sign-in sent as a form or text post, which a cross-site page can make a browser send, is refused with no session. The API sends no CORS headers to other origins (`tests/integration/test_security_review.py`).

**CSRF**

- Unsafe session routes need the `X-Synapse-CSRF` header. Its value is `SHA-256("csrf:" + token)`, so it is bound to the session and compared in constant time (`http/session.py`). The demo visitor's routes check it too.

**OAuth**

- The state is kept in Redis under its hash for ten minutes and works once (`tests/integration/test_oauth.py`, state tests).
- PKCE is sent with the token request (`test_the_token_request_carries_the_pkce_verifier_and_credentials`).
- A provider sign-up for an address that already has an account is refused, not linked. A link is made only after the owner signs in with their existing method.
- A provider address the provider does not verify leaves the account unconfirmed until the address is proven (matrix tests in `test_oauth.py`).

**Rate limits**

- Every route is limited by a named rule in `config/limits.yaml`; sign-in limits are keyed by the account email's HMAC and by IP (`tests/integration/test_rate_limits.py`). Only the IP's HMAC is stored.

**Row-level security and the unit of work**

- Each request's transaction sets the user with `set_config('app.user_id', ..., true)`, which lasts only for that transaction. The value cannot leak to the next request on a pooled connection.
- Every database role is created `NOBYPASSRLS` (`platform/roles.py`). Each user table has a policy keyed on the user, checked by `test_rls_schema.py`.
- Each endpoint that touches user data is in the two-user isolation test: another user's resource gives 404 (`test_isolation.py`).
- A visitor's transaction is `READ ONLY` in the database, so a write that a route forgot to guard still fails.
- Services never commit. A route, job or command opens one unit of work and passes it down.

**Bring-your-own keys**

- Keys are sealed with AES-256-GCM. The associated data binds each key to its user and provider, so a sealed key cannot be moved to another account.
- The API returns only the provider, the last four characters and the date (`http/v1/llm_keys.py`, `KeyOut`).

**Export**

- The archive holds only the learner's own rows. A download link is signed and lasts five minutes. Each download is audited, and the archive is removed after 24 hours or when the account is deleted (`test_exports.py`).

**Deletion**

- Requesting deletion revokes every session and refuses new jobs for the account (`test_account_deletion.py`).
- Every user table is in the registry, and a test fails when one is missing (`test_every_table_with_an_owner_column_is_in_the_registry`).
- Langfuse traces are erased and confirmed before the rows go, and again after the commit.
- Audit entries are anonymised, not deleted. The tombstone keeps a keyed hash, not the id or the email.

**Agent tools and runs** (see the next section for the full checks)

- The tools are read-only wrappers over other modules' service functions, run in the caller's unit of work, and return ids and names. No tool writes.
- The loop enforces its caps in pure code (`agents/core/loop.py`): steps, tool calls, the same call twice, the deadline, and the run's budget hold.
- A demo account cannot start a run (the start route declares `write` and `llm`, so the demo guard refuses it).

## Agent layer

The review checked each point the agent layer must keep.

- **Each tool is read-only and user-scoped.** The registry in `agents/tools.py` holds only read tools. Each calls one public service function of another module inside the caller's unit of work, so row-level security applies. A tool takes a Pydantic argument model and returns ids and names, capped in size. `tests/integration/test_agent_tools.py` checks each tool with two users and checks that no tool writes a row.
- **A tool result, a memory note or a learner message cannot change the tools, the limits or the route.** Each enters a prompt as quoted data, with `<`, `>` and `&` escaped so a result cannot close its block. The tool list, the route table (`agents/core/route.py`) and the limits (`config/agents.yaml`, read into code) are fixed in code. The offline agent eval set (`evals/agents/tool_safety.json`) checks that a forbidden tool is never offered or run.
- **A run cannot exceed its caps.** The run holds its worst case when it starts, never more than the learner has left this month. Each step is charged to that hold, and the end releases the rest. The loop stops at the first cap reached, and the limit cases in the eval set check each stop reason.
- **Run, step and plan rows are removed by deletion and included in export.** Finding 3 and finding 4 above are the two gaps; both are fixed and tested. Memory reset keeps `agent_runs` and `agent_steps` (so the daily run cap holds) and clears `study_plans`.

## Open review items

- **A revoked session cannot keep an open stream.** Fixed (finding 1). The bound is one read interval for the map and agent streams (15 seconds of quiet, or the next event), and five seconds for a tutor reply, whether text is arriving or the model is silent.
- **Deletion with a stream or a trace in flight leaves nothing behind.** Fixed for streams, runs and replies (finding 3 and the wait for live leases). The residual is trace ingestion lag (finding 7).

## What was not checked

- Sentry scrubbing of exception values, and Langfuse masking on self-hosted instances. Both are covered by existing tests and design notes, not re-verified in this review.
- Security headers on the hosted site (finding 5), and the cap on open streams (finding 6).
- Live model behaviour: the agent prompts and the routing set are tested on recorded answers only, until a run with a model key records a baseline.
- Rate-limit values in production, and the hosted deployment's network settings.
- A penetration test by a third party.

## How this was checked

The regression tests above were run against Postgres and Redis in Testcontainers (Docker), with the
`fixture` model adapter. The integration tests for the changed areas (sign-in, OAuth, deletion,
export, agent schema, tutor replies and this review's checks) passed, as did the unit suite
(`uv run pytest tests/unit`). `ruff`, the format check, `mypy` and the import contracts passed on the
same change. The OpenAPI document was regenerated and matches the committed API client, because no
route or response schema changed.
