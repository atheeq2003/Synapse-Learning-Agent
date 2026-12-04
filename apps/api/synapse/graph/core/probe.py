"""Which concepts the frontier probe asks about. Pure: no clock, no randomness.

The learning path lists what the learner still has to study, prerequisites first. Somewhere along
it their knowledge ends: everything before that point they already know. The probe asks about 3
to 5 concepts spread around the likely end, so that a few answers place it.

The calibration guess: a learner who asked for a deep map (or said they are new) is likelier to
know less, so the frontier sits early on the path; a learner who asked for a quick overview, or
said they are experienced, is likelier to know more, so it sits late. `shown_depth` out of
`max_depth` sets that fraction. Ties go to the concept earlier on the path, then to the smaller id,
so the same input always gives the same concepts.
"""

from collections.abc import Collection, Sequence
from typing import Final
from uuid import UUID

MIN_CONCEPTS: Final = 3
MAX_CONCEPTS: Final = 5
# Distance between two probed concepts, as a fraction of the path.
SPREAD: Final = 0.2


def frontier_fraction(shown_depth: int, max_depth: int) -> float:
    """Where on the path (0 = first concept, 1 = last) the learner's knowledge most likely ends."""
    if max_depth < 1:
        return 0.5
    depth = max(1, min(shown_depth, max_depth))
    return 1.0 - depth / (max_depth + 1)


def pick_probe_concepts(
    path: Sequence[UUID],
    eligible: Collection[UUID],
    *,
    shown_depth: int,
    max_depth: int,
) -> list[UUID]:
    """3 to 5 concepts from `path` that are in `eligible` (they have checked questions), most
    advanced first (the order to ask them in). Empty when fewer than 3 are eligible."""
    ok = set(eligible)
    candidates = list(dict.fromkeys(c for c in path if c in ok))
    if len(candidates) < MIN_CONCEPTS:
        return []
    at = {concept: index for index, concept in enumerate(path)}
    count = min(MAX_CONCEPTS, len(candidates))
    centre = frontier_fraction(shown_depth, max_depth)
    last = max(len(path) - 1, 1)
    picked: list[UUID] = []
    for slot in range(count):
        target = min(1.0, max(0.0, centre + (slot - (count - 1) / 2) * SPREAD)) * last
        best = min(
            (c for c in candidates if c not in picked),
            key=lambda c: (abs(at[c] - target), at[c], str(c)),
        )
        picked.append(best)
    return sorted(picked, key=lambda c: (-at[c], str(c)))
