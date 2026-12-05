# ADR 0002: The LLM generates, code decides; one writer for mastery

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

Learners must trust that "Learned" means they can apply a concept. If an LLM sets states directly,
results are inconsistent, hard to explain and open to prompt injection.

## Decision

- LLM outputs are validated Pydantic models that hold only content or rubric results (covered,
  missed, misconception). No output schema has a state, score or due-date field.
- All evidence goes through one function, `learning.service.record_evidence()`, into an
  append-only `evidence_events` table. In the same transaction it updates `knowledge_states` with
  a pure `step()` function.
- Writes for one user are serialized with an advisory lock and a per-user sequence number. Each
  event has an idempotency key.
- Each event stores the config version and graph version, so `replay()` rebuilds every score.
- Concept state, including Fading (which depends on time), is computed when read by
  `effective_state(state, now)`.
- FSRS scheduling uses the `fsrs` library with fuzzing off and explicit review times.

## Consequences

- Every score can be explained ("why is RNN at 0.68?") and re-tuned by replaying the log.
- A grader that is tricked can only produce a wrong rubric result, never a state change.
- The same holds for agents (ADR 0013): they choose which read-only tools to call and return proposals, and code validates and writes everything.
- Parallel jobs for one user wait for each other briefly, which is fine at this volume.

## Alternatives considered

- **The LLM returns a mastery score:** not testable or explainable.
- **A timer job that updates states:** a second writer; replay would no longer match.
