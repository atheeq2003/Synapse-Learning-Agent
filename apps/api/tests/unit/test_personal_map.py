"""The personal map: what is hidden, what is on the path and in which order (AD-11)."""

from datetime import UTC, datetime
from uuid import UUID

from hypothesis import given
from hypothesis import strategies as st

from synapse.graph.core.personal_map import (
    LEARNED,
    UNKNOWN,
    BaseMap,
    BaseNode,
    Calibration,
    PrivateExtensions,
    State,
    personal_map,
    topological_order,
)

NOW = datetime(2026, 12, 4, tzinfo=UTC)


def cid(n: int) -> UUID:
    return UUID(int=n + 1)


def build(
    depths: dict[int, int], edges: list[tuple[int, int]]
) -> tuple[BaseMap, dict[UUID, BaseNode]]:
    nodes = [
        BaseNode(cid(n), depth, position) for position, (n, depth) in enumerate(depths.items())
    ]
    return BaseMap(cid(0), nodes, [(cid(a), cid(b)) for a, b in edges]), {n.id: n for n in nodes}


def view(base: BaseMap, known: set[int], depth: int = 3) -> tuple[list[int], dict[int, bool], int]:
    states: dict[UUID, State] = {cid(n): LEARNED for n in known}
    result = personal_map(base, PrivateExtensions(), states, Calibration(depth), NOW)
    path = [i.int - 1 for i in result.path]
    visible = {v.id.int - 1: v.visible for v in result.nodes}
    return path, visible, result.known_hidden


# 0 is the topic; 1 and 2 are its prerequisites; 3 and 4 are prerequisites of 1; 5 of 3.
MAP, _ = build(
    {0: 0, 1: 1, 2: 1, 3: 2, 4: 2, 5: 3},
    [(1, 0), (2, 0), (3, 1), (4, 1), (5, 3)],
)


def test_with_nothing_known_the_path_is_every_prerequisite_deepest_first() -> None:
    path, visible, hidden = view(MAP, set())
    assert path == [5, 3, 4, 1, 2]
    assert all(visible.values())
    assert hidden == 0


def test_known_concepts_are_hidden_and_counted_and_unknown_dependents_stay() -> None:
    path, visible, hidden = view(MAP, {3, 5})
    assert path == [4, 1, 2]
    assert (visible[3], visible[5], visible[1], visible[0]) == (False, False, True, True)
    assert hidden == 2


def test_a_known_concept_does_not_let_a_later_one_jump_ahead() -> None:
    # 3 is hidden, but 1 (which needs 3) still comes after 4 and never before its prerequisites
    path, _, _ = view(MAP, {3})
    assert path.index(5) < path.index(1)


def test_concepts_deeper_than_the_shown_depth_are_cut() -> None:
    path, visible, hidden = view(MAP, set(), depth=1)
    assert path == [1, 2]
    assert visible == {0: True, 1: True, 2: True, 3: False, 4: False, 5: False}
    assert hidden == 0


def test_everything_known_gives_an_empty_path_and_a_visible_root() -> None:
    path, visible, hidden = view(MAP, {1, 2, 3, 4, 5})
    assert path == []
    assert visible[0] is True
    assert hidden == 5


def test_a_known_root_stays_visible_and_off_the_path() -> None:
    path, visible, _ = view(MAP, {0})
    assert visible[0] is True
    assert 0 not in path


def test_a_known_concept_beyond_the_depth_is_not_counted() -> None:
    _, _, hidden = view(MAP, {5}, depth=2)
    assert hidden == 0


def test_the_order_is_the_same_every_time() -> None:
    assert view(MAP, set()) == view(MAP, set())


def test_private_extensions_join_the_path() -> None:
    extra = PrivateExtensions([BaseNode(cid(9), 2, 100)], [(cid(9), cid(2))])
    result = personal_map(MAP, extra, {}, Calibration(3), NOW)
    path = [i.int - 1 for i in result.path]
    assert path.index(9) < path.index(2)


