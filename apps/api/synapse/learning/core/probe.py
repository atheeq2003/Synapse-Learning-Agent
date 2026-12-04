"""The rules of a probe. Pure: no clock, no database.

A probe asks one question on each of its concepts, most advanced first. A pass proves the concept
and everything it depends on, so the questions on those prerequisites are not asked (`skipped`).
A fail changes no state: the concepts below stay open and their questions are still asked.
"""

from collections.abc import Collection, Sequence
from typing import Final, Literal
from uuid import UUID

from synapse.learning.core.questions import Level

Status = Literal["active", "done", "dropped"]
Outcome = Literal["pending", "passed", "failed", "skipped"]

# One apply-level question per concept (multiple choice only: graded in code, never pending).
LEVEL_MIX: Final[dict[Level, int]] = {"recall": 0, "apply": 1, "transfer": 0}
# The probe offer needs this many concepts with checked questions.
MIN_READY: Final = 3


def offer_ready(concepts_with_questions: int) -> bool:
    return concepts_with_questions >= MIN_READY


def skipped_after_pass(pending: Sequence[UUID], prerequisites: Collection[UUID]) -> list[UUID]:
    """The pending concepts a pass makes unnecessary: those it depends on."""
    inside = set(prerequisites)
    return [concept for concept in pending if concept in inside]


def is_finished(outcomes: Collection[Outcome]) -> bool:
    return all(outcome != "pending" for outcome in outcomes)


def opened_after_fail(prerequisites: Collection[UUID], known: Collection[UUID]) -> list[UUID]:
    """The concepts below a failed one that are still Unknown (they open on the map), in a stable
    order."""
    done = set(known)
    return sorted((c for c in prerequisites if c not in done), key=str)
