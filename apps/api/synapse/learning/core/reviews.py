"""The review session: which due reviews a learner is served, and in what order. Pure: no clock, no
randomness, no database. The review time and every seed are passed in.

A card is due when its due time has come. The session serves the most overdue first and at most
`SESSION_CAP` of them. A due concept with no checked question that the learner can be served now
is left out and stays due. The question of each review rotates through the three levels with a
seed made from the concept and its last review, so the same review gives the same question.
"""

import hashlib
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from synapse.learning.core.questions import LEVELS, Level

SESSION_CAP: Final = 20


@dataclass(frozen=True, slots=True)
class Due:
    """A card that is due: its concept and the two times the order and the wording need."""

    concept_id: UUID
    due_at: datetime
    last_review: datetime


@dataclass(frozen=True, slots=True)
class Plan:
    """`served` is most overdue first and holds at most the cap. `due_total` counts every due
    card; `left_out` counts the due cards with no question that can be served now."""

    due_total: int
    served: tuple[UUID, ...]
    left_out: int


def plan(due: Sequence[Due], servable: Collection[UUID], *, cap: int = SESSION_CAP) -> Plan:
    """Order the due cards by how overdue they are (ties by concept id), leave out those with no
    servable question, and keep the first `cap` of the rest."""
    ordered = sorted(due, key=lambda d: (d.due_at, str(d.concept_id)))
    ready = [d.concept_id for d in ordered if d.concept_id in servable]
    return Plan(
        due_total=len(ordered),
        served=tuple(ready[:cap]),
        left_out=len(ordered) - len(ready),
    )


def days_since(last: datetime, now: datetime) -> int:
    """Whole days from `last` to `now`, never negative ("Last reviewed 12 days ago")."""
    return max(0, (now - last).days)


def seed_for(concept_id: UUID, last_review: datetime) -> int:
    """A repeatable seed for one review of one concept. It changes after each review."""
    digest = hashlib.sha256(f"{concept_id}:{last_review.isoformat()}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def level_mix(seed: int) -> Mapping[Level, int]:
    """Ask for one question of one level: the level the seed picks."""
    chosen = LEVELS[seed % len(LEVELS)]
    return {level: int(level == chosen) for level in LEVELS}
