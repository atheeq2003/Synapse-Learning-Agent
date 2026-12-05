# ADR 0012: LangGraph for the relate planner only

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

A relate explanation ("LSTM is the RNN you learned on Nov 12, plus three gates") only helps when
the familiar concept really fits. Planning one is not a straight line: find candidates, let a model
pick one, draft the connection, check it, and either use it, try the next candidate, or fall back
to a normal explanation. The other LLM flows in Synapse (map building, tutor turns, memory
extraction, quiz making) stay short and linear.

## Decision

- The relate planner is a LangGraph `StateGraph` with five nodes:
  1. `candidates`: code finds the learner's Learned or Fading concepts that are related to the new
     one and have a message where they were learned.
  2. `choose`: the small model picks one candidate. Code rejects any id that was not offered.
  3. `bridge`: the large model drafts a short "like X, except…" connection.
  4. `judge`: the small model returns rubric results only (correct, relevant, uses the anchor).
  5. `decide`: code applies the threshold.
- Every conditional edge calls a pure, unit-tested function. A failed check retries with the next
  candidate at most twice, then ends with a plain explanation. No candidates, a spent budget or an
  unavailable LLM also end plain. A recursion limit guards the graph.
- Nodes call models only through the LLM gateway (ADR 0006), so budgets, cost and tracing still
  apply. No LangChain chat models, chains, tools or memory are used.
- No checkpointer. The graph runs inside one background job whose database row is the truth
  (ADR 0008); a failed run restarts from the beginning.
- The job runs ahead of time, when a concept becomes next on the learning path or its tutor panel
  opens. It stores one plan per learner and concept; the tutor reads it, so the first-token target
  is not affected. No plan yet means a normal explanation.
- Only one file imports `langgraph`, enforced by import-linter.
- The graph run is one trace span with a child span per node; each LLM call appears under it in
  Langfuse.

## Related

The agent layer (ADR 0013) does not use LangGraph: its supervisor is one routing call and its
specialists run a short bounded loop on the gateway. LangGraph stays limited to this planner.

## Consequences

- The branching and retry logic is explicit, visible as a graph and testable path by path with the
  fixture adapter.
- An LLM can never pick an anchor the learner has not learned, and code still makes the final call.
- One more dependency (`langgraph`, which brings `langchain-core`), contained to one module.

## Alternatives considered

- **A hand-written loop:** works, but the routing hides inside control flow and is harder to test
  and to show.
- **LangGraph for every LLM flow:** adds weight to flows that are a single call or a fixed sequence.
- **A Postgres checkpointer:** not needed for a run that takes seconds inside an idempotent job.
