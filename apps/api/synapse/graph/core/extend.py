"""Extending a map below one concept. Pure: the caller passes every input.

A learner asks for more levels under one concept. The model proposes prerequisites for each new
concept in turn, nearest first, as it does for a base map. `ExtendState` decides what is kept:

- a blank name, or the concept itself, adds nothing;
- a name already on the map (or added earlier in this extension) is reused: only an edge is added,
  so a concept appears once;
- a new name below the requested depth, or past the node cap, is dropped;
- an edge between two concepts already on the map is dropped: the map's edges are shared, so an
  extension only adds concepts and the edges that reach them;
- an edge that would close a loop is dropped and remembered, so the finished map can list it.

Depths are absolute map depths (the topic is 0), so a child shows at the depth it sits at even
when that is below the learner's calibrated depth. Nothing here reads or stores anything.
"""

from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Final

from synapse.graph.core.build import BuildNode, Offer
from synapse.graph.core.cycles import would_close_cycle
from synapse.graph.core.dedup import clean_name, name_key

# Levels a learner may ask for below one concept, and new concepts one extension may add. The
# settings hold the values an instance runs with; these are the hard ceilings of the request.
MAX_EXTEND_DEPTH: Final = 3
MAX_EXTEND_NODES: Final = 40


class ExtendError(ValueError):
    """The caller asked for something `ExtendState` cannot start from (not on the map, or a bad
    size). A programming error, never a model answer."""


@dataclass(slots=True)
class ExtendState:
    """The map as it grows under one concept. `known` holds the name keys already on the map,
    with their depths; `known_edges` are the map's prerequisite edges, so a loop through the map
    is caught too."""

    concept_key: str
    steps: int  # levels to add below the concept; the concept's children are one step down
    max_nodes: int  # new concepts this extension may add
    known: Mapping[str, tuple[str, int]]  # name key -> (display name, depth on the map)
    known_edges: Iterable[tuple[str, str]] = ()
    nodes: dict[str, BuildNode] = field(default_factory=dict)  # new concepts only
    edges: list[tuple[str, str]] = field(default_factory=list)
    dropped_edges: list[tuple[str, str]] = field(default_factory=list)
    _depth: dict[str, int] = field(default_factory=dict)
    _names: dict[str, str] = field(default_factory=dict)
    _graph: dict[str, set[str]] = field(default_factory=dict)
    _waiting: deque[str] = field(default_factory=deque)

    def __post_init__(self) -> None:
        if not 1 <= self.steps <= MAX_EXTEND_DEPTH:
            raise ExtendError("an extension adds one to three levels")
        if not 1 <= self.max_nodes <= MAX_EXTEND_NODES:
            raise ExtendError("an extension adds one to forty concepts")
        if self.concept_key not in self.known:
            raise ExtendError("the concept is not on the map")
        self._depth = {key: depth for key, (_, depth) in self.known.items()}
        self._names = {key: name for key, (name, _) in self.known.items()}
        for src, dst in self.known_edges:
            self._graph.setdefault(src, set()).add(dst)
        self._waiting.append(self.concept_key)

    @property
    def limit(self) -> int:
        """The deepest absolute depth a new concept may sit at."""
        return self._depth[self.concept_key] + self.steps

    def next_to_expand(self) -> BuildNode | None:
        """The next new concept to ask prerequisites for, nearest the concept first. The concept
        itself is the first one asked. None when nothing more can be reached."""
        while self._waiting:
            key = self._waiting.popleft()
            if self._depth[key] < self.limit:
                return self._node(key)
        return None

    def offer(self, concept_key: str, name: str, description: str = "") -> Offer:
        """Consider `name` as a prerequisite of the concept `concept_key` (already on the map or
        added by this extension)."""
        if concept_key not in self._depth:
            raise ExtendError("offer to a concept that is not on the map")
        name = clean_name(name)
        key = name_key(name)
        if not key:
            return Offer(dropped="blank")
        if key == concept_key:
            return Offer(dropped="self")
        if self._depth[concept_key] >= self.limit:
            return Offer(dropped="depth")
        if key not in self.nodes and concept_key not in self.nodes and key in self._depth:
            # Both ends are on the map already. Its edges are shared and read by every learner
            # who has it, so an extension only adds concepts and the edges that reach them.
            return Offer(dropped="known")
        node: BuildNode | None = None
        if key not in self._depth:
            if len(self.nodes) >= self.max_nodes:
                return Offer(dropped="node_cap")
            depth = self._depth[concept_key] + 1
            node = BuildNode(key, name, clean_name(description), depth, len(self.nodes))
            self.nodes[key] = node
            self._depth[key] = depth
            self._names[key] = name
            self._waiting.append(key)
        edge = (key, concept_key)
        if concept_key in self._graph.get(key, ()):
            return Offer(node=node, dropped="duplicate_edge")
        if would_close_cycle(self._graph, edge):
            self.dropped_edges.append(edge)
            return Offer(node=node, dropped="cycle")
        self._graph.setdefault(key, set()).add(concept_key)
        self.edges.append(edge)
        return Offer(node=node, edge=edge)

    def _node(self, key: str) -> BuildNode:
        if key in self.nodes:
            return self.nodes[key]
        return BuildNode(key, self._names[key], "", self._depth[key], -1)
