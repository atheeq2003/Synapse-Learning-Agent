"""The conversation as the tutor prompt sees it. Pure text work; no I/O.

Only finished messages go in: a reply that failed or is still streaming is not something the
learner read. The newest turns win when the history is too long.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

from synapse.tutor.core.analogy import remove_blocks

MAX_LEARNER_CHARS: Final = 4000
MAX_HISTORY_MESSAGES: Final = 20
MAX_HISTORY_CHARS: Final = 16000
STALE_AFTER_SECONDS: Final = 300  # a reply still streaming after this is failed by the sweeper

Role = Literal["user", "assistant"]


@dataclass(frozen=True, slots=True)
class Turn:
    role: Role
    content: str
    message_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class Rating:
    """One stored rating: `block_id` is None for the whole message."""

    message_id: UUID
    block_id: str | None
    helpful: bool
    at: datetime


def unhelpful_blocks(ratings: Sequence[Rating]) -> dict[UUID, frozenset[str]]:
    """The analogy blocks the learner last called not helpful, by message id. For each block the
    newest rating wins (ties: the later one in the sequence); a rating of a whole message does
    not hide anything."""
    newest: dict[tuple[UUID, str], Rating] = {}
    for rating in sorted(ratings, key=lambda r: r.at):  # stable: equal times keep their order
        if rating.block_id is not None:
            newest[(rating.message_id, rating.block_id)] = rating
    result: dict[UUID, set[str]] = {}
    for (message_id, block_id), rating in newest.items():
        if not rating.helpful:
            result.setdefault(message_id, set()).add(block_id)
    return {message_id: frozenset(ids) for message_id, ids in result.items()}


def without_unhelpful(turns: Sequence[Turn], hidden: Mapping[UUID, frozenset[str]]) -> list[Turn]:
    """The turns with each analogy block in `hidden` removed from its tutor message. A tutor
    message that was nothing but hidden blocks is left out."""
    shown: list[Turn] = []
    for turn in turns:
        if turn.role == "assistant" and turn.message_id is not None and turn.message_id in hidden:
            content = remove_blocks(turn.content, hidden[turn.message_id])
            if content == "":
                continue
            turn = replace(turn, content=content)
        shown.append(turn)
    return shown


def render_history(turns: Sequence[Turn]) -> str:
    """ "Learner: ..." and "Tutor: ..." lines, oldest first, the newest turns that fit."""
    lines: list[str] = []
    used = 0
    for turn in reversed(turns[-MAX_HISTORY_MESSAGES:]):
        line = f"{'Learner' if turn.role == 'user' else 'Tutor'}: {turn.content.strip()}"
        if lines and used + len(line) > MAX_HISTORY_CHARS:
            break
        lines.append(line)
        used += len(line)
    return "\n\n".join(reversed(lines))
