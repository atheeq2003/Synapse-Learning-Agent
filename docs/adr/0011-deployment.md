# ADR 0011: Hosted deployment and Docker Compose self-hosting

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

There is one hosted instance (the live demo) and any number of self-hosted instances started with
`docker compose up`. Hosting must be cheap and simple, and self-hosted instances must not phone home.

## Decision

- **Hosted:**
  - Vercel: the web app.
  - Railway: the API (2 instances), a map worker, a default worker, one Beat process and Redis.
  - Neon: Postgres 18 with pgvector, with point-in-time history of 30 days or less.
  - Telemetry: Sentry, Langfuse Cloud and Grafana Cloud.
  - Email: Resend.
- **Self-host:** a compose file runs:
  - Caddy, serving one origin: `/` goes to the web app and `/api` to the API.
  - The web app, the API, a worker and Beat.
  - A `migrate` step that runs before the API and workers start.
  - Postgres with pgvector, and Redis.
  - Optional profiles add `grafana/otel-lgtm` and a self-hosted Langfuse.
- One `INSTANCE_MODE` setting (`hosted` or `self_host`) turns budgets, the demo, BYO keys and email
  on or off. The web app reads these flags from `GET /v1/instance`.
- Migrations run once per deploy, before the new code starts. Each schema change adds new columns
  or tables first and removes old ones only in a later release, so old and new code can both run
  during a deploy.
- Jobs that run as the migrate role (`alembic`, `synapse maint`) read only `MIGRATE_DATABASE_URL`
  from the environment, outside the app's `Settings`. A CI job that holds this one secret then
  needs none of the app's secrets (session keys, API keys, the app role's URL).
- Releases publish versioned images, a changelog, an SBOM and the eval report.
- A CI job runs the compose stack with outbound network blocked, to prove nothing phones home.

## Consequences

- The hosted stack fits free and low-cost tiers, and self-hosters run one compose file.
- The optional Langfuse profile is heavy (ClickHouse and object storage), so it is off by default.

## Alternatives considered

- **Kubernetes or Helm:** out of scope for a single-learner product.
- **One host for everything:** cheaper, but no preview environments and no edge network for the web app.
