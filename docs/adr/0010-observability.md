# ADR 0010: Observability with structlog, OpenTelemetry, Sentry and Langfuse

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

A single user action, such as starting a map, must be traceable from the browser through the API
and workers to the database and the LLM, with no personal data. The SLOs must be visible on a
dashboard.

## Decision

- **Logs:** structlog JSON with `request_id`, `trace_id`, `span_id` and `user_ref`. A redaction
  step removes secret keys and email-like text.
- **Traces:** the browser SDK sends `traceparent`. OpenTelemetry instruments FastAPI, SQLAlchemy,
  Redis, httpx and Celery. Job rows and stream entries carry the trace context.
- **Errors:** Sentry for the web app and the API, tagged with the release and trace id. Request
  bodies, cookies and user data are not collected. OpenTelemetry owns backend tracing; the Python
  Sentry SDK reports errors only.
- **LLM:** Langfuse traces each call with its prompt version, model, tokens, cost and `user_ref`.
- **Metrics and SLOs:** metric names are fixed. A Grafana dashboard JSON in the repo shows each SLO
  with its error budget.
- **Health:** `/livez`, and `/readyz` (database, Redis, settings, schema, embedding model).
- **Where data goes:** only to configured OTLP endpoints. Hosted uses Grafana Cloud; self-hosted
  can add an optional `grafana/otel-lgtm` container.

## Consequences

- One trace id ties the browser, API, job, database and LLM spans together.
- Self-hosted instances send nothing until the operator configures an endpoint.

## Alternatives considered

- **Sentry for everything:** simpler, but weaker for metrics and SLO dashboards.
- **A vendor agent per service:** harder to self-host and to keep free of personal data.
