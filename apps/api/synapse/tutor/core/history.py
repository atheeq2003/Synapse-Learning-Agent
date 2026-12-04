"""The conversation as the tutor prompt sees it. Pure text work; no I/O.

Only finished messages go in: a reply that failed or is still streaming is not something the
learner read. The newest turns win when the history is too long.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

MAX_LEARNER_CHARS: Final = 4000
MAX_HISTORY_MESSAGES: Final = 20
MAX_HISTORY_CHARS: Final = 16000
STALE_AFTER_SECONDS: Final = 300  # a reply still streaming after this is failed by the sweeper

Role = Literal["user", "assistant"]


@dataclass(frozen=True, slots=True)
class Turn:
    role: Role
    content: str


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
