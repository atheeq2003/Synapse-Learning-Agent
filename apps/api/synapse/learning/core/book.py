"""Replay: the knowledge a user's whole evidence log gives. Pure: no clock, no database.

`rebuild` folds the log in `seq` order with the same functions the live writes use (`mastery.step`
for scores, `knowledge.advance` for states and flags). So a replay of the stored events gives the
stored rows, and a retraction is just a replay that leaves out the answers of the retracted
question.
"""

from collections.abc import Iterable, Mapping
from uuid import UUID

from synapse.learning.core import knowledge
from synapse.learning.core import mastery as scoring
from synapse.learning.core.knowledge import RETRACTED, Book, Evidence


def cancelled(events: Iterable[Evidence]) -> frozenset[UUID]:
    """The questions a `question_retracted` event cancels."""
    return frozenset(
        event.question_id
        for event in events
        if event.kind == RETRACTED and event.question_id is not None
    )


def rebuild(
    events: Iterable[Evidence],
    rules: scoring.Rules,
    snapshots: Mapping[int, scoring.Prerequisites],
) -> tuple[Book, dict[UUID, int]]:
    """The book and the non-zero mastery scores from the events, from empty. Each event is scored
    with the prerequisite snapshot of its own `graph_version`. A missing snapshot raises
    `KeyError`: a replay never guesses the graph. Answers to a retracted question add nothing."""
    ordered = sorted(events, key=lambda event: event.seq)
    gone = cancelled(ordered)
    book = Book()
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
        scores.update(moved)
        book = knowledge.advance(book, event, prerequisites, moved)
    return book, {concept: score for concept, score in scores.items() if score}
