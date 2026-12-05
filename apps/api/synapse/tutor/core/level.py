"""The "level" block the tutor prompt receives: what the learner already knows about the
concept's direct prerequisites. Pure text work; no I/O, no clock, no randomness.

It holds calibration option ids, prerequisite names with their state, and misconception ids,
and nothing else: never an answer text, never a user id, never another concept.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

MAX_PREREQUISITES: Final = 12
MAX_NAME_CHARS: Final = 80
MAX_LEVEL_CHARS: Final = 1200
CALIBRATION_ORDER: Final = ("goal", "background", "depth")
NO_PREREQUISITES: Final = "This concept has no prerequisites."
NO_CALIBRATION: Final = "The learner has not told us their goal, background or depth."

_OPTION_ID: Final = re.compile(r"[a-z][a-z_]{0,19}")
_MISCONCEPTION_ID: Final = re.compile(r"[a-z][a-z0-9_]{1,39}")

State = Literal["known", "unknown"]


@dataclass(frozen=True, slots=True)
class Prerequisite:
    name: str
    state: State
    misconceptions: tuple[str, ...] = ()


def _name(name: str) -> str:
    return " ".join(name.split())[:MAX_NAME_CHARS]


def _calibration_line(answers: Mapping[str, str] | None) -> str:
    # `other` is "no signal"; only known question keys and plain option ids are printed.
    parts = [
        f"{key}={answers[key]}"
        for key in CALIBRATION_ORDER
        if answers
        and key in answers
        and answers[key] != "other"
        and _OPTION_ID.fullmatch(answers[key])
    ]
    return f"Calibration answers: {', '.join(parts)}." if parts else NO_CALIBRATION


def _prerequisite_line(item: Prerequisite) -> str:
    line = f"- {_name(item.name)}: {item.state}"
    ids = sorted({m for m in item.misconceptions if _MISCONCEPTION_ID.fullmatch(m)})
    return f"{line}; open misconceptions: {', '.join(ids)}" if ids else line


def build_level(
    concept: str, calibration: Mapping[str, str] | None, prerequisites: Sequence[Prerequisite]
) -> str:
    """The block, in a fixed order: calibration line, then the direct prerequisites with the
    unknown ones first and each group by name. At most `MAX_PREREQUISITES` are listed (the
    unknown first, so a long list drops known ones) and the whole block is cut at
    `MAX_LEVEL_CHARS`."""
    ordered = sorted(
        prerequisites,
        key=lambda p: (p.state == "known", _name(p.name).casefold(), _name(p.name)),
    )
    lines = [_calibration_line(calibration)]
    if not ordered:
        lines.append(NO_PREREQUISITES)
    else:
        lines.append(f"Direct prerequisites of {_name(concept)}, and what the learner knows:")
        lines.extend(_prerequisite_line(p) for p in ordered[:MAX_PREREQUISITES])
        if len(ordered) > MAX_PREREQUISITES:
            lines.append(f"({len(ordered) - MAX_PREREQUISITES} more not listed.)")
    return "\n".join(lines)[:MAX_LEVEL_CHARS]
