"""Relate anchors: which familiar concept a new explanation may build on. Pure: no I/O, no clock.

The finder (`tutor.relate.finder`) gathers candidates and reads each one's state, own-pass and
finished tutor reply; this module decides. A candidate is eligible when the learner Learned or
Faded it, proved it with their own answer, and has a finished tutor reply on it. Among eligible
candidates whose similarity reaches the threshold, the most similar wins (ties by name, then id).
Nothing is returned while the learner has fewer than `min_learned` Learned concepts.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final
from uuid import UUID

RELATE_STATES: Final = frozenset({"learned", "fading"})


@dataclass(frozen=True, slots=True)
class Candidate:
    concept_id: UUID
    name: str
    similarity: float  # cosine similarity to the concept about to be explained
    state: str  # the learner's effective state: unknown, learning, learned or fading
    proven: bool  # the learner has a passed check, review or explain-back on it
    message_id: UUID | None  # the earliest finished tutor reply on it in the learner's thread


@dataclass(frozen=True, slots=True)
class Anchor:
    concept_id: UUID
    name: str
    similarity: float
    message_id: UUID  # the tutor reply the learner learned it in


def eligible(candidate: Candidate) -> bool:
    """Learned or Faded, proved by the learner's own answer, with a finished tutor reply."""
    return (
        candidate.state in RELATE_STATES and candidate.proven and candidate.message_id is not None
    )


def choose(
    candidates: Sequence[Candidate],
    *,
    threshold: float,
    min_learned: int,
    learned_count: int,
) -> Anchor | None:
    """The anchor to build on, or None. None when the learner has fewer than `min_learned`
    Learned concepts, or when no eligible candidate reaches `threshold`."""
    if not 0.0 <= threshold <= 1.0:
        raise ValueError("the similarity threshold is between 0 and 1")
    if learned_count < min_learned:
        return None
    best: Candidate | None = None
    for candidate in candidates:
        if not eligible(candidate) or candidate.similarity < threshold:
            continue
        if best is None or _rank(candidate) < _rank(best):
            best = candidate
    if best is None or best.message_id is None:  # eligible() already rules this out
        return None
    return Anchor(best.concept_id, best.name, best.similarity, best.message_id)


def _rank(candidate: Candidate) -> tuple[float, str, str]:
    """Sort key: most similar first, then name, then id, so the choice never depends on order."""
    return (-candidate.similarity, candidate.name.casefold(), str(candidate.concept_id))
