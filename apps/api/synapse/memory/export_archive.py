"""The sections of an export archive, read from the learner's own rows.

Each section is built from the table or tables the `memory.registry` entries name (see
`core.exports.ARCHIVE_SECTIONS`). The reads run under the learner's `user_tx`, so row-level
security returns only their rows, and every statement filters by user as well. Concept names come
from the shared concept graph (no ids of other learners). Deleted notes and their markers are
left out, as on the Memory page. No model prompt, model name, trace or error text is read.
"""

from collections import defaultdict
from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.learning import service as learning
from synapse.platform.db import UnitOfWork

_ACCOUNT: Final = text("SELECT created_at FROM users WHERE id = :user_id")
_TOPICS: Final = text(
    """
    SELECT t.raw_text AS topic, t.status, t.created_at, c.name AS concept
    FROM user_topics t LEFT JOIN concepts c ON c.id = t.concept_id
    WHERE t.user_id = :user_id ORDER BY t.created_at, t.id
    """
)
_STATES: Final = text(
    """
    SELECT s.concept_id, c.name AS concept, s.updated_at, s.stability_days, s.fsrs_difficulty,
           s.due_at, s.last_review, s.card_started_at
    FROM knowledge_states s JOIN concepts c ON c.id = s.concept_id
    WHERE s.user_id = :user_id ORDER BY c.name, s.concept_id
    """
)
_EVIDENCE: Final = text(
    """
    SELECT e.seq, c.name AS concept, e.kind, e.passed, e.occurred_at
    FROM evidence_events e JOIN concepts c ON c.id = e.concept_id
    WHERE e.user_id = :user_id ORDER BY e.seq
    """
)
_EVIDENCE_CONCEPTS: Final = text(
    "SELECT DISTINCT concept_id FROM evidence_events WHERE user_id = :user_id"
)
_NOTES: Final = text(
    """
    SELECT e.kind, c.name AS concept, e.payload, e.created_at
    FROM episodic_entries e LEFT JOIN concepts c ON c.id = e.concept_id
    WHERE e.user_id = :user_id AND e.kind <> 'deleted'
        AND NOT EXISTS (
            SELECT 1 FROM episodic_entries d
            WHERE d.deletes_entry_id = e.id AND d.user_id = e.user_id)
    ORDER BY e.created_at, e.id
    """
)
_THREADS: Final = text(
    """
    SELECT t.id, c.name AS concept, t.created_at
    FROM tutor_threads t JOIN concepts c ON c.id = t.concept_id
    WHERE t.user_id = :user_id ORDER BY t.created_at, t.id
    """
)
_MESSAGES: Final = text(
    """
    SELECT m.thread_id, m.role, m.content, m.created_at FROM messages m
    WHERE m.user_id = :user_id AND m.status = 'complete' ORDER BY m.seq
    """
)
_CONCEPT_NAMES: Final = text("SELECT id, name FROM concepts WHERE id = ANY(:ids)")
_AGENT_RUNS: Final = text(
    """
    SELECT r.route, r.status, r.stop_reason, r.answer, r.cost_micro_usd, r.created_at, r.updated_at
    FROM agent_runs r WHERE r.user_id = :user_id ORDER BY r.created_at, r.id
    """
)
_AGENT_STEPS: Final = text(
    """
    SELECT s.run_id, s.step_no, s.specialist, s.tool_name, s.result_chars, s.input_tokens,
           s.output_tokens, s.cost_micro_usd, s.created_at
    FROM agent_steps s WHERE s.user_id = :user_id ORDER BY s.created_at, s.run_id, s.step_no
    """
)
_STUDY_PLANS: Final = text(
    """
    SELECT p.goal, p.due_on, p.daily_minutes, p.status, p.start_on, p.accepted_at, p.plan,
           p.created_at
    FROM study_plans p WHERE p.user_id = :user_id ORDER BY p.created_at, p.id
    """
)


def _iso(value: date | None) -> str | None:
    return None if value is None else value.isoformat()


async def _account(session: AsyncSession, user_id: UUID) -> list[dict[str, Any]]:
    created = await session.scalar(_ACCOUNT, {"user_id": user_id})
    return [] if created is None else [{"created_at": _iso(created)}]


async def _topics(session: AsyncSession, user_id: UUID) -> list[dict[str, Any]]:
    rows = await session.execute(_TOPICS, {"user_id": user_id})
    return [
        {
            "topic": r.topic,
            "status": r.status,
            "concept": r.concept,
            "created_at": _iso(r.created_at),
        }
        for r in rows
    ]


async def _states(uow: UnitOfWork, now: datetime) -> list[dict[str, Any]]:
    """The learner's state of each concept they have a row for, as `learning` decides it, and its
    review card when it has one."""
    rows = list((await uow.session.execute(_STATES, {"user_id": uow.scope.user_id})).all())
    states = await learning.states_for(uow, [r.concept_id for r in rows], now=now)
    return [
        {
            "concept": r.concept,
            "state": states[r.concept_id],
            "updated_at": _iso(r.updated_at),
            "review": None if r.due_at is None else _card(r),
        }
        for r in rows
    ]


