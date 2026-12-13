"""The personal map: what one learner sees of a base map, and the order to study it (AD-11).

Pure code, and no model call. The base map is shared and never changes; this view hides what
the learner knows, cuts the map at the calibrated depth, and orders what is left.

- **Visible:** within the shown depth and not Known. The topic root is always visible.
- **Path:** a topological order of the `prerequisite_of` edges over the visible concepts, with the
  root left out (it is the destination). The order is computed over every concept within the
  depth, then filtered, so hiding a concept never lets a later concept jump ahead of it. Ties go
  to the deeper concept (further from the topic), then the earlier map position, then the id.
- **Known hidden:** how many Known concepts within the depth the learner can reveal.
"""

import heapq
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

# The states `learning` hands over. The two modules agree on these words, not on imports. A
# Learned concept is pruned from the map (shown again by Reveal); the others stay visible.
State = Literal["unknown", "learning", "fading", "learned"]
UNKNOWN: Final[State] = "unknown"
LEARNED: Final[State] = "learned"
# A faded concept was Learned: it is known on the path (its review is due, which is not a re-learn).
KNOWN: Final[frozenset[State]] = frozenset({"fading", "learned"})


@dataclass(frozen=True, slots=True)
class BaseNode:
    id: UUID
    depth: int  # 0 is the topic root; its prerequisites are 1, 2, ...
    position: int  # the order the map stored the node in


@dataclass(frozen=True, slots=True)
class BaseMap:
    root_id: UUID
    nodes: Sequence[BaseNode]
    edges: Sequence[tuple[UUID, UUID]]  # (prerequisite, concept that needs it)


@dataclass(frozen=True, slots=True)
class PrivateExtensions:
    """What this learner added to a map by asking for more depth: their nodes and edges.
    `requested` holds the nodes the learner asked for, which show even below the calibrated
    depth. Empty when they asked for nothing."""

    nodes: Sequence[BaseNode] = ()
    edges: Sequence[tuple[UUID, UUID]] = ()
    requested: frozenset[UUID] = frozenset()


@dataclass(frozen=True, slots=True)
class Calibration:
    shown_depth: int


@dataclass(frozen=True, slots=True)
class NodeView:
    id: UUID
    state: State
    visible: bool
    revealable: bool = False  # hidden only because it is Learned, within the shown depth


@dataclass(frozen=True, slots=True)
class PersonalMap:
    nodes: tuple[NodeView, ...]
    path: tuple[UUID, ...]
    known_hidden: int = field(default=0)


def personal_map(
    base_map: BaseMap,
    private_extensions: PrivateExtensions,
    states: Mapping[UUID, State],
    calibration: Calibration,
    now: datetime,
) -> PersonalMap:
    """The learner's view. `states` holds effective states at `now`; a missing one is Unknown."""
    del now  # Fading is decided by `learning` from the clock, not here
    nodes = [*base_map.nodes, *private_extensions.nodes]
    edges = [*base_map.edges, *private_extensions.edges]
    asked = private_extensions.requested
    within = {n.id: n for n in nodes if n.depth <= calibration.shown_depth or n.id in asked}
    within[base_map.root_id] = next(
        (n for n in nodes if n.id == base_map.root_id), BaseNode(base_map.root_id, 0, -1)
    )

    def state_of(node_id: UUID) -> State:
        return states.get(node_id, UNKNOWN)

    views = tuple(
        NodeView(
            n.id,
            state_of(n.id),
            n.id in within and (n.id == base_map.root_id or state_of(n.id) not in KNOWN),
            n.id in within and n.id != base_map.root_id and state_of(n.id) in KNOWN,
        )
        for n in nodes
    )
    on_path = {v.id for v in views if v.visible and v.id != base_map.root_id}
    order = topological_order(list(within.values()), edges)
    known_hidden = sum(1 for n in within if n != base_map.root_id and state_of(n) in KNOWN)
    return PersonalMap(views, tuple(n for n in order if n in on_path), known_hidden)


def topological_order(nodes: Sequence[BaseNode], edges: Sequence[tuple[UUID, UUID]]) -> list[UUID]:
    """Prerequisites before the concepts that need them. Edges to a concept not in `nodes` are
    ignored. A cycle (which the graph never stores) leaves its members last, in tie-break order."""
    by_id = {n.id: n for n in nodes}

    def rank(node_id: UUID) -> tuple[int, int, str]:
        n = by_id[node_id]
        return (-n.depth, n.position, str(n.id))

    waiting = dict.fromkeys(by_id, 0)
    needed_by: dict[UUID, list[UUID]] = {}
    for src, dst in set(edges):
        if src in by_id and dst in by_id and src != dst:
            waiting[dst] += 1
            needed_by.setdefault(src, []).append(dst)
    ready = [(rank(i), i) for i, count in waiting.items() if count == 0]
    heapq.heapify(ready)
    order: list[UUID] = []
    while ready:
        _, current = heapq.heappop(ready)
        order.append(current)
        for dependent in needed_by.get(current, ()):
            waiting[dependent] -= 1
            if waiting[dependent] == 0:
                heapq.heappush(ready, (rank(dependent), dependent))
    placed = set(order)
    order.extend(sorted((i for i in by_id if i not in placed), key=rank))
    return order
