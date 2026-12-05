# ADR 0013: An agent layer with a supervisor, built on the gateway

- **Status:** Accepted
- **Date:** 2026-12-06

## Context

Until now every LLM flow in Synapse is a fixed pipeline: code calls the model for one job (write a
map, grade an answer, write a reply, extract notes), validates the result and decides what happens
next. That keeps cost and safety predictable, but it means the model never chooses what to look at.
Three jobs really do vary from request to request: exploring a topic until the map is deep enough,
teaching a concept with whatever the learner's history makes useful, and planning study time around
a goal and a deadline. They are better served by a model that can look things up, decide, and stop.

The rule from ADR 0002 stays: the model generates, code decides. The question is how to let a model
choose steps without letting it choose state.

## Decision

- Add one module, `agents`, with a **supervisor** and three **specialist agents**:
  - **Map agent:** explores a topic in a loop (search the shared graph, expand a concept, check a
    cycle) and proposes a map.
  - **Tutor agent:** looks at what the learner knows, their memory notes and open misconceptions,
    then chooses to explain, give an analogy or quiz, and writes the reply.
  - **Planner agent:** reads the map, states and due reviews and proposes a study plan for a goal
    and a deadline.
  - **Supervisor:** one small-model call that reads the request and returns a route from a closed
    list (`map`, `tutor`, `planner`, or a short chain of them). Code rejects any other value, runs
    the specialists in order and checks each result before the learner sees it.
- **Tools are read-only.** Each tool wraps a public service function of another module (states,
  graph reads, memory notes, due reviews, a checked question). A tool never writes. A specialist
  can only **propose**: a map goes through the same checks as any generated map (schema, dedup, no
  cycles), a plan is checked for order and length, a reply is stored as a normal tutor message.
  State, mastery, paths and review dates are still written only by code in the existing modules.
- **The loop is our own code**, a short bounded async loop in `agents/`, not a framework. A new
  gateway method, `step`, sends one request with a closed list of tools and returns either a tool
  call or a final answer. The Anthropic adapter maps this to the provider's native tool use; the
  fixture adapter replays recorded tool-call sequences, so tests and CI stay free and repeatable.
- **Hard limits, all in `config/agents.yaml`:** maximum steps and tool calls per specialist, a
  wall-clock deadline, a maximum cost per run, and a stop when the same call repeats. A run
  reserves its worst-case cost before it starts and settles each step, so the learner's monthly
  budget and the global circuit breaker still apply. Hitting a limit ends the run with a stated
  reason and whatever valid partial result exists. Demo accounts cannot start runs.
- **Everything the model reads is data.** The learner's text and every tool result enter prompts
  only as quoted data. Tool arguments are parsed into models and checked; an unknown tool or bad
  argument is a refused step, not an error that stops the run.
- **Runs are jobs.** A run is a row in `agent_runs` (user-owned, row-level security, registered for
  deletion and export) that a worker executes; its progress streams to the browser over the same
  Redis Stream and SSE path as map building. Each step is a row in `agent_steps` holding the tool
  name, ids, counts, tokens and cost, never learner text.
- LangGraph stays limited to the relate planner (ADR 0012). The supervisor is not a graph
  framework: it is one routing call plus the bounded loop. No LangChain models, chains or tools.

## Consequences

- Synapse can show a supervisor that routes between specialists while every rule that protects
  learners (code decides state, isolation, budgets, tracing) holds unchanged.
- An agent run costs several model calls. Budgets, per-run cost caps, a daily run limit and the
  breaker keep spend bounded, and the cost of each run is visible in Langfuse.
- New things to test: routing against a fixed request set, tool safety and injection cases, limit
  behaviour (steps, cost, repeats, deadline), and two-user isolation for runs.
- The gateway grows a tool-calling method and a second kind of fixture. Provider adapters that
  cannot do tool calls refuse `step` with a clear error and the agent layer stays off.
- One more module and two more tables, covered by the existing import and isolation rules.

## Alternatives considered

- **No agents; keep fixed pipelines only:** simplest and cheapest, but the three jobs above need
  the model to choose what to look at, and the product would not show that capability.
- **A multi-agent framework (LangGraph, LangChain agents, a hosted agent platform):** brings
  its own state, tool and memory model, which would bypass budgets, tracing and the read-only rule
  unless wrapped, and the wrapper would be the gateway again.
- **Agents that write state directly through tools:** faster to build, but breaks the rule that
  code decides and makes failures hard to undo.
- **One generalist agent with every tool:** fewer parts, but a larger tool surface per run, harder
  limits and worse routing evals than three narrow specialists behind a supervisor.
