"""Verification: the 2 questions that follow "I know this", and "I don't know this".

"I know this" records a `self_report` event (a weak prior: the state does not change) and picks
two checked questions with the pure `pick_questions`. With too few checked questions the
verification is `preparing` and a fill is asked for. The answers are the ordinary answers
(`learning.grading`), which write evidence through `record_evidence`; this module only tracks
progress. "I don't know this" records the negative self-report: the concept is Unknown at once.
A verification the learner skips, replaces or leaves idle is dropped and changes no state.

Every function takes the caller's `uow` and never commits.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.errors import NotFoundError
from synapse.graph import service as graph
from synapse.learning import fills, service, verification_rows
from synapse.learning.core import verification
from synapse.learning.core.knowledge import EffectiveState
from synapse.learning.core.questions import History
from synapse.learning.core.verification import Status
from synapse.platform.db import UnitOfWork
from synapse.platform.ids import new_id

log = structlog.get_logger("synapse.learning")
tracer = trace.get_tracer("synapse.learning")


@dataclass(frozen=True, slots=True)
class Item:
    """One asked question and whether it has a graded answer yet."""

    question: service.ServedQuestion
    answered: bool


@dataclass(frozen=True, slots=True)
class View:
    id: UUID
    concept_id: UUID
    status: Status
    chip: str | None
    items: list[Item]
    fill_id: UUID | None = None  # a fill this call created: send its message after commit


@dataclass(frozen=True, slots=True)
class Unknown:
    concept_id: UUID
    state: EffectiveState


async def _require_concept(uow: UnitOfWork, concept_id: UUID) -> UUID:
    resolved = await graph.resolve_concept(uow.session, concept_id)
    if await graph.concept_words(uow.session, resolved) is None:
        raise NotFoundError
    return resolved


def _status(row: verification_rows.Row) -> Status:
    return row.status  # type: ignore[return-value]  # the table's check constraint


async def _items(uow: UnitOfWork, row: verification_rows.Row, answered: set[UUID]) -> list[Item]:
    ids = list(row.question_ids)
    if not ids:
        return []
    bank = {q.id: q for q in await fills.bank(uow.session, row.concept_id)}
    stems = await fills.stems(uow.session, ids)
    return [
        Item(
            service.ServedQuestion(
                q.id, q.level, q.kind, stems[q.id].stem, stems[q.id].options, q.key_point_ids
            ),
            q.id in answered,
        )
        for q in (bank.get(i) for i in ids)
        if q is not None and q.id in stems
    ]


async def _view(uow: UnitOfWork, row: verification_rows.Row, fill_id: UUID | None = None) -> View:
    answered = (
        await verification_rows.answered(
            uow.session, uow.scope.user_id, list(row.question_ids), row.created_at
        )
        if row.question_ids
        else set()
    )
    items = await _items(uow, row, answered)
    status = _status(row)
    return View(row.id, row.concept_id, status, verification.chip(status), items, fill_id)


async def _serve(
    uow: UnitOfWork,
    *,
    verification_id: UUID,
    concept_id: UUID,
    llm_available: bool,
    now: datetime,
    traceparent: str | None,
    request_id: str | None,
) -> service.Served:
    previous = await verification_rows.previous_question_ids(
        uow.session, uow.scope.user_id, concept_id
    )
    # An open misconception flag on the concept: the picker serves its key point first.
    open_keys = (await service.open_misconceptions(uow, [concept_id])).get(concept_id, ())
    return await service.serve_questions(
        uow,
        concept_id=concept_id,
        history=History(previous_attempt=previous, open_key_points=open_keys),
        level_mix=verification.LEVEL_MIX,
        llm_available=llm_available,
        seed=verification.seed_for(verification_id),
        count=verification.QUESTION_COUNT,
        now=now,
        traceparent=traceparent,
        request_id=request_id,
    )


async def know(
    uow: UnitOfWork,
    *,
    concept_id: UUID,
    key: str,
    llm_available: bool,
    now: datetime,
    traceparent: str | None,
    request_id: str | None,
) -> View:
    """ "I know this": the self-report, then a verification. A repeated `key` returns the first."""
    with tracer.start_as_current_span("learning.verification_start"):
        user_id = uow.scope.user_id
        concept_id = await _require_concept(uow, concept_id)
        # One start or "don't know" per (user, concept) at a time: the open-verification index and
        # the key replay below both rely on it.
        await verification_rows.lock_concept(uow.session, user_id, concept_id)
        existing = await verification_rows.by_key(uow.session, user_id, key)
        if existing is not None:
            if existing.concept_id != concept_id:  # the key was used for another concept
                raise NotFoundError
            return await _view(uow, existing)
        await verification_rows.drop_open(uow.session, user_id, concept_id, now)
        recorded = await service.record_evidence(
            uow,
            service.SelfReport(concept_id, True, f"self_report:know:{key}", now),
            now=now,
        )
        verification_id = new_id()
        served = await _serve(
            uow,
            verification_id=verification_id,
            concept_id=concept_id,
            llm_available=llm_available,
            now=now,
            traceparent=traceparent,
            request_id=request_id,
        )
        ids = [q.id for q in served.questions]
        ready = verification.ready(ids)
        inserted = await verification_rows.insert(
            uow.session,
            verification_id=verification_id,
            user_id=user_id,
            concept_id=concept_id,
            status="verifying" if ready else "preparing",
            question_ids=ids if ready else [],
            seq=recorded.seq,
            key=key,
            now=now,
        )
        if not inserted:  # the same key won a race on another concept: its result stands
            winner = await verification_rows.by_key(uow.session, user_id, key)
            if winner is None or winner.concept_id != concept_id:
                raise NotFoundError
            return await _view(uow, winner)
        log.info("verification_started", verification_id=str(verification_id), ready=ready)
        row = await verification_rows.by_id(uow.session, user_id, verification_id)
        if row is None:  # the row was just written under the same user: never
            raise RuntimeError("verification vanished after insert")
        return await _view(uow, row, served.fill_id)


async def read(
    uow: UnitOfWork,
    verification_id: UUID,
    *,
    llm_available: bool,
    now: datetime,
    traceparent: str | None,
    request_id: str | None,
) -> View:
    """The verification now. An idle one is dropped; a `preparing` one looks for questions again
    (and asks for a fill); a `verifying` one whose questions all have graded answers is `done`."""
    with tracer.start_as_current_span("learning.verification_read"):
        user_id = uow.scope.user_id
        row = await verification_rows.by_id(uow.session, user_id, verification_id)
        if row is None:
            raise NotFoundError
        status = _status(row)
        if status in ("done", "dropped"):
            return await _view(uow, row)
        # Idle means no activity: the last status change or the last answer, whichever is later.
        last_answer = (
            await verification_rows.last_answer_at(
                uow.session, user_id, list(row.question_ids), row.created_at
            )
            if row.question_ids
            else None
        )
        if verification.is_idle(max(row.updated_at, last_answer or row.updated_at), now):
            await verification_rows.set_status(
                uow.session,
                user_id,
                row.id,
                status="dropped",
                question_ids=list(row.question_ids),
                now=now,
            )
            log.info("verification_dropped", verification_id=str(row.id), reason="idle")
            return await _reload(uow, row.id)
        fill_id: UUID | None = None
        if status == "preparing":
            served = await _serve(
                uow,
                verification_id=row.id,
                concept_id=row.concept_id,
                llm_available=llm_available,
                now=now,
                traceparent=traceparent,
                request_id=request_id,
            )
            fill_id = served.fill_id
            ids = [q.id for q in served.questions]
            if verification.ready(ids):
                await verification_rows.set_status(
                    uow.session, user_id, row.id, status="verifying", question_ids=ids, now=now
                )
                return await _reload(uow, row.id, fill_id)
            return await _view(uow, row, fill_id)
        answered = await verification_rows.answered(
            uow.session, user_id, list(row.question_ids), row.created_at
        )
        if verification.is_complete(row.question_ids, answered):
            await verification_rows.set_status(
                uow.session,
                user_id,
                row.id,
                status="done",
                question_ids=list(row.question_ids),
                now=now,
            )
            log.info("verification_done", verification_id=str(row.id))
            return await _reload(uow, row.id)
        return await _view(uow, row)


async def _reload(uow: UnitOfWork, verification_id: UUID, fill_id: UUID | None = None) -> View:
    row = await verification_rows.by_id(uow.session, uow.scope.user_id, verification_id)
    if row is None:
        raise NotFoundError
    return await _view(uow, row, fill_id)


async def drop(uow: UnitOfWork, verification_id: UUID, *, now: datetime) -> View:
    """ "Skip check" or leaving: the verification ends and no state changes. Safe to repeat."""
    with tracer.start_as_current_span("learning.verification_drop"):
        user_id = uow.scope.user_id
        row = await verification_rows.by_id(uow.session, user_id, verification_id)
        if row is None:
            raise NotFoundError
        if _status(row) in ("preparing", "verifying"):
            await verification_rows.set_status(
                uow.session,
                user_id,
                row.id,
                status="dropped",
                question_ids=list(row.question_ids),
                now=now,
            )
            log.info("verification_dropped", verification_id=str(row.id), reason="skipped")
        return await _reload(uow, row.id)


async def dont_know(uow: UnitOfWork, *, concept_id: UUID, key: str, now: datetime) -> Unknown:
    """ "I don't know this": the negative self-report; the concept is Unknown (back on the path)
    at once, and any verification of it ends. A repeated `key` adds nothing."""
    with tracer.start_as_current_span("learning.dont_know"):
        user_id = uow.scope.user_id
        concept_id = await _require_concept(uow, concept_id)
        await verification_rows.lock_concept(uow.session, user_id, concept_id)
        recorded = await service.record_evidence(
            uow, service.SelfReport(concept_id, False, f"self_report:dont_know:{key}", now), now=now
        )
        if not recorded.duplicate:  # a replayed key must not end a newer verification
            await verification_rows.drop_open(uow.session, user_id, concept_id, now)
        log.info("dont_know", duplicate=recorded.duplicate)
        states = await service.states_for(uow, [concept_id], now=now)
        return Unknown(concept_id, states[concept_id])
