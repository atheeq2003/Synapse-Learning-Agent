"""The typed relations between concepts."""

from typing import Final, Literal

EdgeType = Literal[
    "prerequisite_of", "part_of", "similar_to", "generalizes", "contrasts_with", "applies_to"
]
EDGE_TYPES: Final[tuple[EdgeType, ...]] = (
    "prerequisite_of",
    "part_of",
    "similar_to",
    "generalizes",
    "contrasts_with",
    "applies_to",
)

# The edges that make two concepts related for the tutor's relate anchors (not prerequisites).
RELATE_EDGE_TYPES: Final[tuple[EdgeType, ...]] = ("similar_to", "generalizes", "contrasts_with")
