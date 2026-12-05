"""The map-quality metrics, on tiny hand-made graphs."""

import pytest

from synapse.graph.core.map_metrics import (
    GeneratedMap,
    RefConcept,
    Reference,
    RefSource,
    has_cycle,
    score,
    validate_reference,
)

SOURCES = [
    RefSource(url="https://example.org/a", note="a"),
    RefSource(url="https://example.org/b", note="b"),
]


def concept(cid: str, label: str = "essential", *aliases: str, root: bool = False) -> RefConcept:
    return RefConcept(
        id=cid,
        name=cid.upper(),
        aliases=list(aliases),
        label=label,
        root=root,
    )


def reference(
    concepts: list[RefConcept], edges: list[tuple[str, str]], sources: list[RefSource] | None = None
) -> Reference:
    return Reference(
        topic="t",
        frozen_on="2026-12-05",
        sources=SOURCES if sources is None else sources,
        method="by hand",
        concepts=concepts,
        edges=edges,
    )


# A -> B -> C (root); D is acceptable and hangs off B; one alias.
REF = reference(
    [
        concept("a", "essential", "alpha"),
        concept("b"),
        concept("c", root=True),
        concept("d", "acceptable"),
    ],
    [("a", "b"), ("b", "c"), ("d", "b")],
)


def test_perfect_map_scores_one() -> None:
    result = score(REF, GeneratedMap(concepts=["A", "B", "C", "D"], edges=[("A", "B"), ("B", "C")]))
    assert result.essential_recall == 1.0
    assert result.node_precision == 1.0
    assert result.acyclic
    assert result.missing_essential == ()


def test_recall_counts_only_essential_and_uses_aliases() -> None:
    result = score(REF, GeneratedMap(concepts=["Alpha", "d"], edges=[]))
    assert result.essential_recall == pytest.approx(1 / 3)  # alpha=a; b and c are missing
    assert result.missing_essential == ("B", "C")


def test_precision_penalises_names_that_match_nothing() -> None:
    result = score(REF, GeneratedMap(concepts=["a", "b", "zebra", "  Zebra "], edges=[]))
    assert result.node_precision == pytest.approx(2 / 3)  # the two zebras are one name
    assert result.unmatched == ("zebra",)


def test_names_match_ignoring_case_and_spacing() -> None:
    result = score(REF, GeneratedMap(concepts=["  a  ", "B", "c"], edges=[]))
    assert result.node_precision == 1.0


def test_order_correct_when_prerequisites_come_first() -> None:
    result = score(REF, GeneratedMap(concepts=["c", "b", "a"], edges=[("a", "b"), ("b", "c")]))
    assert result.order_correctness == 1.0  # the edges, not the listing, set the order


def test_order_wrong_when_the_map_reverses_an_edge() -> None:
    result = score(REF, GeneratedMap(concepts=["a", "b", "c"], edges=[("b", "a"), ("c", "b")]))
    # reference edges a->b and b->c are both reversed; d is absent so d->b is not checked
    assert result.order_correctness == 0.0
    assert result.acyclic


def test_order_with_no_edges_follows_the_listing() -> None:
    forward = score(REF, GeneratedMap(concepts=["a", "b", "c"], edges=[]))
    backward = score(REF, GeneratedMap(concepts=["c", "b", "a"], edges=[]))
    assert forward.order_correctness == 1.0
    assert backward.order_correctness == 0.0


def test_order_ignores_reference_edges_with_an_end_missing() -> None:
    result = score(REF, GeneratedMap(concepts=["a", "c"], edges=[]))
    assert result.order_correctness == 0.0  # no checkable edge: nothing earns credit


def test_a_loop_is_detected() -> None:
    looped = GeneratedMap(concepts=["a", "b"], edges=[("a", "b"), ("b", "a")])
    assert not score(REF, looped).acyclic
    selfish = GeneratedMap(concepts=["a"], edges=[("a", "a")])
    assert not score(REF, selfish).acyclic


def test_edges_to_unlisted_names_are_ignored() -> None:
    result = score(REF, GeneratedMap(concepts=["a", "b"], edges=[("a", "b"), ("ghost", "a")]))
    assert result.acyclic


def test_empty_map_scores_zero() -> None:
    result = score(REF, GeneratedMap(concepts=[], edges=[]))
    assert (result.essential_recall, result.node_precision, result.order_correctness) == (0, 0, 0)
    assert result.acyclic


def test_has_cycle() -> None:
    assert not has_cycle([1, 2, 3], [(1, 2), (2, 3), (1, 3)])
    assert has_cycle([1, 2, 3], [(1, 2), (2, 3), (3, 1)])
    assert has_cycle([1], [(1, 1)])


def sound(n: int = 12) -> Reference:
    ids = [f"c{i}" for i in range(n)]
    concepts = [concept(i, root=(i == "c0")) for i in ids]
    return reference(concepts, [(ids[i], ids[i - 1]) for i in range(1, n)])


def test_a_sound_reference_has_no_problems() -> None:
    assert validate_reference(sound()) == []


@pytest.mark.parametrize(
    ("ref", "fragment"),
    [
        (sound(11), "needs 12 to 25"),
        (sound(26), "needs 12 to 25"),
        (sound().model_copy(update={"sources": SOURCES[:1]}), "at least 2 distinct sources"),
        (
            sound().model_copy(update={"edges": [*sound().edges, ("c0", "c11")]}),
            "cycle",
        ),
        (
            sound().model_copy(update={"edges": [*sound().edges, ("nope", "c1")]}),
            "unknown or identical",
        ),
        (sound().model_copy(update={"edges": sound().edges[:-1]}), "never lead to the root"),
    ],
)
def test_a_flawed_reference_is_reported(ref: Reference, fragment: str) -> None:
    assert any(fragment in problem for problem in validate_reference(ref))


def test_two_concepts_cannot_share_a_name() -> None:
    ref = sound()
    clash = ref.concepts[1].model_copy(update={"aliases": ["C2"]})
    ref = ref.model_copy(update={"concepts": [ref.concepts[0], clash, *ref.concepts[2:]]})
    assert any("names both" in problem for problem in validate_reference(ref))
