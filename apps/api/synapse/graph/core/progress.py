"""Counts of a topic's concepts by state, for the Topics list. Pure."""

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class StateCounts:
    """Concepts per state, in the order the progress bar shows them."""

    learned: int
    fading: int
    learning: int
    unknown: int

    @property
    def total(self) -> int:
        return self.learned + self.fading + self.learning + self.unknown


def count_states(states: Iterable[str]) -> StateCounts:
    """Count states by name. `known` is what learning hands over before the mastery model
    exists, and it reads as Learned. A word nobody knows counts as Unknown, never dropped, so
    the counts always add up to the concepts given."""
    learned = fading = learning = unknown = 0
    for state in states:
        if state in ("known", "learned"):
            learned += 1
        elif state == "fading":
            fading += 1
        elif state == "learning":
            learning += 1
        else:
            unknown += 1
    return StateCounts(learned, fading, learning, unknown)
