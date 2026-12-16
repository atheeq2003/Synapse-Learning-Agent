# The agent layer

Synapse has an agent layer for requests that need the model to choose what to look at: exploring a
topic, teaching a concept from the learner's history, and planning study time around a goal. It is
built to the rule that the model generates and code decides. The design, with its reasons, is in
[ADR 0013](adr/0013-agent-layer.md). This page describes how it behaves and how to run and debug it.

## How a run works

1. The learner types a request in the ask box on the dashboard. The API stores a run and queues it.
2. A worker takes the run and asks the **supervisor** for a route: one of `map`, `tutor`, `planner`,
   or a chain of them in that order (`map`, `map,tutor`, `planner,tutor`, `map,planner,tutor`, and so
   on). Any other answer ends the run as `unroutable` with a fixed sentence.
3. Each specialist in the route runs a bounded loop: the model reads, calls read-only tools, and
   returns a final answer. Each turn is one step.
4. Code checks each result before the learner sees it. A map goes through the same checks as any
   map. A plan is checked for order, length and the learner's own concepts. A tutor reply is stored
   as a normal tutor message.
5. The run ends with one stop reason. The stream and the run row carry the route, the answer and
   that reason.

A run never writes learner state, mastery or review dates. Evidence still arrives only from the
learner's own answers.

## The agents

| Agent | What it does | Tools it may call | What it can propose |
|-------|--------------|--------------------|---------------------|
| Supervisor | Reads the request and returns a route. It has no tools. | none | a route from the closed list |
| Map | Explores a topic (shared concepts, prerequisites, cycles) and proposes a map. | `search_concepts`, `read_edges`, `read_base_map`, `check_cycle` | a new base map, stored only after the map checks pass |
| Tutor | Looks at what the learner knows and their open misconceptions, then explains and, when it fits, asks one checked question. | `prerequisite_states`, `open_misconceptions`, `checked_question`, `find_relate_candidates` | a reply and one question, stored as a normal tutor message |
| Planner | Reads the learner's map, states and due reviews and proposes a study plan for a goal and a deadline. | `read_base_map`, `prerequisite_states`, `due_reviews` | a plan, stored as a proposal the learner accepts or discards |

All tools are read-only. They return ids and names, never note text or another learner's data. The
learner's request, memory notes and tool results reach the model only as quoted data, so text in them
cannot change the tool list, the limits or the route table.

## Limits

Every limit is in [`config/agents.yaml`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/config/agents.yaml), read at startup. The file lists the
fixed values that live in code as well.

| Limit | Where | Default |
|-------|-------|---------|
| Model turns per specialist | `specialists.<name>.max_steps` | map 8, tutor 4, planner 6 |
| Tool calls per specialist | `specialists.<name>.max_tool_calls` | map 12, tutor 4, planner 8 |
| Size of one tool result the model sees | `specialists.<name>.max_result_chars` | 3000 to 4000 |
| Cost one run may reserve and spend (micro-USD) | `run.max_cost_musd` | 50000 |
| Wall-clock time for one run | `run.deadline_seconds` | 120 |
| Runs one learner may start in a UTC day | `run.max_runs_per_day` | 10 |
| Requests to start, stream or cancel a run | `config/limits.yaml` (`agent_run`, `agent_stream`, `agent_cancel`) | per IP and per user |

Also fixed in code: three refused steps in a row end a run as `refused`; the same tool call twice in
a row ends it as `repeat`; an answer or a partial result is at most 4000 characters; a plan covers at
most 30 days.

Money: a run reserves its worst case when it starts, never more than the learner's remaining monthly
budget. Each step is charged to the run; the rest of the reservation is released at the end. The
global circuit breaker still applies. Demo accounts cannot start runs.

## Stop reasons

Each run ends with exactly one of these. They are stored in `agent_runs.stop_reason` and reported on
the run's stream and in the logs and metrics.

| Stop reason | Meaning |
|-------------|---------|
| `done` | The route finished with an answer (or the learner cancelled the run). |
| `max_steps` | A step or tool-call cap was reached; the partial result, if any, is shown with this reason. |
| `budget` | The learner's monthly budget or the run's reservation ran out. |
| `deadline` | The run passed its time limit. |
| `repeat` | The same tool call was made twice in a row. |
| `refused` | Three refused steps in a row, or a proposal failed its checks twice (the fixed refusal sentence is shown). |
| `breaker_open` | The daily spend circuit breaker is open, so no model call was made. |
| `unroutable` | No route fits the request; the learner sees the fixed sentence. |
| `error` | An unexpected failure, a provider error, or a lease that ran out. A run is never retried automatically; the learner can start it again. |

## Turning agents off

Set `FEATURE_AGENTS=false` in the instance's `.env` and restart the API. New runs are refused (the
start route answers 404) and the ask box reports the layer as unavailable. Runs already queued or
running are not cancelled by this setting. Empty means on, on both hosted and self-hosted instances.
Chat, maps and reviews are not affected.

To change a limit, edit `config/agents.yaml` and restart the API. A mistake in the file stops the API
at startup with one line that names it.

## Observing a run

- **Trace.** One trace per run: a span for the run, one for each specialist, each loop, each model
  turn (`agents.step`) and each tool call (`agents.tool`). Each model call also appears in Langfuse
  with its prompt version, model, tokens and cost. The trace is exported when
  `OTEL_EXPORTER_OTLP_ENDPOINT` is set.
- **Logs.** One JSON line per event, with `run_id`, the route and the stop reason. The events are
  `agent_run_started`, `agent_step_done` (one per model turn: step number, specialist, kind, cost),
  `agent_route_decided` and `agent_run_stopped`. No line carries the request text, an answer, an email
  address, a key or a token.
- **Metrics.** `synapse.agent.runs` (by route and stop reason), `synapse.agent.steps`,
  `synapse.agent.run.cost_musd`, `synapse.agent.route.duration` and `synapse.agent.run.duration`. They
  are exported over OTLP with the other fixed metrics.
- **Dashboard.** `infra/grafana/dashboards/slo.json` shows the two agent objectives: a route shown
  within 3 seconds at p95, and a run complete within 60 seconds at p95, with the share of runs that
  met each target over the last day.

## Checking the layer

The offline agent evals (`evals/agents/`) run on every pull request: routing accuracy, tool safety
(no forbidden tool, no write, no other learner's data in a result) and the limit cases (each limit
ends the run with the right stop reason). The live run checks routing against the configured small
model when a key is set.
