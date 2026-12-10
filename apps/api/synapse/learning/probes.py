"""The frontier probe: an optional one-minute check that skips what a learner already knows.

Code chooses: `graph.core.probe` picks 3 to 5 concepts on the learning path where the
learner's knowledge most likely ends, `pick_questions` picks one apply-level multiple-choice
question on each. The questions are asked most advanced first through the ordinary answers route.
A pass records a `probe_answer` on the concept and one explicit `inferred_pass` event on each of
its prerequisites, all through `record_evidence`; the questions on those prerequisites are then
`skipped`. A fail records a failed `probe_answer` and changes no state, so the concepts below stay
open. The learner may skip the probe at any time; what was recorded stays.

Every function takes the caller's `uow` and never commits.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.errors import NotFoundError
from synapse.graph import service as graph
from synapse.identity import service as identity
from synapse.learning import fills, grades, grading, probe_rows, service
from synapse.learning.core import knowledge, questions
from synapse.learning.core import probe as rules
from synapse.learning.core.questions import History, Question
from synapse.learning.errors import ProbeNotReadyError
from synapse.platform.db import UnitOfWork
from synapse.platform.ids import new_id

log = structlog.get_logger("synapse.learning")
tracer = trace.get_tracer("synapse.learning")

# Mixed into the probe id so the probe and a verification of one concept do not pick alike.
_SEED_BASE: Final = 0x5EED

OfferStatus = Literal["preparing", "ready", "active", "taken"]


@dataclass(frozen=True, slots=True)
class Item:
    """One probed concept. `question` is set while it waits to be asked. After a pass,
    `inferred_concept_ids` are the prerequisites the API marked Known; after a fail,
    `opened_concept_ids` are the concepts below it that are still Unknown."""

    concept_id: UUID
    outcome: rules.Outcome
    question: service.ServedQuestion | None
    inferred_concept_ids: tuple[UUID, ...] = ()
    opened_concept_ids: tuple[UUID, ...] = ()


@dataclass(frozen=True, slots=True)
class View:
    id: UUID
    topic_id: UUID
    status: rules.Status
    items: list[Item]


@dataclass(frozen=True, slots=True)
class Offer:
    status: OfferStatus
    ready_concepts: int
    probe: View | None = None


async def _path(
    uow: UnitOfWork, topic_map: graph.TopicMap, *, max_depth: int, now: datetime
) -> graph.LearningPath:
    """The learner's learning path over the topic's map (the rules are in `graph.core`)."""
    states = await service.states_for(uow, [n.id for n in topic_map.nodes], now=now)
    return graph.learning_path(topic_map, states, max_depth=max_depth, now=now)


async def offer(uow: UnitOfWork, topic_id: UUID, *, max_depth: int, now: datetime) -> Offer:
    """What the probe card should say: `preparing` until 3 concepts on the path have checked
    questions, then `ready`; `active` with the open probe; `taken` once one was finished."""
    with tracer.start_as_current_span("learning.probe_offer"):
        user_id = uow.scope.user_id
        topic_map = await graph.topic_map(uow.session, topic_id, user_id)
        active = await probe_rows.active_for_topic(uow.session, user_id, topic_id)
        if active is not None:
            return Offer("active", 0, await _view(uow, active, now=now))
        if await probe_rows.taken(uow.session, user_id, topic_id):
            return Offer("taken", 0)
        if topic_map is None:  # the map is not stored yet
            return Offer("preparing", 0)
        path = await _path(uow, topic_map, max_depth=max_depth, now=now)
        have = await fills.concepts_with_checked_mcq(uow.session, path.order)
        ready = rules.offer_ready(len(have))
        return Offer("ready" if ready else "preparing", len(have))


async def start(
    uow: UnitOfWork, topic_id: UUID, *, key: str, max_depth: int, now: datetime
) -> View:
    """Pick the concepts and their questions and open the probe. A repeated `key` returns the
    first probe. Raises `ProbeNotReadyError` while fewer than 3 concepts have questions."""
    with tracer.start_as_current_span("learning.probe_start"):
        await identity.require_active(uow)
        user_id = uow.scope.user_id
        topic_map = await graph.topic_map(uow.session, topic_id, user_id)
        await probe_rows.lock_topic(uow.session, user_id, topic_id)
        existing = await probe_rows.by_key(uow.session, user_id, key)
        if existing is not None:
            if existing.topic_id != topic_id:
                raise NotFoundError
            return await _view(uow, existing, now=now)
        if topic_map is None:
            raise ProbeNotReadyError
        path = await _path(uow, topic_map, max_depth=max_depth, now=now)
        have = await fills.concepts_with_checked_mcq(uow.session, path.order)
        concepts = graph.pick_probe_concepts(
            path.order, have, shown_depth=path.shown_depth, max_depth=max_depth
        )
        probe_id = new_id()
        chosen: list[tuple[UUID, UUID]] = []
        for concept_id in concepts:
            bank = await fills.bank(uow.session, concept_id)
            picked = _pick(bank, probe_id)
            if picked is not None:
                chosen.append((concept_id, picked))
        if not rules.offer_ready(len(chosen)):
            raise ProbeNotReadyError
        await probe_rows.drop_active(uow.session, user_id, topic_id, now)
        inserted = await probe_rows.insert(
            uow.session, probe_id=probe_id, user_id=user_id, topic_id=topic_id, key=key, now=now
        )
        if not inserted:  # the same key won a race: its probe stands
            winner = await probe_rows.by_key(uow.session, user_id, key)
            if winner is None or winner.topic_id != topic_id:
                raise NotFoundError
            return await _view(uow, winner, now=now)
        for position, (concept_id, question_id) in enumerate(chosen):
            await probe_rows.insert_item(
                uow.session,
                probe_id=probe_id,
                user_id=user_id,
                position=position,
                concept_id=concept_id,
                question_id=question_id,
            )
        log.info("probe_started", probe_id=str(probe_id), concepts=len(chosen))
        return await _reload(uow, probe_id, now=now)


def _pick(bank: list[Question], probe_id: UUID) -> UUID | None:
    """One apply-level multiple-choice question for a concept, chosen by the pure picker."""
    picked = questions.pick_questions(
        bank,
        History(),
        rules.LEVEL_MIX,
        False,  # multiple choice only: graded in code, never pending
        _SEED_BASE ^ (probe_id.int & 0x7FFFFFFF),
        count=1,
    )
    return picked[0].id if picked else None


async def read(uow: UnitOfWork, probe_id: UUID, *, now: datetime) -> View:
    with tracer.start_as_current_span("learning.probe_read"):
        row = await probe_rows.by_id(uow.session, uow.scope.user_id, probe_id)
        if row is None:
            raise NotFoundError
        return await _view(uow, row, now=now)


async def drop(uow: UnitOfWork, probe_id: UUID, *, now: datetime) -> View:
    """ "Skip check": the probe ends; what was recorded stays. Safe to repeat."""
    with tracer.start_as_current_span("learning.probe_drop"):
        user_id = uow.scope.user_id
        row = await probe_rows.by_id(uow.session, user_id, probe_id)
        if row is None:
            raise NotFoundError
        if row.status == "active":
            await probe_rows.set_status(uow.session, user_id, probe_id, status="dropped", now=now)
            log.info("probe_dropped", probe_id=str(probe_id))
        return await _reload(uow, probe_id, now=now)


async def answer(
    uow: UnitOfWork,
    probe_id: UUID,
    *,
    question_id: UUID,
    selected_index: int,
    key: str,
    now: datetime,
    sure: bool = False,
) -> grading.Graded:
    """Answer a probe question through the grading path (a `probe_answer` is recorded). A pass also
    records an `inferred_pass` on each prerequisite and skips the questions it makes unnecessary.
    `sure` is the learner's confidence tag (a wrong sure answer opens a misconception flag).
    Raises `NotFoundError` for a probe that is not the caller's or a question not waiting in it."""
    with tracer.start_as_current_span("learning.probe_answer"):
        user_id = uow.scope.user_id
        row = await probe_rows.by_id(uow.session, user_id, probe_id)
        if row is None:
            raise NotFoundError
        items = await probe_rows.items(uow.session, user_id, probe_id)
        item = next((i for i in items if i.question_id == question_id), None)
        if item is None:
            raise NotFoundError
        if row.status != "active" or item.outcome != "pending":
            replay = await grades.answer_by_key(uow.session, user_id, key)
            if replay is None:  # not a retry of the answer that settled it
                raise NotFoundError
            return grading.Graded(replay[0], replay[1], replay[2])
        graded = await grading.submit_mcq(
            uow,
            question_id=question_id,
            selected_index=selected_index,
            key=key,
            now=now,
            evidence="probe",
            sure=sure,
        )
        if graded.passed:
            await _record_pass(uow, row, items, item, key=key, now=now)
        else:
            await probe_rows.set_outcome(uow.session, user_id, probe_id, item.concept_id, "failed")
            log.info("probe_answer_failed")
        await _finish_if_done(uow, row, now=now)
        return graded


