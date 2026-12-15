"""The map checks in code: every reason a proposal is refused, and a map that passes. Pure."""

import pytest

from synapse.agents.core.proposal import (
    CheckedMap,
    MapProposal,
    ProposedLink,
    ProposedNode,
    check_proposal,
)


def proposal(nodes: list[str], links: list[tuple[str, str]]) -> MapProposal:
    """A proposal from names: `links` are (prerequisite, dependent)."""
    return MapProposal(
        nodes=[ProposedNode(name=name, description=f"About {name}") for name in nodes],
        links=[ProposedLink(prerequisite=p, dependent=d) for p, d in links],
    )


def check(
    names: list[str], links: list[tuple[str, str]], *, max_nodes: int = 10, max_depth: int = 3
) -> CheckedMap | str:
    return check_proposal(
        proposal(names, links), topic="Calculus", max_nodes=max_nodes, max_depth=max_depth
    )


def test_a_valid_map_keeps_the_topic_first_with_depths() -> None:
    result = check(
        ["Limits", "Functions", "Algebra"],
        [("Functions", "Calculus"), ("Limits", "Calculus"), ("Algebra", "Functions")],
    )
    assert isinstance(result, CheckedMap)
    assert [(n.name, n.depth) for n in result.nodes] == [
        ("Calculus", 0),
        ("Limits", 1),
        ("Functions", 1),
        ("Algebra", 2),
    ]
    assert result.links == ((2, 0), (1, 0), (3, 2))


def test_names_are_cleaned_and_compared_without_case_or_spacing() -> None:
    result = check(["  Limit   laws "], [("Limit laws", "Calculus")])
    assert isinstance(result, CheckedMap)
    assert result.nodes[1].name == "Limit laws"


@pytest.mark.parametrize(
    ("names", "links", "reason"),
    [
        (["   "], [("   ", "Calculus")], "schema"),  # a blank name
        (["Limits", "limits"], [("Limits", "Calculus")], "duplicate"),  # one concept twice
        (["calculus"], [("calculus", "Calculus")], "duplicate"),  # the topic listed again
        (
            ["Limits"],
            [("Limits", "Calculus"), ("Limits", "Calculus")],
            "duplicate",
        ),  # one link twice
        (["Limits"], [], "schema"),  # nothing to learn first
        (["Limits"], [("Limits", "Derivatives")], "schema"),  # a link to an unknown concept
        (["Limits"], [("Limits", "Limits")], "cycle"),  # a concept needs itself
        (["A", "B"], [("A", "B"), ("B", "A"), ("A", "Calculus")], "cycle"),
        (["A", "B", "C"], [("A", "B"), ("B", "C"), ("C", "A"), ("A", "Calculus")], "cycle"),
        (["A", "X", "Y"], [("A", "Calculus"), ("X", "Y")], "unlinked"),  # X and Y reach no topic
        (["A", "B", "C", "D"], [("A", "Calculus"), ("B", "A"), ("C", "B"), ("D", "C")], "depth"),
    ],
)
def test_an_invalid_map_is_refused_with_its_reason(
    names: list[str], links: list[tuple[str, str]], reason: str
) -> None:
    assert check(names, links) == reason


def test_the_node_cap_counts_the_topic() -> None:
    names = ["A", "B", "C"]
    links = [("A", "Calculus"), ("B", "A"), ("C", "B")]
    assert isinstance(check(names, links, max_nodes=4), CheckedMap)  # topic plus three
    assert check(names, links, max_nodes=3) == "node_cap"


def test_a_map_exactly_at_the_node_cap_passes() -> None:
    names = ["A", "B"]
    links = [("A", "Calculus"), ("B", "A")]
    assert isinstance(check(names, links, max_nodes=3), CheckedMap)


def test_the_depth_limit_is_checked_from_the_topic() -> None:
    names = ["A", "B", "C"]
    links = [("A", "Calculus"), ("B", "A"), ("C", "B")]
    assert check(names, links, max_depth=2) == "depth"
    assert isinstance(check(names, links, max_depth=3), CheckedMap)


def test_a_concept_reached_by_a_short_path_has_that_depth() -> None:
    names = ["A", "B", "C"]
    links = [("A", "Calculus"), ("B", "A"), ("C", "B"), ("C", "Calculus")]
    result = check(names, links)
    assert isinstance(result, CheckedMap)
    assert {n.name: n.depth for n in result.nodes}["C"] == 1