@st.composite
def maps(draw: st.DrawFn) -> tuple[BaseMap, set[int], int]:
    """A random DAG (edges from a higher to a lower index into the root 0), depths, known set."""
    size = draw(st.integers(2, 12))
    depths = {0: 0, **{n: draw(st.integers(1, 3)) for n in range(1, size)}}
    edges = [
        (src, dst) for dst in range(size) for src in range(dst + 1, size) if draw(st.booleans())
    ]
    known = set(draw(st.sets(st.integers(1, size - 1)))) if size > 1 else set()
    return build(depths, edges)[0], known, draw(st.integers(1, 3))


@given(maps())
def test_no_concept_on_the_path_comes_before_one_of_its_prerequisites(
    drawn: tuple[BaseMap, set[int], int],
) -> None:
    base, known, depth = drawn
    states: dict[UUID, State] = {cid(n): LEARNED for n in known}
    result = personal_map(base, PrivateExtensions(), states, Calibration(depth), NOW)
    position = {node: i for i, node in enumerate(result.path)}
    assert len(position) == len(result.path)  # each once
    for src, dst in base.edges:
        if src in position and dst in position:
            assert position[src] < position[dst]


@given(maps())
def test_the_path_holds_exactly_the_visible_concepts_but_the_root(
    drawn: tuple[BaseMap, set[int], int],
) -> None:
    base, known, depth = drawn
    states: dict[UUID, State] = {cid(n): LEARNED for n in known}
    result = personal_map(base, PrivateExtensions(), states, Calibration(depth), NOW)
    shown = {v.id for v in result.nodes if v.visible and v.id != base.root_id}
    assert set(result.path) == shown
    assert all(v.state == (LEARNED if v.id.int - 1 in known else UNKNOWN) for v in result.nodes)


def test_a_cycle_does_not_hang_the_order() -> None:
    nodes = [BaseNode(cid(1), 1, 0), BaseNode(cid(2), 1, 1)]
    assert set(topological_order(nodes, [(cid(1), cid(2)), (cid(2), cid(1))])) == {cid(1), cid(2)}


def test_only_known_concepts_within_the_shown_depth_can_be_revealed() -> None:
    states: dict[UUID, State] = {cid(1): LEARNED, cid(5): LEARNED}  # 5 is deeper than depth 2
    result = personal_map(MAP, PrivateExtensions(), states, Calibration(2), NOW)
    revealable = {v.id.int - 1: v.revealable for v in result.nodes}
    assert revealable == {0: False, 1: True, 2: False, 3: False, 4: False, 5: False}
    assert result.known_hidden == 1


def test_a_faded_concept_is_known_on_the_path_like_a_learned_one() -> None:
    states: dict[UUID, State] = {cid(3): "fading"}
    result = personal_map(MAP, PrivateExtensions(), states, Calibration(3), NOW)
    assert [i.int - 1 for i in result.path] == [5, 4, 1, 2]
    assert result.known_hidden == 1


def test_a_node_the_learner_asked_for_shows_below_the_calibrated_depth() -> None:
    # Calibrated to depth 1: node 3 (depth 2) is hidden, unless the learner asked for it.
    base, _ = build({0: 0, 1: 1, 2: 2}, [(1, 0), (2, 1)])
    deeper = cid(9)
    asked = personal_map(
        base,
        PrivateExtensions(
            nodes=[BaseNode(deeper, 2, 10_000)],
            edges=[(deeper, cid(1))],
            requested=frozenset({deeper}),
        ),
        {},
        Calibration(1),
        NOW,
    )
    shown = {v.id: v.visible for v in asked.nodes}
    assert shown[deeper] is True
    assert shown[cid(2)] is False  # the base node below the depth stays hidden
    assert deeper in asked.path

    not_asked = personal_map(
        base,
        PrivateExtensions(nodes=[BaseNode(deeper, 2, 10_000)], edges=[(deeper, cid(1))]),
        {},
        Calibration(1),
        NOW,
    )
    assert {v.id: v.visible for v in not_asked.nodes}[deeper] is False
