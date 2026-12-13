"""Planning a concept merge: which edges move to the surviving concept and which are dropped.

Pure: the edges are passed in and nothing is read or written. When concept `old` is merged into
`new`, every edge that names `old` is replaced by the same edge naming `new`. An edge is dropped
when it would become a loop on `new` (`src == dst`), when the surviving concept already has the
same edge, or when a prerequisite edge would close a cycle in the prerequisite graph. The cycle
check runs over the whole prerequisite graph as it is after the merge, so a merge can never leave
the graph cyclic.
"""

from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from typing import Literal

from synapse.graph.core.cycles import would_close_cycle

PREREQUISITE: Literal["prerequisite_of"] = "prerequisite_of"

type Edge[N: Hashable] = tuple[N, N, str]
type Drop = Literal["self_loop", "duplicate", "cycle"]


@dataclass(frozen=True, slots=True)
class MergePlan[N: Hashable]:
    """What the merge writes: remove `remove`, add `add`. `dropped` says why an edge is not kept."""

    remove: tuple[Edge[N], ...]
    add: tuple[Edge[N], ...]
    dropped: tuple[tuple[Edge[N], Drop], ...]


def plan_merge[N: Hashable](edges: Sequence[Edge[N]], old: N, new: N) -> MergePlan[N]:
    """The edge changes for merging `old` into `new`. `edges` is every edge of the graph as
    `(source, target, type)`; `old` and `new` must differ (the caller checks)."""
    if old == new:
        raise ValueError("a concept cannot be merged into itself")
    touched = tuple(edge for edge in edges if old in (edge[0], edge[1]))
    untouched = [edge for edge in edges if old not in (edge[0], edge[1])]
    present = set(untouched)
    prerequisites: dict[N, set[N]] = {}
    for source, target, kind in untouched:
        if kind == PREREQUISITE:
            prerequisites.setdefault(source, set()).add(target)

    add: list[Edge[N]] = []
    dropped: list[tuple[Edge[N], Drop]] = []
    for source, target, kind in touched:
        moved: Edge[N] = (
            new if source == old else source,
            new if target == old else target,
            kind,
        )
        if moved[0] == moved[1]:
            dropped.append((moved, "self_loop"))
            continue
        if moved in present:
            dropped.append((moved, "duplicate"))
            continue
        if kind == PREREQUISITE:
            if would_close_cycle(prerequisites, (moved[0], moved[1])):
                dropped.append((moved, "cycle"))
                continue
            prerequisites.setdefault(moved[0], set()).add(moved[1])
        present.add(moved)
        add.append(moved)
    return MergePlan(remove=touched, add=tuple(add), dropped=tuple(dropped))


def rebuild_candidates[N: Hashable](on_map: set[N], elsewhere: set[N], keep: N) -> set[N]:
    """The concepts a base map rebuild may remove: those on the map that no other base map uses,
    except the topic itself. Whether a candidate has evidence or other references is decided by
    the database (its foreign keys), not here."""
    return on_map - elsewhere - {keep}
