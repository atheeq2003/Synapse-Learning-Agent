"""Calibration: 2 to 3 answers about the learner's goal, background and wanted depth become one
shown depth (AD-10). Pure code: the base map is never changed, only how deep it is shown.

The web app owns the wording of the questions and sends option ids. `other` is allowed for every
question and counts as no signal. Skipping (no answers) gives `default_depth`.
"""

from collections.abc import Mapping
from typing import Final

OTHER: Final = "other"

# Question -> option id -> adjustment. `depth` sets the starting point; the others nudge it.
DEPTH_BASE: Final[Mapping[str, int]] = {"quick": 1, "balanced": 2, "thorough": 3}
BACKGROUND_SHIFT: Final[Mapping[str, int]] = {"new": 1, "some": 0, "experienced": -1}
GOAL_SHIFT: Final[Mapping[str, int]] = {"overview": -1, "work": 0, "mastery": 1}

OPTIONS: Final[Mapping[str, frozenset[str]]] = {
    "goal": frozenset({*GOAL_SHIFT, OTHER}),
    "background": frozenset({*BACKGROUND_SHIFT, OTHER}),
    "depth": frozenset({*DEPTH_BASE, OTHER}),
}

# With no depth answer, start from the middle of what a map can show.
NEUTRAL_START: Final = 2
DEFAULT_DEPTH: Final = 2


class InvalidAnswersError(ValueError):
    """An answer names an unknown question or option, or the set is not 2 or 3 answers."""


def validate(answers: Mapping[str, str]) -> None:
    """Skip is an empty set; otherwise 2 or 3 answers, each a known option of a known question."""
    if not answers:
        return
    if not 2 <= len(answers) <= len(OPTIONS):
        raise InvalidAnswersError("2 or 3 answers")
    for question, option in answers.items():
        if option not in OPTIONS.get(question, frozenset()):
            raise InvalidAnswersError("unknown answer")


def default_depth(max_depth: int) -> int:
    return max(1, min(DEFAULT_DEPTH, max_depth))


def shown_depth(answers: Mapping[str, str], *, max_depth: int) -> int:
    """The depth to show, from 1 to `max_depth`. No answers: the default depth."""
    validate(answers)
    if not answers:
        return default_depth(max_depth)
    start = DEPTH_BASE.get(answers.get("depth", ""), NEUTRAL_START)
    start += BACKGROUND_SHIFT.get(answers.get("background", ""), 0)
    start += GOAL_SHIFT.get(answers.get("goal", ""), 0)
    return max(1, min(start, max_depth))
