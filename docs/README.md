# Synapse documentation

Synapse is an open-source learning app: type a topic, get a map of what you need to learn first, a
tutor that knows what you already know, and reviews scheduled by code. This site covers how to run
it, what it stores, and the evidence behind the claims in the [README](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/README.md).

## Evidence

- [Eval report](eval-report.md): the offline results for the maps, grading, quizzes, relate
  explanations and agents, with what is still pending.
- [Load test](load-test.md): the speed targets (first map node, first token, non-LLM API) measured
  with k6 against the compose stack, the method and the latest results.
- [Trace example](trace-example.md): what one agent run leaves behind in traces, logs and metrics.
- [Live demo](demo.md): the read-only demo account, what it shows, and how to seed it yourself.

## Trust

- [Privacy](privacy.md): what is stored, where, for how long, and which model provider receives which
  text.
- [Content policy](content-policy.md): the topics Synapse refuses, and how a topic is checked.
- [Security review](security-review.md): what the pre-launch review checked on sign-in, sessions,
  isolation, deletion and the agent tools, with each finding's severity and its fix or accepted risk.
- [Export format](export-schema.md): the JSON archive a learner downloads, its sections and its version.

## Run it

- [Self-hosting](self-hosting.md): install the compose stack, upgrade it, back it up and restore it,
  and reset a password from the command line.
- [API reference](api-reference.md): every route and schema, generated from the OpenAPI document the
  API serves.

## How it is built

- [Architecture](architecture.md): how Synapse is built, with diagrams of the system, data model,
  main flows, observability and deployment.
- [Architecture decision records](adr/README.md): the main technical decisions and the reasons
  behind them.
- [The agent layer](agent-layer.md): what the supervisor and its three agents do, their tools, limits
  and stop reasons, how to turn them off, and how to observe a run.
- [Hosted deployment](deployment.md): how the hosted instance is deployed and set up.
