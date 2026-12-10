"""The quick check's rules: how many questions, at which levels, and what each answer weighs.
Pure: no clock, no randomness, no database.

A check asks `COUNT` multiple-choice questions (graded in code, so no model call is needed to
answer). Each answer is an ordinary check answer whose difficulty follows its level, so a transfer
question moves the score more than a recall one. A check the learner skips ends where it is:
answers already graded stay as evidence, unanswered questions add nothing, and the state is
whatever the mastery rules give the evidence on the log. Nothing else changes a state.
"""

import hashlib
from collections.abc import Sequence
from typing import Final, Literal
from uuid import UUID

from synapse.learning.core.questions import Level

Status = Literal["preparing", "active", "done", "dropped"]
Difficulty = Literal["easy", "medium", "hard"]

COUNT: Final = 4
MIN_QUESTIONS: Final = 3
MAX_QUESTIONS: Final = 5
LEVEL_MIX: Final[dict[Level, int]] = {"recall": 1, "apply": 2, "transfer": 1}
DIFFICULTY_OF: Final[dict[str, Difficulty]] = {
    "recall": "easy",
    "apply": "medium",
    "transfer": "hard",
}


def ready(count: int) -> bool:
    """A check can start once it has enough questions and never more than it shows."""
    return MIN_QUESTIONS <= count <= MAX_QUESTIONS


def difficulty_for(level: str) -> Difficulty:
    """The difficulty an answer at this level is recorded with."""
    return DIFFICULTY_OF[level]


def seed_for(check_id: UUID) -> int:
    """A seed for the picker, from the check's id: the same check always asks the same questions."""
    digest = hashlib.sha256(f"quick-check:{check_id}".encode()).digest()
    return int.from_bytes(digest[:4], "big")


def position(answered: int, total: int) -> int:
    """The 1-based number of the question shown next ("2 of 4" is position 2 of 4)."""
    return min(answered + 1, total)


def is_complete(results: Sequence[bool | None]) -> bool:
    """True once every question has a graded answer."""
    return all(result is not None for result in results)


def state_changed(start: str, now: str) -> bool:
    """Whether the concept's state moved while the check ran."""
    return start != now