async def _record_pass(
    uow: UnitOfWork,
    row: probe_rows.Row,
    items: list[probe_rows.ItemRow],
    item: probe_rows.ItemRow,
    *,
    key: str,
    now: datetime,
) -> None:
    """One explicit `inferred_pass` event per prerequisite (through `record_evidence`), then the
    outcome of this question and the skipped ones."""
    user_id = uow.scope.user_id
    below = await _closure(uow, item.concept_id)
    for prerequisite in sorted(below, key=str):
        await service.record_evidence(
            uow,
            service.InferredPass(prerequisite, f"probe:{key}:inferred:{prerequisite}", now),
            now=now,
        )
    await probe_rows.set_outcome(uow.session, user_id, row.id, item.concept_id, "passed")
    pending = [i.concept_id for i in items if i.outcome == "pending" and i is not item]
    for concept_id in rules.skipped_after_pass(pending, below):
        await probe_rows.set_outcome(uow.session, user_id, row.id, concept_id, "skipped")
    log.info("probe_answer_passed", inferred=len(below))


async def _finish_if_done(uow: UnitOfWork, row: probe_rows.Row, *, now: datetime) -> None:
    user_id = uow.scope.user_id
    items = await probe_rows.items(uow.session, user_id, row.id)
    outcomes: list[rules.Outcome] = [i.outcome for i in items]  # type: ignore[misc]
    if rules.is_finished(outcomes):
        await probe_rows.set_status(uow.session, user_id, row.id, status="done", now=now)
        log.info("probe_done", probe_id=str(row.id))


