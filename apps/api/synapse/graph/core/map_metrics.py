"""Scoring a generated base map against a hand-built reference graph. Pure: no I/O, no clock.

The reference graph is built by hand from public syllabi and frozen in git before a generator
runs on its topic. A generated map is a list of concept names and `(prerequisite, concept)` edges
by name. Four numbers come out:

- **Essential recall:** the share of the reference's essential concepts the map contains.
- **Node precision:** the share of the map's concepts that match any reference concept
  (essential or acceptable). A concept that matches nothing counts against it.
- **Order correctness:** among reference edges whose two ends both appear in the map, the share
  whose prerequisite comes before its concept in the map's own study order (a topological order of
  the map's edges; ties go to the order the generator listed the concepts).
- **Acyclic:** whether the map's edges contain no loop.

A map name matches a reference concept when their `name_key` forms are equal, for the concept's
name or any of its aliases. Matching is deliberately plain so the scores are easy to reproduce.
"""

import heapq
from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from synapse.graph.core.dedup import name_key

MIN_CONCEPTS: Final = 12
MAX_CONCEPTS: Final = 25
MIN_SOURCES: Final = 2

Label = Literal["essential", "acceptable"]


class RefConcept(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    label: Label
    root: bool = False


class RefSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str = Field(pattern=r"^https://")
    note: str = Field(min_length=1)


class Reference(BaseModel):
    """A reference graph as stored in `evals/map_quality/<topic>.json`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    topic: str = Field(min_length=1)
    frozen_on: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    sources: list[RefSource]
    method: str = Field(min_length=1)
    concepts: list[RefConcept]
    edges: list[tuple[str, str]]  # (prerequisite id, concept id)


class GeneratedMap(BaseModel):
    """What a generator produced, by name. The shape of a recorded fixture's `map`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    concepts: list[str]
    edges: list[tuple[str, str]]  # (prerequisite name, concept name)


class BaselineConcept(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=80)
    prerequisites: list[str] = Field(default_factory=list, max_length=12)


class BaselineMap(BaseModel):
    """What the plain baseline prompt answers in one call: concepts with their prerequisites."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    concepts: list[BaselineConcept] = Field(max_length=40)

    def to_generated(self) -> GeneratedMap:
        return GeneratedMap(
            concepts=[c.name for c in self.concepts],
            edges=[(p, c.name) for c in self.concepts for p in c.prerequisites],
        )


@dataclass(frozen=True, slots=True)
class Scores:
    essential_recall: float
    node_precision: float
    order_correctness: float
    acyclic: bool
    matched: int
    unmatched: tuple[str, ...]
    missing_essential: tuple[str, ...]


def has_cycle[N: Hashable](nodes: Iterable[N], edges: Iterable[tuple[N, N]]) -> bool:
    """True when the edges contain a loop, a self-edge included. Edges to unlisted nodes are
    ignored."""
    return bool(_order(list(dict.fromkeys(nodes)), edges)[1])


def validate_reference(ref: Reference) -> list[str]:
    """Problems that make a reference graph unusable; empty when it is sound."""
    problems: list[str] = []
    ids = [c.id for c in ref.concepts]
    known = set(ids)
    if len(known) != len(ids):
        problems.append("duplicate concept ids")
    if not MIN_CONCEPTS <= len(ids) <= MAX_CONCEPTS:
        problems.append(f"needs {MIN_CONCEPTS} to {MAX_CONCEPTS} concepts, has {len(ids)}")
    if len({s.url for s in ref.sources}) < MIN_SOURCES:
        problems.append(f"needs at least {MIN_SOURCES} distinct sources")
    roots = [c.id for c in ref.concepts if c.root]
    if len(roots) != 1:
        problems.append("needs exactly one root concept")
    if not any(c.label == "essential" for c in ref.concepts):
        problems.append("needs at least one essential concept")
    if len(set(ref.edges)) != len(ref.edges):
        problems.append("duplicate edges")
    bad = [e for e in ref.edges if e[0] not in known or e[1] not in known or e[0] == e[1]]
    if bad:
        problems.append(f"edges with an unknown or identical end: {bad}")
    good = [e for e in ref.edges if e not in bad]
    if has_cycle(ids, good):
        problems.append("edges contain a cycle")
    if len(roots) == 1:
        stranded = sorted(known - _reaches(roots[0], good))
        if stranded:
            problems.append(f"concepts that never lead to the root: {stranded}")
    owner: dict[str, str] = {}
    for concept in ref.concepts:
        for form in (concept.name, *concept.aliases):
            other = owner.setdefault(name_key(form), concept.id)
            if other != concept.id:
                problems.append(f"{form!r} names both {other} and {concept.id}")
    return problems


def score(ref: Reference, generated: GeneratedMap) -> Scores:
    """Score `generated` against `ref`."""
    by_key: dict[str, str] = {}
    for concept in ref.concepts:
        for form in (concept.name, *concept.aliases):
            by_key.setdefault(name_key(form), concept.id)
    names = list(dict.fromkeys(k for k in map(name_key, generated.concepts) if k))
    matched_of = {k: by_key[k] for k in names if k in by_key}  # map name -> reference id
    found = set(matched_of.values())
    essential = [c for c in ref.concepts if c.label == "essential"]
    missing = tuple(c.name for c in essential if c.id not in found)
    recall = (len(essential) - len(missing)) / len(essential) if essential else 0.0
    precision = len(matched_of) / len(names) if names else 0.0

    in_map = set(names)
    edges = [
        (a, b)
        for a, b in ((name_key(x), name_key(y)) for x, y in generated.edges)
        if a in in_map and b in in_map
    ]
    order, stuck = _order(names, edges)
    place = {key: i for i, key in enumerate(order)}
    first: dict[str, int] = {}  # reference id -> earliest place among names that matched it
    for key, ref_id in matched_of.items():
        first[ref_id] = min(first.get(ref_id, place[key]), place[key])
    checked = [(a, b) for a, b in ref.edges if a in first and b in first]
    right = sum(1 for a, b in checked if first[a] < first[b])
    return Scores(
        essential_recall=recall,
        node_precision=precision,
        order_correctness=right / len(checked) if checked else 0.0,
        acyclic=not stuck,
        matched=len(matched_of),
        unmatched=tuple(k for k in names if k not in matched_of),
        missing_essential=missing,
    )


def _order[N: Hashable](
    nodes: Sequence[N], edges: Iterable[tuple[N, N]]
) -> tuple[list[N], list[N]]:
    """`(order, stuck)`. A topological order with ties to the earlier-listed node. Nodes a loop
    keeps out (`stuck`) are appended last in listed order, so every node has a place."""
    index = {n: i for i, n in enumerate(nodes)}
    waiting = dict.fromkeys(nodes, 0)
    needed_by: dict[N, list[N]] = {}
    for a, b in set(edges):
        if a in index and b in index:
            waiting[b] += 1  # a self-edge waits on itself, so it is stuck
            needed_by.setdefault(a, []).append(b)
    heap = [index[n] for n, w in waiting.items() if w == 0]
    heapq.heapify(heap)
    out: list[N] = []
    while heap:
        current = nodes[heapq.heappop(heap)]
        out.append(current)
        for following in needed_by.get(current, ()):
            waiting[following] -= 1
            if waiting[following] == 0:
                heapq.heappush(heap, index[following])
    placed = set(out)
    stuck = [n for n in nodes if n not in placed]
    return [*out, *stuck], stuck


def _reaches(root: str, edges: Iterable[tuple[str, str]]) -> set[str]:
    """Every concept with a path of edges to `root`, `root` included."""
    before: dict[str, list[str]] = {}
    for a, b in edges:
        before.setdefault(b, []).append(a)
    seen = {root}
    stack = [root]
    while stack:
        for a in before.get(stack.pop(), ()):
            if a not in seen:
                seen.add(a)
                stack.append(a)
    return seen
