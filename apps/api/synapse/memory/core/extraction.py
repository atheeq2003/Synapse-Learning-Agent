"""Memory extraction rules. Pure: no clock, no database, no model.

After a thread has been quiet for ten minutes, a small model reads its new messages and returns
`Extraction`: short notes about how the learner learns, and chat signals. That is all it can say:
the schema has no field for a state, a path or a verdict, and extra keys are refused. This module
cleans what comes back and decides when to try again.
"""

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

# No message for this long makes a thread quiet.
QUIET_SECONDS: Final = 10 * 60
# A running job holds its row this long; a job that dies lets go when the lease ends.
LEASE_SECONDS: Final = 5 * 60
MAX_ATTEMPTS: Final = 6
RETRY_BASE_SECONDS: Final = 60
RETRY_MAX_SECONDS: Final = 3600

MAX_NOTES: Final = 6
MAX_SIGNALS: Final = 3
MAX_NOTE_CHARS: Final = 280
MAX_TURNS: Final = 40
MAX_TURN_CHARS: Final = 1200
MAX_TRANSCRIPT_CHARS: Final = 12000

NoteKind = Literal["learned_where", "analogy_worked", "misconception"]
SignalKind = Literal["understood", "confused"]
NOTE_KINDS: Final[tuple[str, ...]] = ("learned_where", "analogy_worked", "misconception")


class MemoryNote(BaseModel):
    """One thing worth remembering about this learner."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: NoteKind
    text: str = Field(min_length=1, max_length=MAX_NOTE_CHARS * 2)


class ChatSignal(BaseModel):
    """How the learner seemed to do on the thread's concept: a weak hint, never a verdict."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    signal: SignalKind


class Extraction(BaseModel):
    """What the model returns: notes and signals, nothing else."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    notes: list[MemoryNote] = Field(max_length=MAX_NOTES)
    signals: list[ChatSignal] = Field(max_length=MAX_SIGNALS)


@dataclass(frozen=True, slots=True)
class Turn:
    role: Literal["user", "assistant"]
    content: str


_SPACES = re.compile(r"\s+")


def _tidy(text: str) -> str:
    return _SPACES.sub(" ", text).strip()


def clean_notes(notes: Sequence[MemoryNote]) -> list[MemoryNote]:
    """Notes with spaces tidied and length capped; empty ones and repeats dropped, order kept."""
    seen: set[tuple[str, str]] = set()
    result: list[MemoryNote] = []
    for note in notes:
        text = _tidy(note.text)[:MAX_NOTE_CHARS].rstrip()
        key = (note.kind, text.casefold())
        if not text or key in seen:
            continue
        seen.add(key)
        result.append(MemoryNote(kind=note.kind, text=text))
    return result


def note_key(extraction_id: object, note: MemoryNote) -> str:
    """The idempotency key of one note: the same extraction and note always give the same key."""
    digest = hashlib.sha256(f"{note.kind}\n{note.text.casefold()}".encode()).hexdigest()[:16]
    return f"extract:{extraction_id}:note:{digest}"


def signal_key(extraction_id: object, index: int) -> str:
    return f"extract:{extraction_id}:signal:{index}"


def extraction_of_signal_key(key: str) -> UUID | None:
    """The extraction a `signal_key` names, or None for any other key."""
    parts = key.split(":")
    if len(parts) != 4 or parts[0] != "extract" or parts[2] != "signal":
        return None
    try:
        return UUID(parts[1])
    except ValueError:
        return None


def transcript(turns: Sequence[Turn]) -> str:
    """The turns as `learner:` / `tutor:` lines, newest turns kept when there are too many, each
    turn and the whole capped. Returns an empty string when the learner said nothing."""
    if not any(turn.role == "user" and turn.content.strip() for turn in turns):
        return ""
    lines: list[str] = []
    total = 0
    for turn in reversed(turns[-MAX_TURNS:]):
        who = "learner" if turn.role == "user" else "tutor"
        line = f"{who}: {_tidy(turn.content)[:MAX_TURN_CHARS]}"
        if total + len(line) > MAX_TRANSCRIPT_CHARS and lines:
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(reversed(lines))


def retry_delay_seconds(attempt: int) -> int:
    """Seconds to wait before try number `attempt` (the first retry is attempt 2)."""
    steps = max(attempt - 2, 0)
    return min(RETRY_BASE_SECONDS * (1 << steps), RETRY_MAX_SECONDS)
