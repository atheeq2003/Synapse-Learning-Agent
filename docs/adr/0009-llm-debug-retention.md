# ADR 0009: LLM debug text kept 30 days on hosted, off on self-host

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

Prompt and response text helps debug LLM behaviour, but it contains learner messages. Logs, metrics
and error reports must never hold it.

## Decision

- Only Langfuse may store prompt and response text.
- **Hosted:** text is kept for 30 days. A nightly job deletes older traces through the Langfuse
  API. If the Langfuse plan has built-in retention, it is set to 30 days and the job still checks.
- **Account deletion:** the user's traces are listed by their pseudonymous `user_ref`, deleted,
  and checked again.
- **Self-hosted:** inputs and outputs are masked (metadata only) unless the operator turns them on.
- `user_ref` is an HMAC of the user id. The email never leaves the database.

## Consequences

- On the hosted instance, LLM calls can be debugged for a month; after that only metadata remains.
- Deletion through the Langfuse API is asynchronous and rate-limited, so the job confirms it.

## Alternatives considered

- **Metadata only everywhere:** safest, but LLM problems would be hard to debug during the build.
- **Keeping text indefinitely:** breaks the privacy promise.
