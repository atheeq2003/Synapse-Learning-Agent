"""What a learner knows, decided from their evidence. Pure: no clock reads,
no database.

A concept's state is `effective_state(ks, now)`. The first matching rule wins:

1. Unknown after "I don't know this", until a later pass of the concept (or of a concept that
   depends on it);
2. Unknown when mastery is below 0.3;
3. Fading when the concept was Learned once and its FSRS retrievability (its review card) is below
   0.9;
4. Learned when mastery is at least 0.8, a correct apply or transfer answer or an inferred pass
   has been seen, and no misconception is open;
5. Learning otherwise.

Rule 3 needs the review card (`learning.core.scheduling`), which the replay and the live writes
keep up to date. A concept with no card never fades.

`advance` takes the knowledge after some events and one more event and returns the knowledge after
it. `learning.core.book.rebuild` folds a whole log with the same function, so a replay and the live
writes agree by construction.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

from synapse.learning.core import misconceptions, scheduling
from synapse.learning.core.scheduling import Card

EffectiveState = Literal["unknown", "learning", "fading", "learned"]
UNKNOWN: Final[EffectiveState] = "unknown"
LEARNING: Final[EffectiveState] = "learning"
FADING: Final[EffectiveState] = "fading"
LEARNED: Final[EffectiveState] = "learned"

# Mastery is in parts per million (`learning.core.mastery.SCALE`).
MASTERY_UNKNOWN_BELOW: Final = 300_000
MASTERY_LEARNED_FROM: Final = 800_000
FADING_BELOW: Final = 0.9

PASSING_KINDS: Final = frozenset({"check_answer", "probe_answer", "inferred_pass", "review"})
QUESTION_KINDS: Final = frozenset({"check_answer", "probe_answer", "review"})
APPLY_LEVELS: Final = frozenset({"apply", "transfer"})
RETRACTED: Final = "question_retracted"

Prerequisites = Mapping[UUID, Iterable[UUID]]


@dataclass(frozen=True, slots=True)
class KnowledgeState:
    """What the rules read about one concept. `open_misconceptions` is the count of open flags on
    the concept, filled in by whoever reads the flags. `card` is the concept's review card, once it
    has one (see `learning.core.book`)."""

    mastery: int = 0
    cleared: bool = False
    applied: bool = False
    once_learned: bool = False
    open_misconceptions: int = 0
    card: Card | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.mastery <= 1_000_000:
            raise ValueError("mastery is between 0 and 1000000 parts per million")
        if self.open_misconceptions < 0:
            raise ValueError("the open misconception count is never negative")


def retrievability(ks: KnowledgeState, now: datetime) -> float | None:
    """The FSRS retrievability of the concept's card at `now`, or None when it has no card."""
    if ks.card is None:
        return None
    return scheduling.retrievability(ks.card, now)


def _decide(ks: KnowledgeState) -> EffectiveState:
    """Rules 1, 2, 4 and 5: the state before fading is considered."""
    if ks.cleared or ks.mastery < MASTERY_UNKNOWN_BELOW:
        return UNKNOWN
    if ks.mastery >= MASTERY_LEARNED_FROM and ks.applied and ks.open_misconceptions == 0:
        return LEARNED
    return LEARNING


def effective_state(ks: KnowledgeState, now: datetime) -> EffectiveState:
    """The state to show at `now` (the rules in the module docstring, first match wins)."""
    if ks.cleared or ks.mastery < MASTERY_UNKNOWN_BELOW:
        return UNKNOWN
    if ks.once_learned:
        recall = retrievability(ks, now)
        if recall is not None and recall < FADING_BELOW:
            return FADING
    return _decide(ks)


@dataclass(frozen=True, slots=True)
class Evidence:
    """One stored event as the rules see it."""

    seq: int
    concept_id: UUID
    kind: str
    passed: bool
    difficulty: str = "medium"
    graph_version: int = 1
    question_id: UUID | None = None
    level: str | None = None
    sure: bool = False
    key_point_ids: tuple[str, ...] = ()
    # When the event was recorded. Review cards are timed by it; the replay reads it from the log.
    recorded_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class Book:
    """The knowledge after some events: the state inputs of each concept, and each misconception
    flag as `(concept, key point) -> FlagRow`. A concept or flag missing here has no evidence."""

    concepts: dict[UUID, KnowledgeState] = field(default_factory=dict)
    flags: dict[tuple[UUID, str], misconceptions.FlagRow] = field(default_factory=dict)


