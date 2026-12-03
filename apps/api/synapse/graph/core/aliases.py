"""Alias resolution: a retired id points at the concept that replaced it. Pure."""

from collections.abc import Hashable, Mapping


def resolve[N: Hashable](aliases: Mapping[N, N], concept_id: N) -> N:
    """Follow `old -> new` links to the surviving id.

    An id with no alias is its own answer. A loop in the data (which merges never write) stops at
    the first repeated id and returns the last id seen, so a bad row cannot hang a read.
    """
    seen = {concept_id}
    current = concept_id
    while current in aliases:
        following = aliases[current]
        if following in seen:
            break
        seen.add(following)
        current = following
    return current