async def _closure(uow: UnitOfWork, concept_id: UUID) -> frozenset[UUID]:
    prerequisites = await graph.prerequisites_of(uow.session, concept_id)
    return knowledge.prerequisite_closure(concept_id, prerequisites)


async def _reload(uow: UnitOfWork, probe_id: UUID, *, now: datetime) -> View:
    row = await probe_rows.by_id(uow.session, uow.scope.user_id, probe_id)
    if row is None:
        raise NotFoundError
    return await _view(uow, row, now=now)


async def _view(uow: UnitOfWork, row: probe_rows.Row, *, now: datetime) -> View:
    user_id = uow.scope.user_id
    stored = await probe_rows.items(uow.session, user_id, row.id)
    pending_ids = [i.question_id for i in stored if i.outcome == "pending"]
    stems = await fills.stems(uow.session, pending_ids) if pending_ids else {}
    bank_by_id = {}
    for item in stored:
        if item.outcome == "pending":
            for q in await fills.bank(uow.session, item.concept_id):
                bank_by_id[q.id] = q
    items: list[Item] = []
    for item in stored:
        outcome: rules.Outcome = item.outcome  # type: ignore[assignment]
        question = None
        if outcome == "pending" and item.question_id in stems and item.question_id in bank_by_id:
            q = bank_by_id[item.question_id]
            stem = stems[q.id]
            question = service.ServedQuestion(
                q.id, q.level, q.kind, stem.stem, stem.options, q.key_point_ids
            )
        inferred: tuple[UUID, ...] = ()
        opened: tuple[UUID, ...] = ()
        if outcome in ("passed", "failed"):
            below = await _closure(uow, item.concept_id)
            if outcome == "passed":
                inferred = tuple(sorted(below, key=str))
            else:
                states = await service.states_for(uow, list(below), now=now)
                known = [c for c, state in states.items() if state != knowledge.UNKNOWN]
                opened = tuple(rules.opened_after_fail(below, known))
        items.append(Item(item.concept_id, outcome, question, inferred, opened))
    return View(row.id, row.topic_id, row.status, items)  # type: ignore[arg-type]
