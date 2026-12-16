# Trace example: one agent run

This page shows what one agent run leaves behind: the spans it opens, the log lines it writes and
the metrics it moves. It is an annotated example. The span and event names are the ones in the code,
and a test checks that they still exist. The ids below are made up, and the figures are examples.

A captured trace from the hosted instance is still to be added. Until it is, read this page as the
shape of a run, not as a recording of one.

## Where to look

| Signal | Where | What it answers |
|---|---|---|
| Spans | Grafana, `observability` profile of the compose stack (`grafana/otel-lgtm`) | How long each part of a run took, and which part failed |
| LLM calls | Langfuse, under the run's `llm.call` spans | Which prompt version, model, tokens and cost each model call had |
| Log lines | The API and worker stdout (JSON, one object per line) | Which run stopped, why, and after how many steps |
| Metrics | Prometheus, read by the [SLO dashboard](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/infra/grafana/dashboards/slo.json) | Run counts by route and stop reason, steps, cost per run, and the route and run durations |

Logs, spans and metrics never carry message text, and they carry the user as `user_ref`, a keyed
hash of the user id.

## The spans of one run

A run starts in the API when the learner asks for it, and the work runs in a worker. The trace
id travels with the job row and the Celery headers, so both halves are one trace.

```text
API process
  agents.start                     POST /v1/agent/runs: checks the allowance, holds the budget,
                                   stores the run row, queues the job
  agents.stream.open               GET /v1/agent/runs/{id}/stream (one per open stream)

Worker (queue: agent)
  agents.run                       one per run; the whole job
    agents.supervisor              one small model call that picks the route
      llm.call                     prompt agent_supervisor, model, tokens, cost
    agents.specialist.map          one per specialist in the route (map, tutor or planner)
      agents.loop                  the specialist's bounded loop, with its own limits
        agents.step                one per model turn
          llm.call                 prompt agent_map (or agent_tutor, agent_planner), model, tokens, cost
        agents.tool                one per read-only tool call; its result is size-capped

agents.sweep                       the sweeper, not part of a run: it ends runs whose lease ran out
```

A run with a chain (for example `map` then `planner`) has one `agents.specialist.*` span for each
specialist, in order, each with its own loop. A run that stops early still ends its spans: the
stop reason is on the `agents.run` span and in the `agent_run_stopped` log line.

## The log lines of the same run

One line per event, with the fields the code sets. The values are made up.

```json
{"ts":"2026-12-16T10:02:11.402Z","level":"info","event":"agent_run_started","service":"synapse-worker","release":"dev","request_id":"req-example-0001","trace_id":"4bf92f3577b34da6a3ce929d0e0e4736","span_id":"00f067aa0ba902b7","user_ref":"0000000000000000000000000000000000000000000000000000000000000000","run_id":"0190d2a4-example"}
{"ts":"2026-12-16T10:02:12.118Z","level":"info","event":"agent_step_done","service":"synapse-worker","release":"dev","trace_id":"4bf92f3577b34da6a3ce929d0e0e4736","span_id":"00f067aa0ba902b8","user_ref":"0000000000000000000000000000000000000000000000000000000000000000","run_id":"0190d2a4-example","step":1,"specialist":"supervisor","kind":"route","cost_micro_usd":120}
{"ts":"2026-12-16T10:02:31.906Z","level":"info","event":"agent_run_stopped","service":"synapse-worker","release":"dev","trace_id":"4bf92f3577b34da6a3ce929d0e0e4736","span_id":"00f067aa0ba902b9","user_ref":"0000000000000000000000000000000000000000000000000000000000000000","run_id":"0190d2a4-example","route":"map","stop_reason":"done","cancelled":false,"steps":4}
```

`agent_step_done` is logged once per model turn, the supervisor's included. `agent_run_stopped` is
the one line that ends a run. Its `stop_reason` is one of `done`, `max_steps`, `budget`, `deadline`,
`repeat`, `refused`, `breaker_open`, `unroutable` or `error`. A run the sweeper ends because its lease
ran out is the same event with `expired` set.

No line carries the request text, a memory note, a tool result or a model reply.

## The metrics of the same run

| Metric | What it records | Moved by this run |
|---|---|---|
| `synapse.agent.runs` | Ended runs, by route and stop reason | once, at the end |
| `synapse.agent.steps` | Model calls made by agent runs | once per model turn |
| `synapse.agent.run.cost_musd` | Micro-USD each ended run spent (histogram) | once, at the end |
| `synapse.agent.route.duration` | Seconds from queueing a run to its route being decided (histogram) | once, when the route is decided |
| `synapse.agent.run.duration` | Seconds from queueing a run to its end (histogram) | once, at the end |

Route and run durations start at the run's queue time, so the time a run waits in the queue counts
toward them.

## Reading a slow run

1. Open the `agents.run` span and find the child that took the time: the supervisor, a specialist,
   or a loop.
2. If a `llm.call` is long, the model was slow. Its Langfuse entry shows the prompt version and the
   tokens.
3. If an `agents.tool` is long, the read was slow: a tool reads the database under the learner's own
   row-level security, so look at the database span beside it.
4. The `agent_run_stopped` line gives the stop reason. A `budget` stop means the run spent its
   reservation; a `deadline` stop means it ran past its time limit. When a valid partial answer exists,
   the learner gets it with the reason. A failed run is never retried automatically: the learner
   starts it again.
