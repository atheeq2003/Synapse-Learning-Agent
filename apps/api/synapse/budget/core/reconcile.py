"""Does the traced cost of each user match what the budget settled for them?

Both sides are integer micro-USD per user. A user matches when the traced cost is within 2% of
the settled spend. Rounding in the traced side (its cost is a float in USD) can differ by a few
micro-USD on a small account, so a difference up to `ROUNDING_FLOOR_MUSD` always matches. Pure:
no clock, no I/O.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Final

TOLERANCE: Final = Fraction(2, 100)
ROUNDING_FLOOR_MUSD: Final = 10


@dataclass(frozen=True, slots=True)
class Reconciliation:
    users: int  # every user seen on either side
    mismatched: tuple[str, ...]  # the `user_ref`s that are outside the tolerance, sorted
    # the largest |traced - settled| / settled among users with spend (0 when none)
    worst_ratio: float

    @property
    def ok(self) -> bool:
        return not self.mismatched


def allowed_difference(settled: int) -> Fraction:
    """The largest difference that still matches, for a user with `settled` micro-USD."""
    return max(TOLERANCE * settled, Fraction(ROUNDING_FLOOR_MUSD))


def matches(settled: int, traced: int) -> bool:
    if settled < 0 or traced < 0:
        raise ValueError("spend cannot be negative")
    return abs(traced - settled) <= allowed_difference(settled)


def reconcile(settled: Mapping[str, int], traced: Mapping[str, int]) -> Reconciliation:
    """Compare two maps of `user_ref` to micro-USD. A user missing on one side counts as zero."""
    refs = set(settled) | set(traced)
    mismatched = sorted(ref for ref in refs if not matches(settled.get(ref, 0), traced.get(ref, 0)))
    worst = 0.0
    for ref in refs:
        spend = settled.get(ref, 0)
        if spend > 0:
            worst = max(worst, abs(traced.get(ref, 0) - spend) / spend)
    return Reconciliation(users=len(refs), mismatched=tuple(mismatched), worst_ratio=worst)
