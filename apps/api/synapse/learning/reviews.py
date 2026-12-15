"""The review session (`/review`): the due reviews, each with one checked question, and the answer
to one of them. No new model call is made to build a session. Grading uses the question's checked
rubric; when grading cannot run (the breaker is open, the learner's budget is spent, or no model is
configured) only multiple-choice questions are served.

A review answer goes through the ordinary grading path with the `review` evidence kind, so
`record_evidence` reschedules the concept's card in the same transaction. A concept is reviewed only
while its card is due: a repeated request with the same key returns its first result, anything else
on a concept that is not due is refused. Every function takes the caller's `uow` and never commits.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.errors import NotFoundError
from synapse.graph import service as graph
from synapse.identity import service as identity
from synapse.learning import fills, grades, grading, repository, service
from synapse.learning.core import reviews as plan_rules
from synapse.learning.core.knowledge import EffectiveState
from synapse.learning.core.questions import History, Question
from synapse.learning.core.questions import pick_questions as pick
from synapse.learning.core.scheduling import Card
from synapse.learning.errors import GraderUnavailableError, ReviewNotDueError
from synapse.platform.db import UnitOfWork
from synapse.platform.llm.gateway import LlmGateway

log = structlog.get_logger("synapse.learning")
tracer = trace.get_tracer("synapse.learning")


@dataclass(frozen=True, slots=True)
class Capacity:
    """Whether grading can run for this request, and when it can next, if it cannot."""

    grading: bool
    resets_on: date | None


@dataclass(frozen=True, slots=True)
class SessionItem:
    concept_id: UUID
    concept_name: str
    topic_name: str | None
    days_since_review: int
    start_state: EffectiveState
    question: service.ServedQuestion


@dataclass(frozen=True, slots=True)
class Session:
    due_total: int
    items: list[SessionItem]
    left_out: int  # due, with no question that can be served now: they stay due
    cap: int
    capacity: Capacity
    next_due_at: datetime | None


@dataclass(frozen=True, slots=True)
class Summary:
    due: int
    next_due_at: datetime | None


@dataclass(frozen=True, slots=True)
class Answered:
    answer_id: UUID
    status: Literal["graded", "pending", "failed"]
    passed: bool | None
    state: EffectiveState


async def _current_cards(uow: UnitOfWork) -> dict[UUID, Card]:
    """The learner's cards by the concept each id resolves to. An id merged into another is read
    as the surviving concept; of two cards on one concept, the one reviewed last counts."""
    stored = await repository.cards(uow.session, uow.scope.user_id)
    if not stored:
        return {}
    survivors = await graph.resolve_many(uow.session, list(stored))
    current: dict[UUID, Card] = {}
    for concept_id, card in stored.items():
        survivor = survivors[concept_id]
        if survivor not in current or card.last_review > current[survivor].last_review:
            current[survivor] = card
    return current


def _next_due(cards: dict[UUID, Card], now: datetime) -> datetime | None:
    later = [card.due_at for card in cards.values() if card.due_at > now]
    return min(later) if later else None


async def summary(uow: UnitOfWork, *, now: datetime) -> Summary:
    """How many reviews are due now, and when the next one falls due."""
    with tracer.start_as_current_span("learning.review_summary"):
        await identity.require_active(uow)
        cards = await _current_cards(uow)
        due = sum(1 for card in cards.values() if card.due_at <= now)
        return Summary(due, _next_due(cards, now))


async def due_concepts(uow: UnitOfWork, *, now: datetime, limit: int) -> list[UUID]:
    """The concepts whose review is due now, most overdue first, at most `limit` (read only)."""
    with tracer.start_as_current_span("learning.due_concepts"):
        await identity.require_active(uow)
        cards = await _current_cards(uow)
        due = sorted(
            (card.due_at, concept_id) for concept_id, card in cards.items() if card.due_at <= now
        )
        return [concept_id for _, concept_id in due[:limit]]


async def due_times(uow: UnitOfWork) -> dict[UUID, datetime]:
    """When each of the learner's current review cards falls due (read only). A concept with no card
    yet is not in the result."""
    with tracer.start_as_current_span("learning.review_due_times"):
        await identity.require_active(uow)
        cards = await _current_cards(uow)
        return {concept_id: card.due_at for concept_id, card in cards.items()}


async def session(uow: UnitOfWork, *, now: datetime, capacity: Capacity) -> Session:
    """The session now: the most overdue due reviews that have a question to serve, at most the
    cap. Each item holds one checked question, chosen so it is not the question of the last
    review of that concept when the bank allows it."""
    with tracer.start_as_current_span("learning.review_session"):
        await identity.require_active(uow)
        user_id = uow.scope.user_id
        cards = await _current_cards(uow)
        due = [
            plan_rules.Due(concept_id, card.due_at, card.last_review)
            for concept_id, card in cards.items()
            if card.due_at <= now
        ]
        servable = await fills.concepts_with_checked(
            uow.session, [d.concept_id for d in due], mcq_only=not capacity.grading
        )
        chosen = plan_rules.plan(due, servable)
        items: list[SessionItem] = []
        skipped = 0
        if chosen.served:
            items, skipped = await _items(uow, user_id, chosen.served, cards, now, capacity)
        log.info("review_session_built", served=len(items), due=chosen.due_total)
        return Session(
            due_total=chosen.due_total,
            items=items,
            left_out=chosen.left_out + skipped,
            cap=plan_rules.SESSION_CAP,
            capacity=capacity,
            next_due_at=_next_due(cards, now),
        )


@dataclass(frozen=True, slots=True)
class RefreshOffer:
    """A weak prerequisite of the concept being opened, offered for a refresh review."""

    concept_id: UUID
    concept_name: str
    state: EffectiveState


async def refresh_item(
    uow: UnitOfWork, concept_id: UUID, *, now: datetime, capacity: Capacity
) -> SessionItem | None:
    """The one review of a concept for a refresh: its question, when its card is due, nothing about
    it is waiting for a grade, and a question can be served now. None otherwise. One item only: the
    first graded answer reschedules the card, so a second would be refused as not due. Read only."""
    with tracer.start_as_current_span("learning.refresh_item"):
        await identity.require_active(uow)
        resolved = await graph.resolve_existing_concept(uow.session, concept_id)
        cards = await _current_cards(uow)
        card = cards.get(resolved)
        if card is None or card.due_at > now:
            return None
        if await grades.review_waiting(uow.session, uow.scope.user_id, resolved):
            return None
        servable = await fills.concepts_with_checked(
            uow.session, [resolved], mcq_only=not capacity.grading
        )
        if resolved not in servable:
            return None
        items, _ = await _items(uow, uow.scope.user_id, (resolved,), cards, now, capacity)
        return items[0] if items else None


async def refresh_offer(
    uow: UnitOfWork,
    concept_id: UUID,
    *,
    now: datetime,
    capacity: Capacity,
    threshold: int,
) -> RefreshOffer | None:
    """The weak prerequisite to offer before the concept starts: the earliest on the path that has
    a refresh item now. None when no weak prerequisite can be refreshed. Read only."""
    with tracer.start_as_current_span("learning.refresh_offer"):
        weak = await service.weak_prerequisites(uow, concept_id, now=now, threshold=threshold)
        for candidate in weak:
            words = await graph.concept_words(uow.session, candidate.concept_id)
            if words is None:
                continue
            if await refresh_item(uow, candidate.concept_id, now=now, capacity=capacity) is None:
                continue
            log.info("refresh_offered", state=candidate.state)
            return RefreshOffer(candidate.concept_id, words[0], candidate.state)
        return None


async def _items(
    uow: UnitOfWork,
    user_id: UUID,
    served: tuple[UUID, ...],
    cards: dict[UUID, Card],
    now: datetime,
    capacity: Capacity,
) -> tuple[list[SessionItem], int]:
    """The items for the served concepts, and how many of them had no question to serve after all
    (they stay due and count as left out). Reads are batched: no query per concept."""
    states = await service.states_for(uow, served, now=now)
    topics = await graph.topics_holding(uow, served)
    banks = await fills.banks(uow.session, served)
    previous = await repository.last_review_questions(uow.session, user_id, served)
    picks: dict[UUID, Question] = {}
    for concept_id in served:
        card = cards[concept_id]
        seed = plan_rules.seed_for(concept_id, card.last_review)
        bank = banks[concept_id]
        last = previous.get(concept_id)
        picked = pick(
            bank,
            History(previous_attempt=frozenset() if last is None else frozenset({last})),
            plan_rules.level_mix(seed),
            capacity.grading,
            seed,
            count=1,
        ) or pick(bank, History(), plan_rules.level_mix(seed), capacity.grading, seed, count=1)
        if picked:
            picks[concept_id] = picked[0]
    stems = await fills.stems(uow.session, [q.id for q in picks.values()])
    items: list[SessionItem] = []
    skipped = 0
    for concept_id in served:
        q = picks.get(concept_id)
        words = await graph.concept_words(uow.session, concept_id)
        if q is None or q.id not in stems or words is None:
            skipped += 1  # cannot happen for a servable concept; never serve a half item
            continue
        stem = stems[q.id]
        question = service.ServedQuestion(
            q.id, q.level, q.kind, stem.stem, stem.options, q.key_point_ids
        )
        items.append(
            SessionItem(
                concept_id=concept_id,
                concept_name=words[0],
                topic_name=topics[concept_id][0].name if topics.get(concept_id) else None,
                days_since_review=plan_rules.days_since(cards[concept_id].last_review, now),
                start_state=states[concept_id],
                question=question,
            )
        )
    return items, skipped


async def answer(
    uow: UnitOfWork,
    *,
    concept_id: UUID,
    question_id: UUID,
    key: str,
    selected_index: int | None,
    text: str | None,
    sure: bool,
    now: datetime,
    gateway: LlmGateway | None,
    traceparent: str | None,
    request_id: str | None,
) -> Answered:
    """Grade one review. A repeated `key` returns the first result and writes nothing. Otherwise
    the concept must be due now with no review of it still waiting for its grade, and the question
    a checked question of it. 404 when the concept or question is not there for the caller, 409
    `review_not_due` when the concept is not due or a review of it is still waiting."""
    with tracer.start_as_current_span("learning.review_answer"):
        await identity.require_active(uow)
        # One answer at a time per learner: the due check below sees the reviews already written.
        await service.hold_writer_lock(uow)
        prior = await grading.answered_before(uow, key)
        if prior is None:
            resolved = await graph.resolve_concept(uow.session, concept_id)
            if await graph.concept_words(uow.session, resolved) is None:
                raise NotFoundError
            card = (await _current_cards(uow)).get(resolved)
            waiting = await grades.review_waiting(uow.session, uow.scope.user_id, resolved)
            if card is None or card.due_at > now or waiting:
                raise ReviewNotDueError
            bank = await fills.bank(uow.session, resolved)
            if question_id not in {q.id for q in bank}:
                raise NotFoundError
        answered_passed: bool | None
        if selected_index is not None:
            graded = await grading.submit_mcq(
                uow,
                question_id=question_id,
                selected_index=selected_index,
                key=key,
                now=now,
                evidence="review",
                sure=sure,
            )
            status: Literal["graded", "pending", "failed"] = "graded"
            answer_id, answered_passed = graded.answer_id, graded.passed
        else:
            if gateway is None:  # no model configured: a free-text answer cannot be graded
                raise GraderUnavailableError
            outcome = await grading.submit_free_text(
                uow,
                gateway,
                question_id=question_id,
                text=text or "",
                key=key,
                now=now,
                traceparent=traceparent,
                request_id=request_id,
                sure=sure,
                evidence="review",
            )
            status = outcome.status
            answer_id = outcome.answer_id
            answered_passed = outcome.passed if isinstance(outcome, grading.Graded) else None
        states = await service.states_for(uow, [concept_id], now=now)
        return Answered(answer_id, status, answered_passed, states[concept_id])
