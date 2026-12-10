"""Replay: the knowledge a user's whole evidence log gives. Pure: no clock, no database.

`rebuild` folds the log in `seq` order with the same functions the live writes use (`mastery.step`
for scores, `knowledge.advance` for states and flags, `advance_cards` for review cards). So a replay
of the stored events gives the stored rows, and a retraction is just a replay that leaves out the
answers of the retracted question.

Review cards: a concept gets its card when it first becomes Learned, timed by that event's recorded
time (or by `start_of`, which the caller may choose). A review updates the card of its concept when
the card exists and the review is not earlier than the card's start; a review is never timed before
the card's last review (a clock step between two writes is clamped, the same way live and replayed).
"""

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from synapse.learning.core import knowledge, scheduling
from synapse.learning.core import mastery as scoring
from synapse.learning.core.knowledge import RETRACTED, Book, Evidence, KnowledgeState

REVIEW: str = "review"
# When a concept's card starts: given the concept and the event that made it Learned.
StartOf = Callable[[UUID, Evidence], datetime]


def cancelled(events: Iterable[Evidence]) -> frozenset[UUID]:
    """The questions a `question_retracted` event cancels."""
    return frozenset(
        event.question_id
        for event in events
        if event.kind == RETRACTED and event.question_id is not None
    )


@dataclass(frozen=True, slots=True)
class Scored:
    """One replayed event: the prerequisites it was scored with, the scores it changed
    (`concept -> new score`) and what those concepts held before it."""

    event: Evidence
    prerequisites: scoring.Prerequisites
    moved: Mapping[UUID, int]
    before: Mapping[UUID, int]


def scored(
    events: Iterable[Evidence],
    rules: scoring.Rules,
    snapshots: Mapping[int, scoring.Prerequisites],
) -> Iterator[Scored]:
    """Score the events from empty in `seq` order. Each event is scored with the prerequisite
    snapshot of its own `graph_version`. A missing snapshot raises `KeyError`: a replay never
    guesses the graph. Answers to a retracted question are left out."""
    ordered = sorted(events, key=lambda event: event.seq)
    gone = cancelled(ordered)
    scores: dict[UUID, int] = {}
    for event in ordered:
        if event.question_id is not None and event.question_id in gone:
            continue
        prerequisites: scoring.Prerequisites = (
            {} if event.kind == RETRACTED else snapshots[event.graph_version]
        )
        moved = scoring.step(
            scores,
            scoring.MasteryEvent(
                seq=event.seq,
                concept_id=event.concept_id,
                kind=event.kind,
                passed=event.passed,
                difficulty=event.difficulty,
                graph_version=event.graph_version,
            ),
            rules,
            prerequisites,
        )
        before = {concept: scores.get(concept, 0) for concept in moved}
        scores.update(moved)
        yield Scored(event, prerequisites, moved, before)


def advance_cards(
    before: Book,
    after: Book,
    event: Evidence,
    touched: Iterable[UUID],
    start_of: StartOf,
) -> Book:
    """The book after `event` with its review cards. `after` is `knowledge.advance` of `before`;
    `touched` is the event's concept and the prerequisites it proves (the concepts the event can
    change). A review of a concept that has a card updates that card; a concept that turns Learned
    here gets its first card at `start_of`. A review is not applied before the card started.
    """
    if event.kind == RETRACTED:
        return after
    concepts = dict(after.concepts)
    current = before.concepts.get(event.concept_id)
    if event.kind == REVIEW and current is not None and current.card is not None:
        card = current.card
        if event.recorded_at is None:
            raise ValueError("a review is timed by when it was recorded")
        at = max(event.recorded_at, card.last_review)
        if event.recorded_at >= card.started_at:
            concepts[event.concept_id] = replace(
                concepts[event.concept_id],
                card=scheduling.review(card, event.passed, at),
            )
    for concept_id in touched:
        state = concepts.get(concept_id)
        if state is None or not state.once_learned or state.card is not None:
            continue
        if (before.concepts.get(concept_id) or KnowledgeState()).once_learned:
            continue
        concepts[concept_id] = replace(
            state, card=scheduling.first_card(start_of(concept_id, event))
        )
    return Book(concepts, after.flags)


def rebuild(
    events: Iterable[Evidence],
    rules: scoring.Rules,
    snapshots: Mapping[int, scoring.Prerequisites],
    *,
    start_of: StartOf | None = None,
) -> tuple[Book, dict[UUID, int]]:
    """The book and the non-zero mastery scores from the events (see `scored`). With `start_of`
    the book carries each Learned concept's review card (see `advance_cards`); without it, no card
    is made."""
    book = Book()
    scores: dict[UUID, int] = {}
    for step in scored(events, rules, snapshots):
        scores.update(step.moved)
        before = book
        book = knowledge.advance(book, step.event, step.prerequisites, step.moved)
        if start_of is not None:
            touched = {
                step.event.concept_id,
                *knowledge.prerequisite_closure(step.event.concept_id, step.prerequisites),
            }
            book = advance_cards(before, book, step.event, touched, start_of)
    return book, {concept: score for concept, score in scores.items() if score}
