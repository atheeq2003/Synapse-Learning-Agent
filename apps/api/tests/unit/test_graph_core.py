from itertools import pairwise
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from synapse.graph.core.aliases import resolve
from synapse.graph.core.cycles import acyclic_subset, would_close_cycle
from synapse.graph.core.dedup import (
    MatchVerdict,
    Neighbour,
    candidates,
    clean_name,
    name_key,
)
from synapse.platform.llm.schema_guard import forbidden_fields

Graph = dict[int, set[int]]


@st.composite
def dags(draw: st.DrawFn) -> tuple[Graph, list[int]]:
    """A random DAG over nodes 0..n-1 in a random topological order, with that order."""
    size = draw(st.integers(min_value=2, max_value=12))
    order = draw(st.permutations(range(size)))
    graph: Graph = {}
    for i, source in enumerate(order):
        for target in order[i + 1 :]:
            if draw(st.booleans()):
                graph.setdefault(source, set()).add(target)
    return graph, list(order)


def reachable(graph: Graph, start: int, goal: int) -> bool:
    seen, stack = set(), [start]
    while stack:
        node = stack.pop()
        if node == goal:
            return True
        if node not in seen:
            seen.add(node)
            stack.extend(graph.get(node, ()))
    return False


@given(dags(), st.data())
def test_a_back_edge_always_closes_a_cycle_when_a_path_exists(
    dag: tuple[Graph, list[int]], data: st.DataObject
) -> None:
    graph, order = dag
    # Pick any pair (a before b in topological order) joined by a path, then add the edge b -> a.
    pairs = [(a, b) for a in order for b in order if a != b and reachable(graph, a, b)]
    if not pairs:
        return
    a, b = data.draw(st.sampled_from(pairs))
    assert would_close_cycle(graph, (b, a))


@given(dags(), st.data())
def test_a_forward_edge_in_topological_order_never_closes_a_cycle(
    dag: tuple[Graph, list[int]], data: st.DataObject
) -> None:
    graph, order = dag
    i, j = sorted(
        data.draw(st.lists(st.sampled_from(range(len(order))), min_size=2, max_size=2, unique=True))
    )
    assert not would_close_cycle(graph, (order[i], order[j]))


@given(dags(), st.integers(0, 11), st.integers(0, 11))
def test_would_close_cycle_matches_reachability(
    dag: tuple[Graph, list[int]], source: int, target: int
) -> None:
    graph, _ = dag
    expected = source == target or reachable(graph, target, source)
    assert would_close_cycle(graph, (source, target)) is expected


@given(st.lists(st.tuples(st.integers(0, 6), st.integers(0, 6)), max_size=40))
def test_acyclic_subset_keeps_a_dag_and_drops_only_loop_makers(
    edges: list[tuple[int, int]],
) -> None:
    kept, dropped = acyclic_subset(edges)
    graph: Graph = {}
    for source, target in kept:
        graph.setdefault(source, set()).add(target)
    for source, target in dropped:
        assert would_close_cycle(graph, (source, target))
    for source, target in kept:
        assert source != target
    # A topological order exists: repeatedly removing sources empties the graph.
    nodes = {n for edge in kept for n in edge}
    indegree = dict.fromkeys(nodes, 0)
    for _, target in kept:
        indegree[target] += 1
    ready = [n for n, d in indegree.items() if d == 0]
    removed = 0
    remaining = {n: set(graph.get(n, ())) for n in nodes}
    while ready:
        node = ready.pop()
        removed += 1
        for target in remaining[node]:
            indegree[target] -= 1
            if indegree[target] == 0:
                ready.append(target)
    assert removed == len(nodes)


def test_self_loop_and_known_loop() -> None:
    graph = {1: {2}, 2: {3}}
    assert would_close_cycle(graph, (3, 1))
    assert would_close_cycle(graph, (2, 2))
    assert not would_close_cycle(graph, (1, 3))
    assert not would_close_cycle({}, (1, 2))


def test_acyclic_subset_ignores_a_repeated_edge() -> None:
    assert acyclic_subset([(1, 2), (1, 2), (2, 1)]) == ([(1, 2)], [(2, 1)])


# --- aliases ------------------------------------------------------------------------------


def test_resolve_follows_a_chain() -> None:
    assert resolve({"a": "b", "b": "c"}, "a") == "c"
    assert resolve({"a": "b", "b": "c"}, "b") == "c"


def test_resolve_leaves_an_unaliased_id_alone() -> None:
    assert resolve({"a": "b"}, "z") == "z"
    assert resolve({}, "z") == "z"


def test_resolve_stops_at_a_loop() -> None:
    assert resolve({"a": "b", "b": "a"}, "a") == "b"
    assert resolve({"a": "a"}, "a") == "a"


@given(st.lists(st.integers(0, 30), min_size=1, max_size=15, unique=True))
def test_resolve_reaches_the_end_of_any_chain(ids: list[int]) -> None:
    aliases = {old: new for old, new in pairwise(ids)}
    assert resolve(aliases, ids[0]) == ids[-1]


# --- dedup --------------------------------------------------------------------------------


def neighbour(n: int, similarity: float) -> Neighbour:
    return Neighbour(UUID(int=n), f"c{n}", "", similarity)


def test_candidates_keep_those_at_or_above_the_threshold_best_first() -> None:
    found = candidates(
        [neighbour(1, 0.7), neighbour(2, 0.9), neighbour(3, 0.8), neighbour(4, 0.95)],
        threshold=0.8,
        limit=2,
    )
    assert [n.concept_id.int for n in found] == [4, 2]


def test_the_default_threshold_is_eight_tenths() -> None:
    found = candidates([neighbour(1, 0.79), neighbour(2, 0.8)])
    assert [n.concept_id.int for n in found] == [2]


def test_candidates_empty_when_nothing_is_close() -> None:
    assert candidates([neighbour(1, 0.2)]) == []


def test_names_compare_without_case_or_extra_spaces() -> None:
    assert clean_name("  Back   Propagation ") == "Back Propagation"
    assert name_key("  Back   Propagation ") == name_key("back propagation")
    assert name_key("   ") == ""


def test_the_match_verdict_holds_content_only() -> None:
    assert forbidden_fields(MatchVerdict) == []
    with pytest.raises(ValueError, match="same_idea"):
        MatchVerdict.model_validate({})
