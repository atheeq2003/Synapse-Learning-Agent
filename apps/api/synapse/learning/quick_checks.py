"""Quick check: "Check me" on a concept. Three to five multiple-choice questions, one minute.

The questions come from `pick_questions` (through `service.serve_questions`), never repeat the
previous quick check's questions on the concept, and cover recall, apply and transfer. Each answer
goes through the ordinary grading path with the difficulty of its level, so it writes one strong
`check_answer` event through `record_evidence`. This module only tracks progress.

Decision for skipping: leaving a check (`drop`) ends it and changes nothing by itself. Answers that
were already graded stay as evidence, unanswered questions add nothing, and the state is what the
mastery rules give the evidence on the log. The summary reports the state the check started in and
the state now, so the map can show a change.

Every function takes the caller's `uow` and never commits.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.errors import NotFoundError
from synapse.graph import service as graph
from synapse.identity import service as identity
from synapse.learning import fills, grades, grading, quick_check_rows, service
from synapse.learning.core import quick_check
from synapse.learning.core.knowledge import EffectiveState
from synapse.learning.core.questions import History
from synapse.learning.errors import QuickCheckClosedError
from synapse.platform.db import UnitOfWork
from synapse.platform.ids import new_id

log = structlog.get_logger("synapse.learning")
tracer = trace.get_tracer("synapse.learning")


@dataclass(frozen=True, slots=True)
class Item:
    """One question of the check. `passed` is None until it has a graded answer."""

    question: service.ServedQuestion
    passed: bool | None


@dataclass(frozen=True, slots=True)
class View:
    id: UUID
    concept_id: UUID
    status: quick_check.Status
    items: list[Item]
    start_state: EffectiveState
    state: EffectiveState
    score: float | None  # 0 to 1, two decimals; None while the concept is Unknown
    fill_id: UUID | None = None  # a fill this call created: send its message after commit

    @property
    def changed(self) -> bool:
        return quick_check.state_changed(self.start_state, self.state)

    @property
    def position(self) -> int:
        return quick_check.position(sum(i.passed is not None for i in self.items), len(self.items))


async def _require_concept(uow: UnitOfWork, concept_id: UUID) -> UUID:
    resolved = await graph.resolve_concept(uow.session, concept_id)
    if await graph.concept_words(uow.session, resolved) is None:
        raise NotFoundError
    return resolved


async def _serve(
    uow: UnitOfWork,
    *,
    check_id: UUID,
    concept_id: UUID,
    now: datetime,
    traceparent: str | None,
    request_id: str | None,
) -> service.Served:
    previous = await quick_check_rows.previous_question_ids(
        uow.session, uow.scope.user_id, concept_id
    )
    open_keys = (await service.open_misconceptions(uow, [concept_id])).get(concept_id, ())
    return await service.serve_questions(
        uow,
        concept_id=concept_id,
        history=History(previous_attempt=previous, open_key_points=open_keys),
        level_mix=quick_check.LEVEL_MIX,
        # Quick checks are graded in code, so only multiple-choice questions are served.
        llm_available=False,
        seed=quick_check.seed_for(check_id),
        count=quick_check.COUNT,
        now=now,
        traceparent=traceparent,
        request_id=request_id,
    )


async def _activate(
    uow: UnitOfWork, row: quick_check_rows.Row, question_ids: list[UUID], now: datetime
) -> None:
    await quick_check_rows.insert_items(uow.session, uow.scope.user_id, row.id, question_ids)
    await quick_check_rows.set_status(
        uow.session, uow.scope.user_id, row.id, status="active", now=now
    )


async def start(
    uow: UnitOfWork,
    concept_id: UUID,
    *,
    key: str,
    now: datetime,
    traceparent: str | None,
    request_id: str | None,
) -> View:
    """Start a quick check on a concept. A repeated `key` returns the first check. A starting
    check starts `preparing` when the concept has too few checked questions yet (and asks for a
    fill); `GET` looks again."""
    with tracer.start_as_current_span("learning.quick_check_start"):
        await identity.require_active(uow)
        user_id = uow.scope.user_id
        concept_id = await _require_concept(uow, concept_id)
        await quick_check_rows.lock_concept(uow.session, user_id, concept_id)
        existing = await quick_check_rows.by_key(uow.session, user_id, key)
        if existing is not None:
            if existing.concept_id != concept_id:  # the key was used for another concept
                raise NotFoundError
            return await _view(uow, existing, now=now)
        await quick_check_rows.drop_open(uow.session, user_id, concept_id, now)
        start_state = (await service.states_for(uow, [concept_id], now=now))[concept_id]
        check_id = new_id()
        served = await _serve(
            uow,
            check_id=check_id,
            concept_id=concept_id,
            now=now,
            traceparent=traceparent,
            request_id=request_id,
        )
        ids = [q.id for q in served.questions]
        ready = quick_check.ready(len(ids))
        inserted = await quick_check_rows.insert(
            uow.session,
            check_id=check_id,
            user_id=user_id,
            concept_id=concept_id,
            status="active" if ready else "preparing",
            start_state=start_state,
            key=key,
            now=now,
        )
        if not inserted:  # the same key won a race: its check stands
            winner = await quick_check_rows.by_key(uow.session, user_id, key)
            if winner is None or winner.concept_id != concept_id:
                raise NotFoundError
            return await _view(uow, winner, now=now)
        if ready:
            await quick_check_rows.insert_items(uow.session, user_id, check_id, ids)
        log.info("quick_check_started", ready=ready, questions=len(ids))
        row = await quick_check_rows.by_id(uow.session, user_id, check_id)
        if row is None:  # the row was just written under the same user: never
            raise RuntimeError("quick check vanished after insert")
        return await _view(uow, row, now=now, fill_id=served.fill_id)


async def read(
    uow: UnitOfWork,
    check_id: UUID,
    *,
    now: datetime,
    traceparent: str | None,
    request_id: str | None,
) -> View:
    """The check now. A `preparing` one looks for questions again (and asks for a fill)."""
    with tracer.start_as_current_span("learning.quick_check_read"):
        user_id = uow.scope.user_id
        row = await quick_check_rows.by_id(uow.session, user_id, check_id)
        if row is None:
            raise NotFoundError
        if row.status != "preparing":
            return await _view(uow, row, now=now)
        # Two polls at once must not both activate the check: one waits, then sees it active.
        await quick_check_rows.lock_concept(uow.session, user_id, row.concept_id)
        row = await quick_check_rows.by_id(uow.session, user_id, check_id) or row
        if row.status != "preparing":
            return await _view(uow, row, now=now)
        served = await _serve(
            uow,
            check_id=row.id,
            concept_id=row.concept_id,
            now=now,
            traceparent=traceparent,
            request_id=request_id,
        )
        ids = [q.id for q in served.questions]
        if quick_check.ready(len(ids)):
            await _activate(uow, row, ids, now)
            row = await quick_check_rows.by_id(uow.session, user_id, check_id) or row
        return await _view(uow, row, now=now, fill_id=served.fill_id)


async def answer(
    uow: UnitOfWork,
    check_id: UUID,
    *,
    question_id: UUID,
    selected_index: int,
    key: str,
    sure: bool,
    now: datetime,
) -> tuple[bool, View]:
    """Grade one question of the check. A repeated answer to a question already graded returns
    its stored result and writes nothing. Raises `NotFoundError` for a check or question that is
    not the caller's, and `QuickCheckClosedError` when the check is not active any more."""
    with tracer.start_as_current_span("learning.quick_check_answer"):
        user_id = uow.scope.user_id
        row = await quick_check_rows.by_id(uow.session, user_id, check_id)
        if row is None:
            raise NotFoundError
        # One answer, skip or start at a time per concept: the reads below see the grades already
        # written, so two answers to the same question cannot both be graded.
        await quick_check_rows.lock_concept(uow.session, user_id, row.concept_id)
        row = await quick_check_rows.by_id(uow.session, user_id, check_id) or row
        stored = await quick_check_rows.items(uow.session, user_id, row.id)
        item = next((i for i in stored if i.question_id == question_id), None)
        if item is None:
            raise NotFoundError
        if item.passed is not None:
            return item.passed, await _view(uow, row, now=now)
        if row.status != "active":
            raise QuickCheckClosedError
        question = await grades.question(uow.session, question_id)
        if question is None:
            raise NotFoundError
        graded = await grading.submit_mcq(
            uow,
            question_id=question_id,
            selected_index=selected_index,
            key=key,
            now=now,
            evidence="quick",
            sure=sure,
            difficulty=quick_check.difficulty_for(question.level),
        )
        await quick_check_rows.set_result(uow.session, user_id, row.id, question_id, graded.passed)
        results = [graded.passed if i.question_id == question_id else i.passed for i in stored]
        if quick_check.is_complete(results):
            await quick_check_rows.set_status(uow.session, user_id, row.id, status="done", now=now)
            log.info("quick_check_done", questions=len(stored))
        row = await quick_check_rows.by_id(uow.session, user_id, row.id) or row
        return graded.passed, await _view(uow, row, now=now)


