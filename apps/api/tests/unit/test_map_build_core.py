import json
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from synapse.graph.core.build import BuildState, Prerequisites
from synapse.graph.core.cycles import would_close_cycle
from synapse.graph.core.events import (
    DroppedEdge,
    MapDone,
    MapEdge,
    MapEvent,
    MapFailed,
    MapNode,
    MapProgress,
    fields,
    stream_key,
)
from synapse.platform.llm.schema_guard import forbidden_fields


def state(max_depth: int = 3, max_nodes: int = 20) -> BuildState:
    return BuildState("Calculus", max_depth=max_depth, max_nodes=max_nodes)


def test_root_is_depth_zero_and_expanded_first() -> None:
    s = state()
    assert (s.root.key, s.root.depth) == ("calculus", 0)
    assert s.next_to_expand() == s.root
    assert s.next_to_expand() is None


def test_offer_adds_a_node_and_an_edge_one_level_deeper() -> None:
    s = state()
    offer = s.offer("calculus", "  Limits ", "About limits")
    assert offer.node is not None
    assert (offer.node.key, offer.node.name, offer.node.depth, offer.node.position) == (
        "limits",
        "Limits",
        1,
        1,
    )
    assert offer.edge == ("limits", "calculus")
    assert offer.dropped is None


def test_expansion_is_breadth_first_and_stops_at_max_depth() -> None:
    s = state(max_depth=2)
    assert s.next_to_expand() == s.root
    s.offer("calculus", "Limits")
    s.offer("calculus", "Functions")
    s.offer("limits", "Sequences")
    order = [s.next_to_expand(), s.next_to_expand()]
    assert [n.key for n in order if n] == ["limits", "functions"]
    assert s.next_to_expand() is None  # "sequences" is at the maximum depth
    assert s.offer("sequences", "Numbers").dropped == "depth"


@pytest.mark.parametrize(
    ("name", "reason"),
    [("   ", "blank"), ("calculus", "self"), ("  CALCULUS ", "self")],
)
def test_blank_and_self_names_are_dropped(name: str, reason: str) -> None:
    offer = state().offer("calculus", name)
    assert (offer.node, offer.edge, offer.dropped) == (None, None, reason)


def test_known_name_reuses_the_node_and_adds_only_the_edge() -> None:
    s = state()
    s.offer("calculus", "Limits")
    s.offer("calculus", "Functions")
    offer = s.offer("limits", "functions")
    assert offer.node is None
    assert offer.edge == ("functions", "limits")
    assert len(s.nodes) == 3


def test_repeated_edge_is_a_duplicate_not_a_drop_list_entry() -> None:
    s = state()
    s.offer("calculus", "Limits")
    again = s.offer("calculus", "limits")
    assert (again.node, again.edge, again.dropped) == (None, None, "duplicate_edge")
    assert s.dropped_edges == []


def test_cycle_edge_is_dropped_and_remembered() -> None:
    s = state()
    s.offer("calculus", "Limits")  # limits -> calculus
    s.offer("limits", "Calculus")  # calculus -> limits would close a loop
    s.offer("calculus", "Functions")
    s.offer("functions", "Limits")  # fine: limits -> functions
    bad = s.offer("limits", "Functions")  # functions -> limits closes limits -> functions
    assert bad.dropped == "cycle"
    assert ("functions", "limits") in s.dropped_edges
    assert ("calculus", "limits") in s.dropped_edges


def test_node_cap_stops_new_nodes_but_keeps_edges_between_known_ones() -> None:
    s = state(max_nodes=3)
    s.offer("calculus", "Limits")
    s.offer("calculus", "Functions")
    assert s.full
    assert s.offer("calculus", "Sets").dropped == "node_cap"
    assert s.offer("limits", "Functions").edge == ("functions", "limits")


def test_a_map_needs_room() -> None:
    with pytest.raises(ValueError, match="depth"):
        BuildState("x", max_depth=0, max_nodes=5)
    with pytest.raises(ValueError, match="depth"):
        BuildState("x", max_depth=2, max_nodes=1)


def test_prerequisites_model_is_content_only_and_bounded() -> None:
    assert forbidden_fields(Prerequisites) == []
    Prerequisites.model_validate_json('{"prerequisites": []}')
    with pytest.raises(ValidationError):
        Prerequisites.model_validate_json('{"prerequisites": [{"name": ""}]}')
    with pytest.raises(ValidationError):
        Prerequisites.model_validate_json('{"prerequisites": [{"name": "a", "state": "x"}]}')
    too_many = {"prerequisites": [{"name": f"n{i}"} for i in range(9)]}
    with pytest.raises(ValidationError):
        Prerequisites.model_validate(too_many)


names = st.sampled_from(["a", "b", "c", "d", "e", "f", "g"])


@given(st.lists(st.tuples(names, names), max_size=60), st.integers(2, 6), st.integers(2, 7))
def test_accepted_edges_never_close_a_loop_and_caps_hold(
    offers: list[tuple[str, str]], max_depth: int, max_nodes: int
) -> None:
    s = BuildState("root", max_depth=max_depth, max_nodes=max_nodes)
    for concept, name in offers:
        if concept in s.nodes:
            s.offer(concept, name)
    assert len(s.nodes) <= max_nodes
    assert all(node.depth <= max_depth for node in s.nodes.values())
    graph: dict[str, set[str]] = {}
    for src, dst in s.edges:
        assert src != dst
        assert not would_close_cycle(graph, (src, dst))
        graph.setdefault(src, set()).add(dst)
    assert len(set(s.edges)) == len(s.edges)
    assert all(edge not in s.edges for edge in s.dropped_edges)


def test_events_carry_version_one_and_flatten_to_two_fields() -> None:
    build_id = uuid4()
    assert stream_key(build_id) == f"syn:mapbuild:{build_id}"
    events: list[MapEvent] = [
        MapNode(ref="a", name="A", description="", depth=1),
        MapEdge(src="a", dst="b"),
        MapProgress(nodes=2, edges=1),
        MapDone(
            base_map_id=build_id,
            nodes=2,
            edges=1,
            dropped_edges=[DroppedEdge(src="a", dst="b", reason="cycle")],
        ),
        MapFailed(code="generation_failed"),
    ]
    for event in events:
        flat = fields(event)
        assert set(flat) == {"type", "data"}
        body = json.loads(flat["data"])
        assert body["v"] == 1
        assert body["type"] == flat["type"] == event.type
