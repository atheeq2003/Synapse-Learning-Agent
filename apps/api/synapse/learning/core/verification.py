"""The rules of a verification. Pure: time comes in as an argument.

A verification asks `QUESTION_COUNT` checked questions. It is `preparing` while the concept has
fewer than that, `verifying` once they are chosen, `done` when each has a graded answer, and
`dropped` when the learner skips it, starts another for the concept, or leaves it idle. It never
sets a state: evidence from the graded answers does that.
"""

from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import UUID

from synapse.learning.core.questions import Level

Status = Literal["preparing", "verifying", "done", "dropped"]

QUESTION_COUNT: Final = 2
# A verification left alone this long is dropped when it is next read (UX: leaving drops it).
IDLE_LIMIT: Final = timedelta(minutes=30)
# Questions asked: one recall, one apply (transfer needs more than a 2-question check).
LEVEL_MIX: Final[dict[Level, int]] = {"recall": 1, "apply": 1, "transfer": 0}


def ready(question_ids: Collection[UUID]) -> bool:
    """True when enough checked questions were found to start asking."""
    return len(set(question_ids)) >= QUESTION_COUNT


def is_idle(updated_at: datetime, now: datetime) -> bool:
    return now - updated_at >= IDLE_LIMIT


def is_complete(question_ids: Collection[UUID], answered: Collection[UUID]) -> bool:
    """True when every asked question has a graded answer."""
    asked = set(question_ids)
    return len(asked) == QUESTION_COUNT and asked <= set(answered)


def seed_for(verification_id: UUID) -> int:
    """The seed for `pick_questions`: fixed by the id, so a retry picks the same questions."""
    return verification_id.int & 0x7FFFFFFF


def chip(status: Status) -> str | None:
    """The words on the concept's chip, or None when there is no chip."""
    if status == "preparing":
        return "Preparing questions"
    if status == "verifying":
        return "Verifying"
    return None
