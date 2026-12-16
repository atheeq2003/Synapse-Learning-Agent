# Synapse

**An open-source learning agent that maps what you need to know and remembers everything you've learned.**

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](LICENSE)
![Status: early development](https://img.shields.io/badge/status-early%20development-orange)

> 🚧 Synapse is in active development and being built in the open. Target for v1.0: **December 31, 2026**.
> It is not released yet. Star or watch the repo to follow along.

**Not a commercial enterprise offering.** Synapse is a personal, open-source project for individual
learners. It has no team plan, no classroom or school features and no sales process.

---

## Why

- **You can't learn what you don't know you're missing.** Explanations of "RNN" assume you already know
  neural networks, gradients and backpropagation.
- **AI tutors forget you.** Every chat starts from zero and explains everything generically.
- **People learn by connecting ideas** ("this is like X, except…"). Today's tools don't do that with
  *your* history.

## What Synapse does

1. **Maps the prerequisites.** Type any topic. Synapse asks a couple of calibration questions, then builds a
   live mind map of everything you need to understand first, and stops at what you already know.
2. **Teaches through chat.** Click a concept to learn it with explanations, worked examples, math,
   diagrams and code, all at your level.
3. **Remembers everything.** Every conversation feeds one lifelong learning memory: what you know, how
   well, when you learned it, and what confused you.
4. **Relates new ideas to old ones.** New concepts are explained as a difference from something you
   already learned: *"LSTM is the RNN you learned on Nov 12, plus three gates."*
5. **Checks understanding and schedules reviews.** Short quizzes and explain-it-back checks update a
   mastery score, and spaced repetition reminds you before you forget.
6. **Plans with agents (v0.6).** Ask in plain words ("learn Transformers in two weeks").
   A supervisor routes the request to a map agent, a tutor agent or a planner agent. They only read
   through fixed tools, inside hard limits on steps, cost and time, and show each step as it happens.
   They propose; code checks every proposal and writes all state.

### How "learned" is decided

The language model grades individual answers against rubrics. **Deterministic, tested code** combines
that evidence into a mastery score and decides the state (Unknown → Learning → Learned → Fading). The
model never marks a concept as learned on its own, so every score is consistent and explainable.

### What the claims rest on

Each quality claim in the table below links to the evidence behind it. Where the evidence is not in
yet, the table says so.

- Quality claims are **relative to the baseline prompt**: a single prompt to the same model with no
  structure. The map claim is that Synapse's map finds more of the essential prerequisites than the
  baseline does, per topic, against reference graphs. Absolute scores are reported next to it.
- Generated maps and explanations are labelled **AI-generated**. The model never decides what you
  know; the rules in code do.

| Claim | Evidence | Status |
|---|---|---|
| Every pull request runs the same checks | [CI workflow runs](https://github.com/atheeq2003/Synapse-Learning-Agent/actions/workflows/ci.yml) | Live on every pull request |
| The map beats the baseline prompt on essential recall, and the other evals hold | [Eval report](docs/eval-report.md) | Map: 3 of 6 topics recorded, all 3 beat the baseline. Grading, quizzes and relate: pending |
| The speed targets hold under load (first map node, tutor first token, reads) | [Load test](docs/load-test.md) | One local run: the cached map passes; the new map, tutor and read targets miss. A hosted run is pending |
| The speed targets have a dashboard | [SLO dashboard](infra/grafana/dashboards/slo.json) | Dashboard JSON in the repo; it fills in with traffic |
| A request is traced end to end, including an agent run | [Trace example](docs/trace-example.md) | Annotated example; a captured trace is pending |
| The agent routes correctly, uses only read-only tools and stops inside its limits | [Routing set](evals/agents/routing.json), [tool-safety set](evals/agents/tool_safety.json), [limits set](evals/agents/limits.json) | Offline: routing 37 of 37, safety and limits pass. No live model run yet |
| Your data is stored, kept and shared only as stated | [Privacy](docs/privacy.md), [security review](docs/security-review.md) | Written. The high and critical findings are fixed; two medium items stay open and are named in the review |
| Refused topics are refused by a published policy | [Content policy](docs/content-policy.md) | Written. Its phrase-list cases run in CI; its classifier cases are not yet run by a job |
| You can try it without signing up | [Demo](docs/demo.md) | The public address is pending; run it locally with the guide |

## Roadmap

| Release | Scope                                                                                  |
| ------- | -------------------------------------------------------------------------------------- |
| v0.1    | Topic → streamed prerequisite map; tutor chat per concept; mark concepts as known; per-user LLM budgets; account deletion |
| v0.2    | One personal memory across all chats; knowledge state on the map; view, correct and export your memory; bring your own API key |
| v0.3    | Quizzes, explain-back, mastery scores, spaced-repetition reviews, reminders, learning dashboard |
| v0.4    | Relate engine: explanations built on what you already learned                          |
| v0.5    | Self-hosting with Docker Compose, full audit log, hardening                            |
| v0.6    | Agent layer: a supervisor routing to map, tutor and planner agents, with read-only tools, hard limits and their own evals |
| v1.0    | Load-tested with published SLOs, security review, docs site, public demo account        |

Synapse is built for individual learners: your learning data belongs to you alone, and is never
shared with or owned by a team or organization.

## Tech stack

| Layer       | Choice                                                                        |
| ----------- | ----------------------------------------------------------------------------- |
| Web         | Next.js, TypeScript, Tailwind CSS, shadcn/ui, React Flow                      |
| API         | Python 3.13, FastAPI, Pydantic, SQLAlchemy                                    |
| Data        | PostgreSQL 18 with pgvector, Redis                                            |
| Jobs        | Celery                                                                        |
| LLM         | Claude (Anthropic) behind a provider abstraction; LangGraph for the relate planner; a bounded tool-step loop for the agent layer |
| Quality     | pytest, Vitest, Playwright, an LLM evaluation suite in CI                     |
| Observability | OpenTelemetry traces, Sentry errors, Langfuse LLM traces and cost, structured logs |
| Ops         | Docker, GitHub Actions                                                        |

Read the [architecture overview](docs/architecture.md) and the
[architecture decision records](docs/adr/README.md) for how it fits together and why.

## Getting started

You need [uv](https://docs.astral.sh/uv/), Node.js 26 (see `.nvmrc`) and Docker. uv installs Python 3.13.

```sh
cp .env.example .env                                # then fill in the values
cp infra/compose/.env.example infra/compose/.env    # Postgres superuser password and ports
npm ci
cd apps/api && uv sync
```

Use the same superuser password in `infra/compose/.env` (`POSTGRES_PASSWORD`) and in
`ADMIN_DATABASE_URL` in `.env`. If port 5432 or 6379 is taken, change `POSTGRES_PORT` or `REDIS_PORT`
there and the ports in the URLs in `.env`. Passwords inside the URLs in `.env` must be
percent-encoded if they contain `@ : / % #` (for example `@` as `%40`); `POSTGRES_PASSWORD` in
`infra/compose/.env` is plain text, so encode it only in `ADMIN_DATABASE_URL`.

Start Postgres (with pgvector) and Redis, bound to 127.0.0.1 only, then prepare the database once.
Run these in `apps/api`:

```sh
docker compose -f ../../infra/compose/compose.dev.yml up -d --wait
uv run --env-file ../../.env synapse roles bootstrap    # creates the database roles
uv run --env-file ../../.env alembic upgrade head       # runs migrations as synapse_migrate
```

`synapse roles bootstrap` is safe to run again: it keeps the roles' attributes and sets their
passwords from `DATABASE_URL` and `MIGRATE_DATABASE_URL`. After bootstrap, remove
`ADMIN_DATABASE_URL` from `.env` (add it back only to bootstrap again), because the API loads the same
file and must not hold superuser credentials. Then start each app in its own terminal:

```sh
# Terminal 1, repository root: web app on http://localhost:3000
npm run dev

# Terminal 2, apps/api: API on http://127.0.0.1:8000
uv run --env-file ../../.env python -m synapse
```

`GET /livez` says the API process is up; `GET /readyz` returns 200 only when Postgres, Redis and the
database schema (migrated to the latest revision) are all ready, and 503 otherwise.

### First-time local setup, the worker and browser tests

This is the whole path from a fresh clone to a running app and a passing e2e run. Run the `uv`
commands in `apps/api` and the `npm` commands at the repository root.

1. **Start Postgres and Redis.** `docker compose -f ../../infra/compose/compose.dev.yml up -d --wait`
2. **Fill in `.env`** (copy `.env.example`). The database roles need five URLs, one per role, each
   with a password you choose: `DATABASE_URL`, `MIGRATE_DATABASE_URL`, `CONTENT_DATABASE_URL`,
   `SCHED_DATABASE_URL` and `MAINT_DATABASE_URL`. `ADMIN_DATABASE_URL` (the superuser) is needed
   only for the next step. Also set `USER_REF_SECRET`, and `COOKIE_SECURE=false` for plain-HTTP
   local use.
3. **Create the roles and the schema.**
   `uv run --env-file ../../.env synapse roles bootstrap`, then remove `ADMIN_DATABASE_URL` from
   `.env`, then `uv run --env-file ../../.env alembic upgrade head`.
4. **Start the API:** `uv run --env-file ../../.env python -m synapse`.
5. **Start the worker.** Map builds, question fills, grading, budget sweeps and account deletion
   run there. Use three terminals (the `beat` one must be a single process):

   ```sh
   uv run --env-file ../../.env celery -A synapse.worker.app worker -Q map -c 1 -l info
   uv run --env-file ../../.env celery -A synapse.worker.app worker -Q default -l info
   uv run --env-file ../../.env celery -A synapse.worker.app beat -l info
   ```

6. **Start the web app:** `npm run dev` (http://localhost:3000).

To run the Playwright specs (`npm run e2e`), set these up first:

- Start the API with `LIMITS_FILE=tests/integration/lenient_limits.yaml` so ordinary specs stay
  clear of the rate limits. If `.env` has a line `LIMITS_FILE=` with nothing after it, that empty
  value overrides one you exported in your shell; delete the line or put the path in `.env`.
- Configure no OAuth providers (leave the `GITHUB_*` and `GOOGLE_*` settings empty), turn email
  off (`FEATURE_EMAIL` empty or false on `self_host`) and set `WEB_BASE_URL=http://localhost:3000`.
- Build the web app with the API address, using `localhost` and not `127.0.0.1`, because the
  session cookie is scoped to the host name:
  `NEXT_PUBLIC_API_BASE_URL=http://localhost:8000 npm run build`. Then `npm run e2e`.

Specs that fake the API need no real one; [apps/web/e2e/README.md](apps/web/e2e/README.md) explains the shared fixture.

The specs run in three browsers: Chromium, WebKit and Microsoft Edge. Install the engines with
`npx playwright install chromium webkit` (Edge uses the Microsoft Edge already on your machine). Run one
browser with `npx playwright test --project=webkit`.

### Logs, traces and errors

The API writes one JSON object per line to stdout. Every line has `ts` (UTC), `level`, `event`,
`logger`, `service` (`synapse-api`), `release`, `request_id`, `trace_id`, `span_id` and `user_ref`
(null when not known). Each request gets one `http_request` line with its method, route template,
status and `duration_ms`, plus `error` (the exception class) when the request failed. 5xx lines are
logged at `error`, and a client that disconnects early is logged as status 499. The id comes back
in the `X-Request-ID` response header. Logs never hold user ids (`user_ref` is an HMAC of the
id), secrets, message text or email addresses.

| Setting                       | Purpose                                                                          |
| ----------------------------- | -------------------------------------------------------------------------------- |
| `USER_REF_SECRET`             | Required, at least 32 characters: the key for `user_ref`                         |
| `RELEASE`                     | Version label on logs, traces and error reports (default `dev`)                  |
| `LOG_LEVEL`                   | Lowest level written (default `INFO`)                                            |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | OpenTelemetry collector (OTLP/HTTP); unset keeps traces in-process               |
| `SENTRY_DSN`                  | Sentry error reports (errors only, no request or user data); unset sends nothing |

## Contributing

Contributions are welcome once the foundations land. Please read [CONTRIBUTING.md](CONTRIBUTING.md) and
the [Code of Conduct](CODE_OF_CONDUCT.md). To report a vulnerability, see [SECURITY.md](SECURITY.md).

## License

Synapse is licensed under the [GNU Affero General Public License v3.0](LICENSE). If you run a modified
version as a network service, you must make your source code available to its users under the same
license.
