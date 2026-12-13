"""The concept merge plan and the base map rebuild's candidates: pure, so checked without a
database. The property test checks the graph rule the merge must keep: after any plan the
prerequisite graph has no loop and no edge from a concept to itself."""

from collections.abc import Sequence
from uuid import UUID, uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from synapse.graph.core.cycles import would_close_cycle
from synapse.graph.core.merge import PREREQUISITE, plan_merge, rebuild_candidates

OLD, NEW, A, B, C = (uuid4() for _ in range(5))


def prerequisite_graph(edges: Sequence[tuple[UUID, UUID, str]]) -> dict[UUID, set[UUID]]:
    graph: dict[UUID, set[UUID]] = {}
    for source, target, kind in edges:
        if kind == PREREQUISITE:
            graph.setdefault(source, set()).add(target)
    return graph


def apply(
    edges: Sequence[tuple[UUID, UUID, str]], old: UUID, new: UUID
) -> list[tuple[UUID, UUID, str]]:
    plan = plan_merge(edges, old, new)
    kept = [edge for edge in edges if edge not in plan.remove]
    return [*kept, *plan.add]


def test_edges_that_named_the_old_concept_name_the_new_one() -> None:
    plan = plan_merge([(OLD, A, PREREQUISITE), (B, OLD, "similar_to")], OLD, NEW)

    assert set(plan.add) == {(NEW, A, PREREQUISITE), (B, NEW, "similar_to")}
    assert plan.dropped == ()
    assert set(plan.remove) == {(OLD, A, PREREQUISITE), (B, OLD, "similar_to")}


def test_an_edge_that_would_point_the_new_concept_at_itself_is_dropped() -> None:
    plan = plan_merge([(OLD, NEW, "similar_to")], OLD, NEW)

    assert plan.add == ()
    assert plan.dropped == (((NEW, NEW, "similar_to"), "self_loop"),)


def test_an_edge_the_surviving_concept_already_has_is_dropped_once() -> None:
    plan = plan_merge([(OLD, A, PREREQUISITE), (NEW, A, PREREQUISITE)], OLD, NEW)

    assert plan.add == ()
    assert plan.dropped == (((NEW, A, PREREQUISITE), "duplicate"),)


def test_a_prerequisite_that_would_close_a_loop_is_dropped_and_others_are_kept() -> None:
    # old is a prerequisite of B, and B of new: merged, B would become a prerequisite of new
    # while new already leads to B, so that one edge is dropped. C has no path back to new.
    edges = [
        (NEW, A, PREREQUISITE),
        (OLD, B, PREREQUISITE),
        (B, NEW, PREREQUISITE),
        (C, OLD, PREREQUISITE),
    ]

    plan = plan_merge(edges, OLD, NEW)

    assert plan.dropped == (((NEW, B, PREREQUISITE), "cycle"),)
    assert plan.add == ((C, NEW, PREREQUISITE),)
    assert is_acyclic(apply(edges, OLD, NEW))


def test_a_loop_through_a_non_prerequisite_edge_is_allowed() -> None:
    edges = [(OLD, B, "similar_to"), (B, NEW, "similar_to")]

    plan = plan_merge(edges, OLD, NEW)

    assert plan.dropped == ()
    assert plan.add == ((NEW, B, "similar_to"),)


def test_merging_a_concept_into_itself_is_refused() -> None:
    with pytest.raises(ValueError):
        plan_merge([(OLD, A, PREREQUISITE)], OLD, OLD)


def test_rebuild_candidates_skip_shared_concepts_and_the_topic() -> None:
    on_map = {OLD, A, B, C}

    assert rebuild_candidates(on_map, elsewhere={B}, keep=OLD) == {A, C}


def is_acyclic(edges: Sequence[tuple[UUID, UUID, str]]) -> bool:
    """Kahn's algorithm over the prerequisite edges: every node is removed only if no loop."""
    graph = prerequisite_graph(edges)
    indegree: dict[UUID, int] = {}
    for source, targets in graph.items():
        indegree.setdefault(source, 0)
        for target in targets:
            indegree[target] = indegree.get(target, 0) + 1
    ready = [node for node, degree in indegree.items() if degree == 0]
    removed = 0
    while ready:
        node = ready.pop()
        removed += 1
        for target in graph.get(node, ()):
            indegree[target] -= 1
            if indegree[target] == 0:
                ready.append(target)
    return removed == len(indegree)


GRAPH_NODES = [uuid4() for _ in range(6)]


@given(
    edges=st.lists(
        st.tuples(
            st.sampled_from(GRAPH_NODES),
            st.sampled_from(GRAPH_NODES),
            st.sampled_from([PREREQUISITE, "similar_to"]),
        ),
        max_size=25,
        unique=True,
    ),
    old_index=st.integers(min_value=0, max_value=5),
    new_index=st.integers(min_value=0, max_value=5),
)
def test_after_any_merge_the_prerequisite_graph_has_no_loop(
    edges: list[tuple[UUID, UUID, str]], old_index: int, new_index: int
) -> None:
    old, new = GRAPH_NODES[old_index], GRAPH_NODES[new_index]
    if old == new:
        return
    # The shared graph is acyclic before a merge: keep only the edges that close no loop.
    clean: list[tuple[UUID, UUID, str]] = []
    prerequisites: dict[UUID, set[UUID]] = {}
    for source, target, kind in edges:
        if source == target:
            continue
        if kind == PREREQUISITE:
            if would_close_cycle(prerequisites, (source, target)):
                continue
            prerequisites.setdefault(source, set()).add(target)
        clean.append((source, target, kind))

    after = apply(clean, old, new)

    assert all(source != target for source, target, _ in after)
    assert len(after) == len(set(after))
    assert is_acyclic(after)
