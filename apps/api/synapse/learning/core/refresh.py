"""The weak-prerequisite refresh: which direct prerequisite of a concept to offer for a short review
before the concept starts. Pure: the time and the threshold are passed in, and nothing is read from
a database.

A prerequisite is weak when the learner has Learned it before (`once_learned`) and it is now
Fading, or its mastery is below the threshold. A prerequisite that was never Learned is never weak:
there is nothing to refresh. A cleared concept ("I don't know this") is not offered either.

Among the weak prerequisites the earliest on the path comes first: the one with the fewest
prerequisite steps below it (a prerequisite of another weak one always comes after it), then by id.
"""

from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

from synapse.learning.core import knowledge
from synapse.learning.core.knowledge import KnowledgeState, Prerequisites


def is_weak(ks: KnowledgeState, now: datetime, threshold: int) -> bool:
    """True when a concept that was Learned once is Fading at `now`, or its mastery (parts per
    million) is below `threshold`."""
    if not ks.once_learned or ks.cleared:
        return False
    if knowledge.effective_state(ks, now) == knowledge.FADING:
        return True
    return ks.mastery < threshold


def path_depths(concepts: Iterable[UUID], prerequisites: Prerequisites) -> dict[UUID, int]:
    """For each concept, the length of the longest chain of prerequisites below it (0 when it needs
    nothing). A concept met again on its own chain counts as having nothing below it there, so a
    cyclic input still gives an answer."""
    memo: dict[UUID, int] = {}
    active: set[UUID] = set()

    def depth(concept: UUID) -> int:
        if concept in memo:
            return memo[concept]
        if concept in active:
            return 0
        active.add(concept)
        below = [depth(source) + 1 for source in prerequisites.get(concept, ())]
        active.discard(concept)
        memo[concept] = max(below, default=0)
        return memo[concept]

    return {concept: depth(concept) for concept in concepts}


def earliest_first(candidates: Iterable[UUID], prerequisites: Prerequisites) -> list[UUID]:
    """The candidates in path order: fewest prerequisite steps below first, ties by id."""
    ids = list(dict.fromkeys(candidates))
    depths = path_depths(ids, prerequisites)
    return sorted(ids, key=lambda concept: (depths[concept], str(concept)))
