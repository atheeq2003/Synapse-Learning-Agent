"""Open misconception flags, read from graded answers (no table of their own).

A free-text answer is graded per key point: covered, missed, or a misconception with an id. A
flag is open while the newest grade of that key point on that concept is a misconception; a
later grade of the same key point (covered or missed) closes it. Pure code: the caller passes
the points oldest first.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final
from uuid import UUID

MAX_FLAGS_PER_CONCEPT: Final = 5


@dataclass(frozen=True, slots=True)
class GradedPoint:
    """One key point of one graded answer."""

    concept_id: UUID
    key_point_id: str
    result: str
    misconception_id: str | None


def open_flags(points: Iterable[GradedPoint]) -> dict[UUID, tuple[str, ...]]:
    """The open misconception ids per concept (sorted, no repeats, at most
    `MAX_FLAGS_PER_CONCEPT`); a concept with none is left out. `points` run oldest first."""
    newest: dict[tuple[UUID, str], str | None] = {}
    for point in points:
        newest[(point.concept_id, point.key_point_id)] = (
            point.misconception_id if point.result == "misconception" else None
        )
    found: dict[UUID, set[str]] = {}
    for (concept_id, _), misconception_id in newest.items():
        if misconception_id is not None:
            found.setdefault(concept_id, set()).add(misconception_id)
    return {
        concept_id: tuple(sorted(ids))[:MAX_FLAGS_PER_CONCEPT] for concept_id, ids in found.items()
    }
