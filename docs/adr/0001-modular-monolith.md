# ADR 0001: Modular monolith with a functional core

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

Synapse is built by one developer in about a month, but its boundaries must be clean enough for a
reviewer to check. The hardest logic (cycle checks, learning-path order, mastery, spaced
repetition) must be easy to test and must never depend on an LLM.

## Decision

- One Python backend codebase, deployed as `api`, `worker` and `beat` processes.
- Domain modules: `identity`, `graph`, `learning`, `tutor`, `memory`, `budget`, `audit`, plus `platform`. From v0.6 an `agents` module joins them (ADR 0013).
- Each module has a pure `core/` (no I/O, no clock, no randomness) and a `service.py` shell.
- A module reads only its own tables; other modules call its service functions.
- The caller (route, task or CLI command) owns the database transaction and passes it down.
- import-linter contracts in CI enforce these rules.

## Consequences

- Graph and mastery logic can be unit- and property-tested without a database.
- One deploy unit keeps operations simple; modules can still be split later along clean lines.
- Pure code must receive time and random seeds as arguments.

## Alternatives considered

- **Microservices:** too much operational cost for one developer and one database.
- **A plain layered app without module rules:** faster at first, but logic leaks into routes and tasks.