def counts_as_pass(event: Evidence) -> bool:
    return event.passed and event.kind in PASSING_KINDS


def clears(event: Evidence) -> bool:
    """True for "I don't know this": a negative self-report, which makes its own concept Unknown
    until a later pass."""
    return event.kind == "self_report" and not event.passed


def prerequisite_closure(concept_id: UUID, prerequisites: Prerequisites) -> frozenset[UUID]:
    """Every concept `concept_id` depends on, directly or not. Safe on a cyclic input."""
    seen: set[UUID] = set()
    pending = [concept_id]
    while pending:
        for source in prerequisites.get(pending.pop(), ()):
            if source not in seen:
                seen.add(source)
                pending.append(source)
    seen.discard(concept_id)
    return frozenset(seen)


def advance(
    book: Book,
    event: Evidence,
    prerequisites: Prerequisites,
    moved_mastery: Mapping[UUID, int],
) -> Book:
    """The knowledge after `event`. `moved_mastery` is what `learning.core.mastery.step` changed
    for it (concept -> new score). The book passed in must hold every concept and flag the event
    can change: its own concept, its prerequisites and the concepts in `moved_mastery`.

    A passing answer clears "I don't know this" on its concept and on the prerequisites it proves.
    An apply or transfer answer, or an inferred pass, marks its concept as applied. Flags follow
    `misconceptions.advance`. Then each touched concept is checked for Learned, which is kept once
    reached (Fading needs it).

    A `question_retracted` event changes nothing here: `rebuild` leaves out the events it cancels.
    """
    if event.kind == RETRACTED:
        return book
    concepts = dict(book.concepts)
    touched: set[UUID] = {event.concept_id, *moved_mastery}

    if clears(event):
        concepts[event.concept_id] = replace(
            concepts.get(event.concept_id, KnowledgeState()), cleared=True
        )
    elif counts_as_pass(event):
        proven = {event.concept_id, *prerequisite_closure(event.concept_id, prerequisites)}
        touched |= proven
        for concept_id in proven:
            concepts[concept_id] = replace(
                concepts.get(concept_id, KnowledgeState()), cleared=False
            )
        if event.kind == "inferred_pass" or event.level in APPLY_LEVELS:
            concepts[event.concept_id] = replace(
                concepts.get(event.concept_id, KnowledgeState()), applied=True
            )

    for concept_id, score in moved_mastery.items():
        concepts[concept_id] = replace(concepts.get(concept_id, KnowledgeState()), mastery=score)

    flags = misconceptions.advance(
        book.flags,
        kind=event.kind,
        concept_id=event.concept_id,
        passed=event.passed,
        sure=event.sure,
        key_point_ids=event.key_point_ids,
        seq=event.seq,
        question_id=event.question_id,
    )
    for concept_id in touched:
        open_count = misconceptions.open_count(flags, concept_id)
        ks = replace(concepts.get(concept_id, KnowledgeState()), open_misconceptions=open_count)
        if not ks.once_learned and _decide(ks) == LEARNED:
            ks = replace(ks, once_learned=True)
        # A concept with nothing to say stays absent: an event that changes nothing returns an
        # equal book.
        if concept_id in concepts or ks != KnowledgeState():
            concepts[concept_id] = ks
    return Book(concepts, flags)


def merged_stored[T](own: tuple[T, int] | None, older: Iterable[tuple[T, int]]) -> T | None:
    """The stored row of a concept that older ids were merged into. Each row is `(value,
    updated_seq)`. The surviving id's own row wins; otherwise the newest older row does (so a later
    clear beats an earlier pass); with no rows there is nothing stored."""
    if own is not None:
        return own[0]
    newest = max(older, key=lambda row: row[1], default=None)
    return None if newest is None else newest[0]
