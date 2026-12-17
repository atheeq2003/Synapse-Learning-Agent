# ADR 0011: Hosted deployment and Docker Compose self-hosting

- **Status:** Accepted
- **Date:** 2026-11-29
- **Amended:** 2026-12-02 (hosting moved to one AWS machine; the first version named Vercel, Railway and Neon)

## Context

There is one hosted instance (the live demo) and any number of self-hosted instances started with
`docker compose up`. Hosting must be cheap and simple, and self-hosted instances must not phone home.

## Decision

- **Hosted:** one AWS EC2 machine runs the same compose stack as self-hosting (Caddy, web, API,
  workers, Beat, Postgres 18 with pgvector, Redis). A CI job deploys it over SSH after every green
  run on `main`: backup, `docker compose up --build -d --wait`, then a check that `/readyz` reports
  the new commit. Backups go to an S3 bucket; an AWS budget alert guards cost.
  - Telemetry: Sentry, Langfuse (Cloud or the compose profile) and Grafana (the observability profile).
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

- The hosted stack costs one small machine, and hosted and self-hosted run the same compose file, so
  the upgrade path is tested once.
- One machine is one failure domain: a restore from backup is the recovery path, and there is no
  second instance during a deploy.
- The optional Langfuse profile is heavy (ClickHouse and object storage), so it is off by default.

## Alternatives considered

- **Kubernetes or Helm:** out of scope for a single-learner product.
- **Vercel, Railway and Neon (the first plan):** managed and easy to scale, but three accounts, three
  bills and a deploy path that self-hosters do not run.
- **Kubernetes:** see above.