def _card(row: Any) -> dict[str, Any]:
    return {
        "started_at": _iso(row.card_started_at),
        "last_review": _iso(row.last_review),
        "due_at": _iso(row.due_at),
        "stability_days": row.stability_days,
        "difficulty": row.fsrs_difficulty,
    }


async def _evidence(session: AsyncSession, user_id: UUID) -> list[dict[str, Any]]:
    rows = await session.execute(_EVIDENCE, {"user_id": user_id})
    return [
        {
            "seq": r.seq,
            "concept": r.concept,
            "kind": r.kind,
            "passed": r.passed,
            "occurred_at": _iso(r.occurred_at),
        }
        for r in rows
    ]


async def _notes(session: AsyncSession, user_id: UUID) -> list[dict[str, Any]]:
    rows = await session.execute(_NOTES, {"user_id": user_id})
    return [
        {
            "kind": r.kind,
            "concept": r.concept,
            "payload": dict(r.payload or {}),
            "created_at": _iso(r.created_at),
        }
        for r in rows
    ]


async def _threads(session: AsyncSession, user_id: UUID) -> list[dict[str, Any]]:
    threads = (await session.execute(_THREADS, {"user_id": user_id})).all()
    messages: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    for m in await session.execute(_MESSAGES, {"user_id": user_id}):
        messages[m.thread_id].append(
            {"role": m.role, "content": m.content, "created_at": _iso(m.created_at)}
        )
    return [
        {
            "concept": t.concept,
            "started_at": _iso(t.created_at),
            "messages": messages[t.id],
        }
        for t in threads
    ]


async def _agent_runs(session: AsyncSession, user_id: UUID) -> list[dict[str, Any]]:
    """Each run's route, status, stop reason, answer and cost. Steps are exported separately;
    prompts and the request text are never stored, so they cannot be exported."""
    rows = await session.execute(_AGENT_RUNS, {"user_id": user_id})
    return [
        {
            "route": r.route,
            "status": r.status,
            "stop_reason": r.stop_reason,
            "answer": r.answer,
            "cost_micro_usd": r.cost_micro_usd,
            "created_at": _iso(r.created_at),
            "updated_at": _iso(r.updated_at),
        }
        for r in rows
    ]


async def _agent_steps(session: AsyncSession, user_id: UUID) -> list[dict[str, Any]]:
    """Each model call of a run: which run, its step number, the specialist, the tool it ran (if
    any), the size of the result, tokens, cost and time. The argument and result digests are not
    exported: they are hashes the learner cannot read, and the text is never stored."""
    rows = await session.execute(_AGENT_STEPS, {"user_id": user_id})
    return [
        {
            "run_id": str(s.run_id),
            "step": s.step_no,
            "specialist": s.specialist,
            "tool": s.tool_name,
            "result_chars": s.result_chars,
            "input_tokens": s.input_tokens,
            "output_tokens": s.output_tokens,
            "cost_micro_usd": s.cost_micro_usd,
            "created_at": _iso(s.created_at),
        }
        for s in rows
    ]


async def _study_plans(session: AsyncSession, user_id: UUID) -> list[dict[str, Any]]:
    rows = await session.execute(_STUDY_PLANS, {"user_id": user_id})
    return [
        {
            "goal": p.goal,
            "due_on": _iso(p.due_on),
            "daily_minutes": p.daily_minutes,
            "status": p.status,
            "start_on": _iso(p.start_on),
            "accepted_at": _iso(p.accepted_at),
            "plan": dict(p.plan or {}),
            "created_at": _iso(p.created_at),
        }
        for p in rows
    ]


async def _misconceptions(uow: UnitOfWork) -> list[dict[str, Any]]:
    """The learner's open misconception flags, as `learning` reads them (key point ids only)."""
    session = uow.session
    concept_ids = list(await session.scalars(_EVIDENCE_CONCEPTS, {"user_id": uow.scope.user_id}))
    if not concept_ids:
        return []
    open_flags = await learning.open_misconceptions(uow, concept_ids)
    if not open_flags:
        return []
    names = {
        row.id: row.name for row in await session.execute(_CONCEPT_NAMES, {"ids": list(open_flags)})
    }
    return [
        {"concept": names.get(concept_id), "misconception": flag}
        for concept_id, flags in sorted(open_flags.items(), key=lambda item: str(item[0]))
        for flag in flags
    ]


async def collect(uow: UnitOfWork, *, now: datetime) -> dict[str, list[dict[str, Any]]]:
    """Every section of the archive for the learner who owns `uow`, states as of `now`."""
    session, user_id = uow.session, uow.scope.user_id
    return {
        "account": await _account(session, user_id),
        "topics": await _topics(session, user_id),
        "knowledge_states": await _states(uow, now),
        "evidence_log": await _evidence(session, user_id),
        "episodic_entries": await _notes(session, user_id),
        "tutor_threads": await _threads(session, user_id),
        "misconception_flags": await _misconceptions(uow),
        "agent_runs": await _agent_runs(session, user_id),
        "agent_steps": await _agent_steps(session, user_id),
        "study_plans": await _study_plans(session, user_id),
    }