async def drop(uow: UnitOfWork, check_id: UUID, *, now: datetime) -> View:
    """Skip or leave the check. It ends; answers already graded stay. Safe to repeat."""
    with tracer.start_as_current_span("learning.quick_check_drop"):
        user_id = uow.scope.user_id
        row = await quick_check_rows.by_id(uow.session, user_id, check_id)
        if row is None:
            raise NotFoundError
        await quick_check_rows.lock_concept(uow.session, user_id, row.concept_id)
        row = await quick_check_rows.by_id(uow.session, user_id, check_id) or row
        if row.status in ("preparing", "active"):
            await quick_check_rows.set_status(
                uow.session, user_id, row.id, status="dropped", now=now
            )
            log.info("quick_check_dropped")
            row = await quick_check_rows.by_id(uow.session, user_id, row.id) or row
        return await _view(uow, row, now=now)


async def _view(
    uow: UnitOfWork, row: quick_check_rows.Row, *, now: datetime, fill_id: UUID | None = None
) -> View:
    user_id = uow.scope.user_id
    stored = await quick_check_rows.items(uow.session, user_id, row.id)
    ids = [i.question_id for i in stored]
    bank = {q.id: q for q in await fills.bank(uow.session, row.concept_id)} if ids else {}
    stems = await fills.stems(uow.session, ids) if ids else {}
    items: list[Item] = []
    for stored_item in stored:
        q = bank.get(stored_item.question_id)
        if q is None or q.id not in stems:
            continue
        stem = stems[q.id]
        question = service.ServedQuestion(
            q.id, q.level, q.kind, stem.stem, stem.options, q.key_point_ids
        )
        items.append(Item(question, stored_item.passed))
    states = await service.states_for(uow, [row.concept_id], now=now)
    scores = await service.scores_for(uow, [row.concept_id], now=now)
    return View(
        id=row.id,
        concept_id=row.concept_id,
        status=row.status,  # type: ignore[arg-type]  # the table's check constraint
        items=items,
        start_state=row.start_state,  # type: ignore[arg-type]  # the table's check constraint
        state=states[row.concept_id],
        score=scores.get(row.concept_id),
        fill_id=fill_id,
    )
