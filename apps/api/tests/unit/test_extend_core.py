"""The extension checks: pure rules, with property tests for the invariants they promise."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from synapse.graph.core.build import BuildNode
from synapse.graph.core.cycles import acyclic_subset
from synapse.graph.core.extend import MAX_EXTEND_DEPTH, ExtendError, ExtendState

# A map: "root" at depth 0, "mid" (1) and "base" (2). Edges are (prerequisite, needs it):
# mid is a prerequisite of root, base is a prerequisite of mid.
KNOWN = {
    "root": ("Root", 0),
    "mid": ("Mid", 1),
    "base": ("Base", 2),
}
KNOWN_EDGES = [("mid", "root"), ("base", "mid")]


def state(concept: str = "mid", steps: int = 2, max_nodes: int = 10) -> ExtendState:
    return ExtendState(
        concept_key=concept,
        steps=steps,
        max_nodes=max_nodes,
        known=KNOWN,
        known_edges=KNOWN_EDGES,
    )


def test_a_new_child_sits_one_level_below_its_concept() -> None:
    s = state(concept="mid", steps=2)
    offer = s.offer("mid", "Algebra", "Symbols for numbers")
    assert offer.node == BuildNode("algebra", "Algebra", "Symbols for numbers", 2, 0)
    assert offer.edge == ("algebra", "mid")
    assert offer.dropped is None


def test_expansion_starts_from_the_concept_and_stops_at_the_depth() -> None:
    # mid is at depth 1 and two steps reach depth 3: children at 2 are asked, depth 3 is not.
    s = state(concept="mid", steps=2)
    first = s.next_to_expand()
    assert first is not None
    assert (first.key, first.name) == ("mid", "Mid")  # the display name comes from the map
    s.offer("mid", "Algebra")
    s.offer("mid", "Logic")
    nxt = s.next_to_expand()
    assert nxt is not None and nxt.key == "algebra"
    s.offer("algebra", "Counting")  # depth 3, the deepest level: a leaf
    assert s.next_to_expand() is not None  # logic, at depth 2, is asked
    assert s.next_to_expand() is None  # counting is at the limit: never asked

    # With one step, the children of the concept are the last level and are never asked.
    leaf = state(concept="mid", steps=1)
    leaf.next_to_expand()
    leaf.offer("mid", "Algebra")
    assert leaf.next_to_expand() is None


def test_a_name_on_the_map_is_reused_not_repeated() -> None:
    s = state(concept="mid")
    offer = s.offer("mid", "Base", "again")
    assert offer.node is None
    assert "base" not in s.nodes
    # Base and mid are both on the map: the map's own edges are not changed by an extension.
    assert offer.dropped == "known"
    assert s.edges == []


def test_an_edge_between_two_concepts_on_the_map_is_never_added() -> None:
    s = state(concept="root", steps=2)
    offer = s.offer("root", "Mid")  # mid is already a prerequisite of root
    assert offer.dropped == "known"
    assert s.edges == [] and s.dropped_edges == []


def test_a_new_concept_that_would_close_a_loop_through_the_map_is_dropped() -> None:
    # The map says mid is a prerequisite of root and base of mid. A new concept N that is a
    # prerequisite of base cannot have mid as its own prerequisite: that would close a loop.
    s = state(concept="base", steps=2)
    assert s.offer("base", "N").edge == ("n", "base")
    offer = s.offer("n", "Mid")
    assert offer.node is None
    assert offer.dropped == "cycle"
    assert s.dropped_edges == [("mid", "n")]


def test_blank_and_self_names_are_dropped() -> None:
    s = state(concept="mid")
    assert s.offer("mid", "   ").dropped == "blank"
    assert s.offer("mid", "Mid").dropped == "self"
    assert s.nodes == {}


def test_a_duplicate_edge_adds_nothing() -> None:
    s = state(concept="mid")
    first = s.offer("mid", "Algebra")
    again = s.offer("mid", "algebra")
    assert first.edge == ("algebra", "mid")
    assert again.dropped == "duplicate_edge"
    assert s.edges == [("algebra", "mid")]


def test_a_loop_inside_the_extension_is_dropped_and_remembered() -> None:
    s = state(concept="mid", steps=3)
    s.offer("mid", "Algebra")  # algebra is a prerequisite of mid
    s.offer("algebra", "Counting")  # counting is a prerequisite of algebra
    back = s.offer("counting", "Algebra")  # algebra would then need counting: a loop
    assert back.dropped == "cycle"
    assert ("algebra", "counting") in s.dropped_edges


def test_the_depth_limit_drops_children_past_the_last_level() -> None:
    s = state(concept="mid", steps=1)
    s.offer("mid", "Algebra")  # depth 2, the limit
    offer = s.offer("algebra", "Counting")  # algebra is at the limit: no child
    assert offer.dropped == "depth"
    assert "counting" not in s.nodes


def test_the_node_cap_drops_new_concepts_but_keeps_reuse() -> None:
    s = state(concept="mid", steps=2, max_nodes=1)
    assert s.offer("mid", "Algebra").node is not None
    capped = s.offer("mid", "Logic")
    assert capped.dropped == "node_cap"
    reused = s.offer("mid", "Base")  # on the map already, and the edge is the map's own
    assert reused.dropped == "known"


def test_the_request_limits_are_checked_and_the_concept_must_be_on_the_map() -> None:
    with pytest.raises(ExtendError):
        state(steps=0)
    with pytest.raises(ExtendError):
        state(steps=MAX_EXTEND_DEPTH + 1)
    with pytest.raises(ExtendError):
        state(max_nodes=0)
    with pytest.raises(ExtendError):
        ExtendState("ghost", 1, 5, KNOWN, KNOWN_EDGES)
    with pytest.raises(ExtendError):
        state().offer("ghost", "Algebra")


names = st.sampled_from(["A", "B", "C", "D", "E", "mid", "Root", "base", "  ", "Base", "F", "a"])


@given(
    st.lists(names, max_size=60),
    st.integers(min_value=1, max_value=MAX_EXTEND_DEPTH),
    st.integers(min_value=1, max_value=12),
    st.sampled_from(["mid", "root", "base"]),
)
def test_whatever_the_model_proposes_the_map_stays_sound(
    proposals: list[str], steps: int, max_nodes: int, concept: str
) -> None:
    s = ExtendState(concept, steps, max_nodes, KNOWN, KNOWN_EDGES)
    # The worker's order: each concept asked for prerequisites in turn, nearest first, three
    # names at a time; whatever is left over is offered to the concept itself.
    queue = list(proposals)
    while (node := s.next_to_expand()) is not None:
        for name in queue[:3]:
            s.offer(node.key, name)
        del queue[:3]
    for name in queue:
        s.offer(concept, name)

    # New concepts are never on the map already, never repeated, and within the caps.
    assert set(s.nodes).isdisjoint(KNOWN)
    assert len(s.nodes) <= max_nodes
    limit = KNOWN[concept][1] + steps
    assert all(node.depth <= limit for node in s.nodes.values())
    # Every kept edge joins two different concepts, and no edge is kept twice.
    assert len(set(s.edges)) == len(s.edges)
    assert all(src != dst for src, dst in s.edges)
    # Every kept edge reaches a concept this extension added: the map's own edges stay as they are.
    assert all(src in s.nodes or dst in s.nodes for src, dst in s.edges)
    # The whole graph (map plus extension) is acyclic: checked again from scratch.
    kept, dropped = acyclic_subset([*KNOWN_EDGES, *s.edges])
    assert dropped == []
    assert len(kept) == len(KNOWN_EDGES) + len(s.edges)
