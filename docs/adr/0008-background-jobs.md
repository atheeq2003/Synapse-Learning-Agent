# ADR 0008: Celery + Redis, with the database row as the job's truth

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

Memory extraction, map builds, pending grades, question bank fills, reminders, exports and
deletions run in the background. They must be safe to run twice, retry with backoff, and never
send a reminder twice.

## Decision

- Celery 5 with a Redis broker and exactly one Beat scheduler.
- Each durable job has a database row with a status, a unique idempotency key and the trace
  context of the request that created it.
- The message is sent only after the transaction commits, and it carries only the row id.
- The task checks the row, does its work, and marks the row done in the same transaction.
- Beat sweepers re-enqueue rows stuck in `pending`. They skip demo users and users being deleted.
- Agent runs (ADR 0013) are jobs on their own `agent` queue; the `agent_runs` row is the truth, a lost worker's run ends `error`, and a failed run is never retried automatically because it costs money.
- Queues: `map` (with its own worker) and `default`. Tasks are thin wrappers around async handlers.

## Consequences

- A sweeper recovers a lost message, and a repeated message does nothing.
- Every deploy needs Redis, which also holds the streams and rate limits.
- Celery tasks are synchronous, so each worker process runs one event loop for async code.

## Alternatives considered

- **Procrastinate (a Postgres queue):** no Redis and enqueue inside the transaction, but a smaller project.
- **Dramatiq or arq:** simpler or more async, but less proven for this mix of jobs.
