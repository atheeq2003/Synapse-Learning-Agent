"""Accepting nodes and edges while a base map is built. Pure: the caller passes every input in.

The model proposes prerequisites for one concept at a time. `BuildState` decides what is kept:
a name that is blank, repeats a node already kept or names the concept itself adds nothing; a node
past the depth or node cap is dropped; an edge that would close a loop is dropped and remembered
so the finished map can list it. Nothing here reads or stores anything.
"""

from collections import deque
from dataclasses import dataclass, field
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from synapse.graph.core.cycles import would_close_cycle
from synapse.graph.core.dedup import clean_name, name_key

MAX_NAME_CHARS: Final = 80
MAX_DESCRIPTION_CHARS: Final = 200
MAX_PREREQUISITES: Final = 8

Drop = Literal["blank", "self", "duplicate_edge", "cycle", "depth", "node_cap", "known"]


class Prerequisite(BaseModel):
    """One concept the model says must be understood first: content only."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=MAX_NAME_CHARS)
    description: str = Field(default="", max_length=MAX_DESCRIPTION_CHARS)


class Prerequisites(BaseModel):
    """What the `large` model answers for one concept."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    prerequisites: list[Prerequisite] = Field(max_length=MAX_PREREQUISITES)


@dataclass(frozen=True, slots=True)
class BuildNode:
    key: str  # the normalised name; stands for the concept until the map is committed
    name: str
    description: str
    depth: int
    position: int


@dataclass(frozen=True, slots=True)
class Offer:
    """What happened to one proposed prerequisite: a new node, a new edge, or why neither."""

    node: BuildNode | None = None
    edge: tuple[str, str] | None = None  # (prerequisite key, concept key)
    dropped: Drop | None = None


@dataclass(slots=True)
class BuildState:
    """The map so far. The root is depth 0; a prerequisite is one level deeper than its concept."""

    root_name: str
    max_depth: int
    max_nodes: int
    nodes: dict[str, BuildNode] = field(default_factory=dict)
    edges: list[tuple[str, str]] = field(default_factory=list)
    dropped_edges: list[tuple[str, str]] = field(default_factory=list)
    _graph: dict[str, set[str]] = field(default_factory=dict)
    _waiting: deque[str] = field(default_factory=deque)

    def __post_init__(self) -> None:
        if self.max_depth < 1 or self.max_nodes < 2:
            raise ValueError("a map needs at least depth 1 and two nodes")
        name = clean_name(self.root_name)
        root = BuildNode(name_key(name), name, "", 0, 0)
        self.nodes[root.key] = root
        self._waiting.append(root.key)

    @property
    def root(self) -> BuildNode:
        return next(iter(self.nodes.values()))

    def next_to_expand(self) -> BuildNode | None:
        """The next concept to ask prerequisites for, nearest the root first; none when done."""
        while self._waiting:
            node = self.nodes[self._waiting.popleft()]
            if node.depth < self.max_depth:
                return node
        return None

    def offer(self, concept_key: str, name: str, description: str = "") -> Offer:
        """Consider `name` as a prerequisite of the concept `concept_key`."""
        concept = self.nodes[concept_key]
        name = clean_name(name)
        key = name_key(name)
        if not key:
            return Offer(dropped="blank")
        if key == concept_key:
            return Offer(dropped="self")
        if concept.depth >= self.max_depth:
            return Offer(dropped="depth")
        node: BuildNode | None = None
        if key not in self.nodes:
            if len(self.nodes) >= self.max_nodes:
                return Offer(dropped="node_cap")
            node = BuildNode(key, name, clean_name(description), concept.depth + 1, len(self.nodes))
            self.nodes[key] = node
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

    @property
    def full(self) -> bool:
        return len(self.nodes) >= self.max_nodes
