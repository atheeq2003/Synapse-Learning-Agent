# Synapse documentation

- [Architecture](architecture.md): how Synapse is built, with diagrams of the system, data model,
  main flows, observability and deployment.
- [Architecture decision records](adr/README.md): the main technical decisions and the reasons
  behind them.

- [Hosted deployment](deployment.md): how `main` deploys to Railway and Vercel, and the one-time
  setup.

- [The agent layer](agent-layer.md): what the supervisor and its three agents do, their tools, limits
  and stop reasons, how to turn them off, and how to observe a run.

- [Security review](security-review.md): what the pre-launch review checked on sign-in, sessions,
  isolation, deletion and the agent tools, with each finding's severity and its fix or accepted risk.

- [Self-hosting](self-hosting.md): install the compose stack, upgrade it, back it up and restore it,
  and reset a password from the command line.

- [Load test](load-test.md): the speed targets (first map node, first token, non-LLM API) measured
  with k6 against the compose stack, the method and the latest results.
