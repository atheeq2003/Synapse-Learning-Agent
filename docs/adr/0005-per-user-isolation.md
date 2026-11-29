# ADR 0005: Per-user isolation with scoped repositories and row-level security

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

A learning memory belongs to one person, and one missing `WHERE user_id = ...` would leak it. Some
jobs (reminders, sweepers, deletion) still have to work across users.

## Decision

- Every user-owned table has `user_id NOT NULL` (or `owner_user_id` for private content).
- Repositories add the user filter themselves, from the unit of work.
- Postgres row-level security is on for every user-owned table. Each transaction runs
  `SET LOCAL app.user_id`; when it is not set, policies return no rows.
- Database roles:
  - `synapse_app`: user data, no `BYPASSRLS`.
  - `synapse_sched`: reads id-only views to find work.
  - `synapse_maint`: deletion, reset, export and merge.
  - `synapse_migrate`: schema changes.
- A request for another user's data returns 404.
- CI runs a two-user test on every endpoint, and checks that every user table has RLS and a policy.

## Consequences

- Isolation holds even when application code forgets a filter.
- Each job works on one user per transaction.
- Role setup is part of the install, and the compose smoke test covers it.

## Alternatives considered

- **Application filters only:** a single bug would leak data.
- **A schema or database per user:** heavy to migrate and to run.
