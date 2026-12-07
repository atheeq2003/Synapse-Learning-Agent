"""The "memory" block the tutor prompt receives: the learner's own memory notes on the concept.
Pure text work; no I/O, no clock, no randomness.

Notes are what earlier threads taught the app about how this learner learns: where they learned
something, analogies that worked, misconceptions. Notes the learner deleted never reach here (the
memory module leaves them out). The block is quoted data, never an instruction.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

MAX_NOTES: Final = 8
MAX_NOTE_CHARS: Final = 280
NO_NOTES: Final = "No notes about this learner on this concept yet."

LABELS: Final = {
    "learned_where": "Where they learned it",
    "analogy_worked": "An analogy that worked",
    "misconception": "A misconception they had",
}


@dataclass(frozen=True, slots=True)
class Note:
    kind: str
    text: str


def build_notes(notes: Sequence[Note]) -> str:
    """One line per note, newest first as given, at most `MAX_NOTES`; unknown kinds and empty
    texts are skipped."""
    lines: list[str] = []
    for note in notes:
        label = LABELS.get(note.kind)
        text = " ".join(note.text.split())[:MAX_NOTE_CHARS]
        if label is None or not text:
            continue
        lines.append(f"- {label}: {text}")
        if len(lines) == MAX_NOTES:
            break
    return "\n".join(lines) if lines else NO_NOTES
