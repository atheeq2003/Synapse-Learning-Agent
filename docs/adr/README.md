# Architecture Decision Records

Short records of the main architecture decisions for Synapse, with the reasons behind them.
Each record has the same parts: context, decision, consequences, alternatives considered.

| ADR | Decision | Status |
| --- | --- | --- |
| [0001](0001-modular-monolith.md) | Modular monolith with a functional core | Accepted |
| [0002](0002-code-decides-mastery.md) | The LLM generates, code decides; one writer for mastery | Accepted |
| [0003](0003-auth-sessions.md) | Own auth in the API with server-side sessions | Accepted |
| [0004](0004-embeddings-pgvector.md) | Local embedding model, stored in pgvector | Accepted |
| [0005](0005-per-user-isolation.md) | Per-user isolation: scoped repositories plus row-level security | Accepted |
| [0006](0006-llm-gateway.md) | One LLM gateway with provider adapters | Accepted |
| [0007](0007-streaming.md) | Streaming with SSE: map via Redis Streams, chat from the API | Accepted |
| [0008](0008-background-jobs.md) | Celery + Redis, with the database row as the job's truth | Accepted |
| [0009](0009-llm-debug-retention.md) | LLM debug text kept 30 days on hosted, off on self-host | Accepted |
| [0010](0010-observability.md) | Observability: structlog, OpenTelemetry, Sentry, Langfuse | Accepted |
| [0011](0011-deployment.md) | Hosted deployment and Docker Compose self-hosting | Accepted |
| [0012](0012-langgraph-relate-planner.md) | LangGraph for the relate planner only | Accepted |
| [0013](0013-agent-layer.md) | An agent layer: supervisor and three read-only specialists on the gateway | Accepted |
