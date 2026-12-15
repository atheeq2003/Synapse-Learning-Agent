"""The map agent's proposal: its shape, and the checks code runs before anything is stored. Pure.

The model answers with one JSON object: the concepts it found (the topic itself is not listed) and
the prerequisite links between them. Nothing here reads or writes anything. A proposal that fails a
check is refused with one reason code; the caller stores nothing and says the reason in fixed text.
"""

from collections import deque
from collections.abc import Hashable, Iterable, Mapping
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_NAME_CHARS: Final = 80
MAX_DESCRIPTION_CHARS: Final = 200
# Schema bounds that protect memory. The node cap and depth limit are checked against config.
MAX_PROPOSED_NODES: Final = 200
MAX_PROPOSED_LINKS: Final = 1000

Refusal = Literal["schema", "duplicate", "cycle", "node_cap", "depth", "unlinked"]

REFUSAL_TEXT: Final[Mapping[Refusal, str]] = {
    "schema": "The proposed map has the wrong shape, or a link names a concept it does not list.",
    "duplicate": "The proposed map lists a concept or a link more than once.",
    "cycle": "The proposed map has a prerequisite loop, so it is not a valid order to learn in.",
    "node_cap": "The proposed map has more concepts than one map may hold.",
    "depth": "The proposed map has a prerequisite chain deeper than one map may go.",
    "unlinked": "The proposed map has a concept that is not a prerequisite of the topic.",
}
TOPIC_REFUSAL: Final = "The topic is not a name one map can be built for."
POLICY_REFUSAL: Final = "The topic was refused by the content policy."
ALLOWANCE_REFUSAL: Final = "You have used today's new maps. New maps reset at midnight UTC."


class ProposedNode(BaseModel):
    """One concept the model found: a name and one sentence of description (content only)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=MAX_NAME_CHARS)
    description: str = Field(default="", max_length=MAX_DESCRIPTION_CHARS)


class ProposedLink(BaseModel):
    """`prerequisite` must be understood before `dependent`. Both names are concepts of the map."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    prerequisite: str = Field(min_length=1, max_length=MAX_NAME_CHARS)
    dependent: str = Field(min_length=1, max_length=MAX_NAME_CHARS)


class MapProposal(BaseModel):
    """The model's whole answer. It has no field for state, mastery, due dates or a path."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    nodes: list[ProposedNode] = Field(max_length=MAX_PROPOSED_NODES)
    links: list[ProposedLink] = Field(max_length=MAX_PROPOSED_LINKS)


@dataclass(frozen=True, slots=True)
class CheckedNode:
    """A concept that passed the checks. Index 0 is the topic itself, at depth 0."""

    name: str
    description: str
    depth: int


@dataclass(frozen=True, slots=True)
class CheckedMap:
    """A map that passed every check: its concepts, and its links as (prerequisite, dependent)
    indexes into them."""

    nodes: tuple[CheckedNode, ...]
    links: tuple[tuple[int, int], ...]


def clean(name: str) -> str:
    """Trimmed, one space between words; capitals kept (the form a concept is stored in)."""
    return " ".join(name.split())


def key(name: str) -> str:
    """The form names are compared by: `clean`, lower case."""
    return clean(name).lower()


def _closes_loop[N: Hashable](graph: Mapping[N, Iterable[N]], edge: tuple[N, N]) -> bool:
    """True when adding `edge` (prerequisite, dependent) would close a loop. `graph` maps a concept
    to the concepts it is a prerequisite of."""
    source, target = edge
    if source == target:
        return True
    seen = {target}
    pending = [target]
    while pending:
        for following in graph.get(pending.pop(), ()):
            if following == source:
                return True
            if following not in seen:
                seen.add(following)
                pending.append(following)
    return False


def check_proposal(
    proposal: MapProposal, *, topic: str, max_nodes: int, max_depth: int
) -> CheckedMap | Refusal:
    """Check a proposal in code. Returns the checked map, or the first reason it fails.

    The order is fixed: names and duplicates, the node cap, links that name known concepts, loops,
    then that every concept is a prerequisite chain of the topic within the depth limit.
    """
    root_name = clean(topic)
    if not root_name:
        return "schema"
    index: dict[str, int] = {key(root_name): 0}
    nodes: list[CheckedNode] = [CheckedNode(root_name, "", 0)]
    for item in proposal.nodes:
        name = clean(item.name)
        if not name:
            return "schema"
        if key(name) in index:
            return "duplicate"
        index[key(name)] = len(nodes)
        nodes.append(CheckedNode(name, clean(item.description), -1))
    if len(nodes) > max_nodes:
        return "node_cap"
    if not proposal.links:
        return "schema"  # a map with nothing to learn first has no prerequisites to show
    graph: dict[int, set[int]] = {}
    links: list[tuple[int, int]] = []
    for link in proposal.links:
        prerequisite = index.get(key(link.prerequisite))
        dependent = index.get(key(link.dependent))
        if prerequisite is None or dependent is None:
            return "schema"
        if (prerequisite, dependent) in links:
            return "duplicate"
        if _closes_loop(graph, (prerequisite, dependent)):
            return "cycle"
        graph.setdefault(prerequisite, set()).add(dependent)
        links.append((prerequisite, dependent))
    depths = _depths_from_topic(links, len(nodes))
    if any(depth is None for depth in depths):
        return "unlinked"
    if any(depth is not None and depth > max_depth for depth in depths):
        return "depth"
    return CheckedMap(
        tuple(
            CheckedNode(node.name, node.description, int(depths[position] or 0))
            for position, node in enumerate(nodes)
        ),
        tuple(links),
    )


def _depths_from_topic(links: list[tuple[int, int]], count: int) -> list[int | None]:
    """The fewest prerequisite steps from the topic (index 0) to each concept, or None when the
    topic does not reach it. Walks from each dependent to its prerequisites."""
    needs: dict[int, list[int]] = {}
    for prerequisite, dependent in links:
        needs.setdefault(dependent, []).append(prerequisite)
    depths: list[int | None] = [None] * count
    depths[0] = 0
    queue: deque[int] = deque([0])
    while queue:
        current = queue.popleft()
        for prerequisite in needs.get(current, ()):
            if depths[prerequisite] is None:
                depths[prerequisite] = (depths[current] or 0) + 1
                queue.append(prerequisite)
    return depths
