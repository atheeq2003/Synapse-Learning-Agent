"""How often the relate judge agrees with human ratings. Pure: no I/O, no clock, no model.

A person rates each relate explanation useful or not. The judge's verdict is the same gate the
planner uses: a bridge passes when every rubric line reaches the judge threshold
(`tutor.core.relate.passes`). Agreement is the share of rated explanations where the verdict and
the rating match.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

TARGET: Final = 0.80


@dataclass(frozen=True, slots=True)
class Agreement:
    agree: int
    total: int
    false_passes: int  # the judge passed a bridge the person rated not useful
    false_fails: int  # the judge failed a bridge the person rated useful

    @property
    def rate(self) -> float | None:
        """The share of rated explanations where judge and person agree, or None when none are
        rated."""
        return self.agree / self.total if self.total else None

    def meets(self, target: float = TARGET) -> bool | None:
        """True or False against the target; None when there is no rate to judge."""
        rate = self.rate
        return None if rate is None else rate >= target


def judge_agreement(pairs: Sequence[tuple[bool, bool]]) -> Agreement:
    """Agreement over `(judge_passed, human_useful)` pairs, one per rated explanation."""
    agree = sum(1 for judged, human in pairs if judged == human)
    false_passes = sum(1 for judged, human in pairs if judged and not human)
    false_fails = sum(1 for judged, human in pairs if not judged and human)
    return Agreement(agree, len(pairs), false_passes, false_fails)


# Float slack so two equal rates never read as a drop because of binary rounding.
_EPSILON: Final = 1e-9


@dataclass(frozen=True, slots=True)
class Change:
    """How a new relate version compares with the stored one. `pending` when either side has no
    rate yet; `dropped` only when the new rate is below the old one; otherwise `held`."""

    status: Literal["pending", "held", "dropped"]
    before: float | None
    after: float | None

    @property
    def passed(self) -> bool:
        return self.status != "dropped"


def compare(before: float | None, after: float | None) -> Change:
    """The change from the stored agreement rate to the new one. A tie holds: a tuned version
    must not score lower, and a higher score is always allowed."""
    if before is None or after is None:
        return Change("pending", before, after)
    if after + _EPSILON < before:
        return Change("dropped", before, after)
    return Change("held", before, after)
