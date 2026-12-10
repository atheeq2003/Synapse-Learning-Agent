"""Misconception flags. Pure: no clock, no database.

A flag is one (concept, key point) pair. It opens when an answer to a checked question is wrong
and the learner tagged it "sure". It closes on a later correct answer to a checked question that
has that key point. A flag stays in the table after it closes, so the history is kept; a new
wrong, sure answer on the key point opens it again.

For a wrong answer, the key points an answer touched are the ones it did not cover. For a correct
answer, they are the ones it covered. A multiple-choice answer touches every key point of its
question.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final
from uuid import UUID

ANSWER_KINDS: Final = frozenset({"check_answer", "probe_answer", "review"})


@dataclass(frozen=True, slots=True)
class FlagRow:
    """The state of one flag: open or closed, the evidence seq of its last change, and the
    question whose answer made that change."""

    open: bool
    seq: int
    question_id: UUID | None


def advance(
    flags: Mapping[tuple[UUID, str], FlagRow],
    *,
    kind: str,
    concept_id: UUID,
    passed: bool,
    sure: bool,
    key_point_ids: Iterable[str],
    seq: int,
    question_id: UUID | None,
) -> dict[tuple[UUID, str], FlagRow]:
    """The flags after one event. Only an answer to a checked question changes them."""
    out = dict(flags)
    if kind not in ANSWER_KINDS:
        return out
    for key_point_id in key_point_ids:
        key = (concept_id, key_point_id)
        if passed:
            current = out.get(key)
            if current is not None and current.open:
                out[key] = FlagRow(False, seq, question_id)
        elif sure:
            out[key] = FlagRow(True, seq, question_id)
    return out


def open_count(flags: Mapping[tuple[UUID, str], FlagRow], concept_id: UUID) -> int:
    """How many flags on the concept are open."""
    return sum(1 for (concept, _), row in flags.items() if concept == concept_id and row.open)
