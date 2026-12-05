# ADR 0006: One LLM gateway with provider adapters

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

Every LLM call must respect budgets, be traced with its prompt version and cost, and work with
either the user's own key or the instance key. Claude comes first, but self-hosters may use other
providers.

## Decision

- All calls go through `platform.llm.gateway` (`generate`, `stream`, `structured`).
- Feature code asks for a role (`large` or `small`). Config maps each role to a provider and model.
- Order inside the gateway:
  1. Demo check.
  2. Choose the key.
  3. Instance key only: check the circuit breaker and reserve budget.
  4. Call the provider.
  5. Compute cost from the one price table.
  6. Write the Langfuse trace, then settle the budget.
- Adapters:
  - `anthropic`.
  - `openai_compatible`: OpenAI, OpenRouter and Ollama.
  - `fixture`: recorded responses for tests and CI.
- Prompts are versioned files in git. Each artifact records its prompt version and model.
- LangGraph is used only for the relate planner, whose steps branch and retry (ADR 0012). Its
  nodes still call this gateway. Map building, tutoring, extraction and quiz making are plain
  async pipelines. No LangChain models, chains or tools are used.
- The agent layer (ADR 0013) adds a fourth gateway method, `step`: one request with a closed list
  of tools that returns either a tool call or a final answer. Only the `agents` module calls it, so
  budgets, the breaker, pricing and tracing apply to every step, and the `fixture` adapter replays
  recorded tool-call sequences.

## Consequences

- Adding a provider changes no feature code.
- Budgets and traces always record the same cost.
- Tests and CI run without network access to a provider.

## Alternatives considered

- **Calling provider SDKs from features:** too easy to skip budgets and tracing.
- **LangChain, or LangGraph for every flow:** more dependencies for flows that are short and
  linear here. LangGraph is kept to the one flow that branches (ADR 0012).
