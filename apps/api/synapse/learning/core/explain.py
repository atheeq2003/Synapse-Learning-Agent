"""Why a concept has its score: the events that changed it, and by how much. Pure: no clock, no
database.

A score is shown with two decimals, as a whole number of hundredths. It is rounded down, so a
shown score never claims a threshold the real one has not reached. An event's shown effect is the
difference between the shown score after it and before it, so the effects listed always add up
exactly to the score shown.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from synapse.learning.core import book
from synapse.learning.core import mastery as scoring
from synapse.learning.core.knowledge import Evidence

_PER_HUNDREDTH: Final = scoring.SCALE // 100


def hundredths(score: int) -> int:
    """A score in parts per million as whole hundredths, rounded down."""
    return score // _PER_HUNDREDTH


@dataclass(frozen=True, slots=True)
class Change:
    """One event that moved the score. `effect` is in hundredths and can be 0 for a very small
    move, so `raised` says which way it went."""

    seq: int
    kind: str
    passed: bool
    effect: int
    raised: bool


@dataclass(frozen=True, slots=True)
class Explanation:
    score: int  # hundredths
    changes: tuple[Change, ...]  # newest first


def explain(
    events: Iterable[Evidence],
    rules: scoring.Rules,
    snapshots: Mapping[int, scoring.Prerequisites],
    concept_id: UUID,
) -> Explanation:
    """The score a replay of the events gives `concept_id`, and each event that changed it. That
    includes a mistake on a concept that depends on it. Events that moved nothing, and answers to
    a retracted question, are not listed."""
    score = 0
    changes: list[Change] = []
    for step in book.scored(events, rules, snapshots):
        after = step.moved.get(concept_id)
        if after is None:
            continue
        before = step.before[concept_id]
        changes.append(
            Change(
                seq=step.event.seq,
                kind=step.event.kind,
                passed=step.event.passed,
                effect=hundredths(after) - hundredths(before),
                raised=after > before,
            )
        )
        score = after
    return Explanation(hundredths(score), tuple(reversed(changes)))
