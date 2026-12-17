# Synapse architecture

This page describes how Synapse is built. The design is fixed; the code is landing release by
release (see the [roadmap](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/README.md#roadmap)). The reasons behind each major choice are in the
[architecture decision records](adr/README.md).

## The core rule

**The language model writes content and grades single answers. Code makes every decision.**

The LLM generates prerequisite maps, explanations, questions and rubric results. Deterministic,
tested code decides everything else: cycle checks, learning-path order, pruning, mastery scores,
concept states (Unknown, Learning, Learned, Fading) and spaced-repetition schedules. No LLM output
schema has a field for a state, a score or a due date. See [ADR 0002](adr/0002-code-decides-mastery.md).

The same rule holds for the agent layer planned for v0.6: agents may choose which read-only tools to
look at, but they only propose. Code validates every proposal and writes all state.
See [ADR 0013](adr/0013-agent-layer.md).

## Shape of the system

The backend is a **modular monolith**: one Python codebase, deployed as an `api` process, `worker`
processes and one `beat` scheduler, plus a `migrate` step that runs before each deploy. The web app
is a separate Next.js app that talks to the API only through a client generated from the OpenAPI
schema.

Each domain module has a **functional core** (pure functions: no I/O, no LLM, no clock, no
randomness) and an **imperative shell** (database, Redis, LLM, HTTP). That keeps the graph and
mastery logic fully unit- and property-testable. See [ADR 0001](adr/0001-modular-monolith.md).

| Layer | Lives in | Responsibility |
| --- | --- | --- |
| Web | `apps/web` | Render and call the API. Never computes state, path or pruning. |
| API edge | `apps/api/synapse/http` | Auth, validation, streaming, transactions. No business rules. |
| Module service | `apps/api/synapse/<module>/service.py` | Data access, jobs and gateways, inside the caller's transaction. |
| Module core | `apps/api/synapse/<module>/core/` | Pure rules: cycles, topological order, pruning, mastery, FSRS, budgets. |
| Platform | `apps/api/synapse/platform/` | LLM gateway, embedder, database, Redis, telemetry, settings. |
| Jobs and CLI | `<module>/jobs.py`, `cli/` | Thin Celery tasks and operator commands that call module services. |

Modules: `identity`, `graph`, `learning`, `tutor`, `memory`, `budget`, `audit` and `platform`, plus
`agents` from v0.6.
A module reads only its own tables; other modules call its service functions. Import rules are
enforced in CI.

```mermaid
flowchart TD
  web["apps/web"] -->|"HTTP /v1 via api-client"| http["http (API edge)"]
  http --> svc["module services"]
  jobs["jobs (Celery) and cli"] --> svc
  svc --> core["module core (pure)"]
  svc --> plat["platform (LLM, embedder, DB, Redis, telemetry)"]
  svc -->|"public service API only"| other["other module services"]
  core -.->|"forbidden"| plat
```

## System view

```mermaid
flowchart LR
  user(["Learner (browser)"])
  subgraph synapse["Synapse instance"]
    web["Web app<br/>Next.js"]
    api["API<br/>FastAPI + SSE"]
    worker["Workers<br/>Celery: map, default, agent"]
    beat["Beat<br/>scheduler"]
    pg[("Postgres 18<br/>+ pgvector")]
    redis[("Redis<br/>broker, streams, rate limits")]
    store[("Object storage<br/>exports")]
  end
  llm["LLM provider<br/>Anthropic / OpenAI-compatible"]
  email["Email"]
  obs["Telemetry<br/>OTLP backend, Sentry, Langfuse"]

  user --> web
  user -->|"/v1 + SSE (cookie)"| api
  web -->|"server render reads"| api
  api --> pg
  api --> redis
  api --> llm
  api --> store
  worker --> pg
  worker --> redis
  worker --> llm
  worker --> email
  worker --> store
  beat --> redis
  api -.-> obs
  worker -.-> obs
  web -.-> obs
```

## Key decisions at a glance

- **Auth:** the API owns users and server-side sessions (hashed tokens in an `HttpOnly` cookie),
  with email and password, GitHub or Google. Revoking a session works on the next request.
  [ADR 0003](adr/0003-auth-sessions.md)
- **Per-user isolation:** every user-owned table has a `user_id`, repositories filter by it, and
  Postgres row-level security backs that up. Another user's data returns 404. CI runs a two-user
  test on every endpoint. [ADR 0005](adr/0005-per-user-isolation.md)
- **One LLM gateway:** every call goes through one gateway that checks budgets, picks the key,
  records cost and traces the prompt version. Providers are adapters (`anthropic`,
  `openai_compatible`, and a `fixture` adapter for tests). [ADR 0006](adr/0006-llm-gateway.md)
- **Embeddings:** a small local model (`bge-small-en-v1.5`) stored in pgvector, so self-hosting
  needs no extra API key. [ADR 0004](adr/0004-embeddings-pgvector.md)
- **Streaming:** Server-Sent Events. Map builds run in a worker and stream through Redis Streams,
  so reconnects resume with no duplicate nodes. [ADR 0007](adr/0007-streaming.md)
- **Background jobs:** Celery and Redis, with a database row as each job's source of truth, so
  jobs are safe to run twice. [ADR 0008](adr/0008-background-jobs.md)
- **LangGraph, for one flow only:** the relate planner, whose steps branch and retry, is a
  LangGraph state graph. Its nodes still call the gateway, and code makes the final call. Every
  other LLM flow is a plain async pipeline. [ADR 0012](adr/0012-langgraph-relate-planner.md)
- **An agent layer (from v0.6):** a supervisor routes a request to a map, tutor or planner agent.
  Each runs a short bounded loop through the gateway's `step` method, with a closed list of
  read-only tools and hard limits on steps, cost and time. Agents propose; code validates and
  writes. No agent framework. [ADR 0013](adr/0013-agent-layer.md)
- **Prompts** are versioned files in git, and every generated artifact records its prompt version
  and model.

## Core data model

Shared content (concepts, edges, base maps, the question bank) holds no user data. Everything
personal is user-owned and protected by row-level security.

```mermaid
erDiagram
  users ||--o{ sessions : has
  users ||--o{ oauth_accounts : links
  users ||--o{ user_topics : starts
  users ||--o{ knowledge_states : has
  users ||--o{ evidence_events : logs
  users ||--o{ misconception_flags : has
  users ||--o{ tutor_threads : owns
  users ||--o{ episodic_entries : remembers
  users ||--o{ check_answers : submits
  users ||--o{ exports : requests
  users ||--o{ relate_plans : has
  users ||--o{ agent_runs : starts
  agent_runs ||--o{ agent_steps : records
  agent_runs ||--o| study_plans : proposes
  users ||--|| budget_accounts : has
  budget_accounts ||--o{ budget_ledger : records
  users ||--o{ audit_events : "actor of"

  concepts ||--o{ concept_aliases : "known as"
  concepts ||--o{ edges : "from or to"
  concepts ||--o{ base_maps : "topic of"
  base_maps ||--o{ base_map_nodes : contains
  concepts ||--o{ base_map_nodes : "appears as"
  concepts ||--o{ questions : "checked by"

  user_topics }o--|| concepts : "canonical topic"
  knowledge_states }o--|| concepts : about
  evidence_events }o--|| concepts : about
  tutor_threads }o--|| concepts : "belongs to"
  tutor_threads ||--o{ messages : contains
  episodic_entries }o--|| messages : "learned at"
  check_answers }o--|| questions : answers
  check_answers ||--o| evidence_events : produces
```

## Flow: topic to streamed map

When a base map for a topic already exists, it streams straight from Postgres with no LLM call.
Otherwise one worker builds it and every learner who asks meanwhile watches the same build.

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser
  participant A as API
  participant P as Postgres
  participant Q as Redis
  participant W as Worker (map)
  participant L as LLM gateway

  B->>A: POST /v1/topics {text}
  A->>A: content policy check
  A->>A: embed text
  A->>P: nearest concepts (pgvector)
  A->>L: small model: confirm match or list senses
  A-->>B: topic id (or senses to pick)
  B->>A: GET /v1/topics/{id}/map/stream (SSE)
  A-->>B: first byte, then ping every 15 s
  alt base map cached
    A->>P: load base map + user states
    A-->>B: map.node, map.edge ... map.path, map.done
  else no base map
    A->>P: create or join the build (with a lease)
    A->>Q: enqueue build after commit
    W->>L: large model: next prerequisites (structured)
    loop each node and edge
      W->>W: core: schema, dedup, cycle check
      W->>Q: append to the build's stream
      A->>Q: read from the stream (or Last-Event-ID)
      A->>A: core: add user state and visibility
      A-->>B: map.node or map.edge
    end
    W->>P: re-check and commit the base map
    W->>Q: map.done
    A-->>B: map.path, map.done
  end
  Note over B,A: calibration runs during the stream and changes only depth and pruning
```

## Flow: evidence to mastery to review

Every signal (a quiz answer, an explain-back, "I know this", a review) becomes an evidence event.
One function records it and updates the score in the same transaction, so the whole history can be
replayed and every score explained.

```mermaid
flowchart TD
  src["Answer: quick check, verification,<br/>probe, refresh, review, explain-back"] --> kind{"Multiple choice?"}
  kind -->|"yes"| codegrade["Grade in code"]
  kind -->|"no"| gate{"LLM available?<br/>budget, breaker, provider"}
  gate -->|"no"| pending["Grade pending<br/>retried later"]
  pending --> gate
  gate -->|"yes"| llmgrade["Small model: rubric points only"]
  codegrade --> rec["learning.record_evidence()"]
  llmgrade --> rec
  chat["Memory extraction:<br/>chat signals"] --> rec
  self["I know this / I don't / memory edit"] --> rec
  rec --> tx["One transaction, per-user lock:<br/>append event<br/>mastery step<br/>misconception flags<br/>FSRS card + due date"]
  tx --> ks[("knowledge_states")]
  ks --> eff["effective_state(state, now):<br/>Unknown, Learning, Learned, Fading"]
  eff --> map["Personal map, path, refresh offer"]
  beat["Beat: hourly"] --> rem["Reminder job<br/>at most 1 per user per day"]
  ks --> rem
  rem --> email["Email: N reviews due"]
  eff --> session["Review session<br/>from the question bank"]
  session --> src
```

## Flow: relate planner (LangGraph)

Before the tutor explains a new concept, a background job plans whether to build on something the
learner already knows. The model proposes and drafts; pure functions on every edge decide where
the graph goes next. The tutor reads the finished plan, so the first token is not delayed.

```mermaid
flowchart TD
  start(["Concept is next on the path,<br/>or its tutor panel opens"]) --> cand["candidates (code)<br/>related concepts the learner<br/>has Learned, with a source message"]
  cand --> has{"Any candidate?<br/>LLM and budget available?"}
  has -->|"no"| plain["Plan: plain explanation"]
  has -->|"yes"| choose["choose (small model)<br/>pick one candidate id"]
  choose --> valid{"Id was offered?"}
  valid -->|"no"| next
  valid -->|"yes"| bridge["bridge (large model)<br/>'like X, except...'"]
  bridge --> judge["judge (small model)<br/>rubric results only"]
  judge --> decide{"decide (code)<br/>passes the threshold?"}
  decide -->|"yes"| relate["Plan: relate explanation<br/>anchor + link to the source message"]
  decide -->|"no"| next{"Retries left?<br/>(at most 2)"}
  next -->|"yes"| choose
  next -->|"no"| plain
  relate --> store[("relate_plans")]
  plain --> store
  store --> tutor["Tutor stream reads the plan"]
```

## Flow: agent run (from v0.6)

A learner asks in plain words. A supervisor picks a route from a closed list, and each specialist
runs a bounded loop of read-only tool calls. Code checks every result and writes the state. The run
is a background job whose steps stream to the browser.

```mermaid
flowchart TD
  ask["Learner asks"] --> row["agent_runs row<br/>reserve worst-case cost"]
  row --> job["Worker job on the agent queue"]
  job --> sup["Supervisor (small model)<br/>returns a route from a closed list"]
  sup -->|"not a legal route"| stop["Stopped: unroutable"]
  sup --> spec["Specialist: map, tutor or planner"]
  spec --> loop{"Bounded loop<br/>(steps, cost, time, repeats)"}
  loop -->|"tool call"| tool["Read-only tool<br/>over a module's public service"]
  tool --> loop
  loop -->|"final answer"| check["Code validates the proposal<br/>and stores it"]
  loop -->|"a limit is hit"| partial["Stopped with a reason<br/>and the last valid partial result"]
  check --> next{"Next specialist in the chain?"}
  next -->|"yes"| spec
  next -->|"no"| done["Result shown, cost settled"]
  partial --> done
  job -.->|"each step"| stream["Redis Stream and SSE<br/>the learner sees the steps"]
```

## Observability

One trace id ties the browser, API, background job, database and LLM call together. No personal
data goes into logs, metrics or error reports. See [ADR 0010](adr/0010-observability.md).

```mermaid
flowchart LR
  subgraph web["Browser + Next.js"]
    sb["Sentry browser SDK<br/>errors, traceparent"]
  end
  subgraph back["API + workers"]
    otel["OpenTelemetry<br/>FastAPI, SQLAlchemy, Celery, Redis, httpx"]
    slog["structlog JSON<br/>request_id, trace_id, user_ref"]
    ss["Sentry SDK (errors only)"]
    lfsdk["Langfuse SDK<br/>in the LLM gateway"]
    hc["/livez, /readyz"]
  end
  sb -->|"traceparent header"| otel
  sb --> sentry[("Sentry")]
  ss --> sentry
  otel -->|"OTLP traces + metrics"| backend[("OTLP backend<br/>Grafana Cloud or otel-lgtm")]
  slog -->|"logs"| backend
  lfsdk -->|"prompt version, tokens, cost"| langfuse[("Langfuse")]
  backend --> dash["SLO dashboard"]
  hc --> uptime["Uptime and health checks"]
  uptime --> dash
```

**Service level objectives**, shown on the dashboard with their error budgets:

| Objective | Target |
| --- | --- |
| First map node | p95 < 3 s |
| Tutor first token | p95 < 2 s |
| Non-LLM API requests | p95 < 300 ms |
| Hosted availability | 99.5% per month (server view on the dashboard; outside view from the uptime workflow) |
| Memory extraction lag | p95 < 2 min |
| Agent run: route shown (from v0.6) | p95 < 3 s |
| Agent run complete (from v0.6) | p95 < 60 s |

## Deployment

### Hosted instance

One AWS EC2 machine runs the same compose stack as a self-hosted instance. See
[ADR 0011](adr/0011-deployment.md) and the [deployment guide](deployment.md).

```mermaid
flowchart LR
  browser(["Browser"])
  subgraph ec2["One EC2 machine (Docker Compose)"]
    caddy["Caddy (HTTPS, one origin)"]
    web["web (Next.js)"]
    migrate["migrate (once per deploy)"]
    api["api"]
    wmap["worker-map"]
    wdef["worker-default"]
    beat["beat (exactly 1)"]
    pg[("Postgres 18<br/>pgvector")]
    redis[("Redis 8")]
  end
  s3[("S3<br/>backups, exports")]
  ext["LLM provider, email"]
  saas["Sentry, Langfuse"]

  browser -->|"HTTPS (SSE too)"| caddy
  caddy -->|"/"| web
  caddy -->|"/api"| api
  migrate --> pg
  api --> pg
  api --> redis
  wmap --> pg
  wdef --> pg
  wmap --> redis
  wdef --> redis
  beat --> redis
  pg -.->|"nightly backup"| s3
  wdef --> s3
  api --> ext
  wmap --> ext
  wdef --> ext
  api -.->|"OTLP, events"| saas
  wmap -.-> saas
  wdef -.-> saas
  web -.-> saas
```

### Self-hosted (Docker Compose)

One `docker compose up` on a single host. Nothing phones home: telemetry and email stay off until
the operator configures them, and CI proves it by running the stack with outbound network blocked.

```mermaid
flowchart LR
  browser(["Browser"])
  subgraph compose["docker compose (one host)"]
    caddy["caddy :443<br/>/ to web, /api to api"]
    web["web"]
    migrate["migrate (runs first)"]
    api["api"]
    worker["worker (map + default)"]
    beat["beat"]
    pg[("postgres + pgvector<br/>volume")]
    redis[("redis")]
    vol[("exports volume")]
    subgraph obsprof["profile: observability (optional)"]
      lgtm["grafana/otel-lgtm"]
    end
    subgraph lfprof["profile: langfuse (optional)"]
      lf["langfuse"]
    end
  end
  llm["Operator's LLM provider"]

  browser --> caddy
  caddy --> web
  caddy --> api
  migrate --> pg
  api --> pg
  api --> redis
  api --> vol
  worker --> pg
  worker --> redis
  worker --> vol
  beat --> redis
  api --> llm
  worker --> llm
  api -.-> lgtm
  worker -.-> lgtm
  api -.-> lf
  worker -.-> lf
```

## Repository layout

```text
synapse/
  apps/
    web/                    # Next.js app
    api/
      synapse/
        http/               # routers, SSE, auth, errors
        identity/           # users, sessions, OAuth
        graph/              # concepts, edges, base maps, personal map
        learning/           # evidence, mastery, states, FSRS, checks
        tutor/              # threads, messages, relate
        memory/             # learning memory, export, deletion
        agents/             # supervisor and specialist agents, read-only tools (from v0.6)
        budget/             # LLM budgets and circuit breaker
        audit/              # audit and access log
        platform/           # LLM gateway, embedder, DB, Redis, telemetry, settings
        cli/                # operator commands
        prompts/            # versioned prompt files
      migrations/           # Alembic
      tests/
  packages/
    api-client/             # generated from OpenAPI
  evals/                    # LLM evaluation suite
  config/                   # mastery, budgets, limits, prices, agents
  infra/
    compose/                # Docker Compose and Caddy
    grafana/dashboards/     # SLO dashboard
  docs/                     # this documentation
```
