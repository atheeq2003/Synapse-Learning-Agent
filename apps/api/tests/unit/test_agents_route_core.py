"""The route table and the reading of the supervisor's answer (`agents/core/route.py`). Pure: no
model, no database. Every short sequence of names is checked, not a sample of them."""

import itertools
import json

import pytest

from synapse.agents.core.route import (
    LEGAL_ROUTES,
    MAX_CHAIN,
    ROUTE_ORDER,
    checked_route,
    parse_answer,
)


def test_the_route_table_is_every_chain_of_at_most_three_in_the_fixed_order() -> None:
    assert ROUTE_ORDER == ("map", "planner", "tutor")
    assert MAX_CHAIN == 3
    assert {
        ("map",),
        ("planner",),
        ("tutor",),
        ("map", "planner"),
        ("map", "tutor"),
        ("planner", "tutor"),
        ("map", "planner", "tutor"),
    } == LEGAL_ROUTES


def test_every_sequence_of_known_names_is_legal_only_when_it_keeps_the_order() -> None:
    names = ROUTE_ORDER
    for size in range(0, 5):
        for chain in itertools.product(names, repeat=size):
            in_order = len(set(chain)) == len(chain) and list(chain) == sorted(
                chain, key=names.index
            )
            legal = in_order and 1 <= size <= MAX_CHAIN
            assert (chain in LEGAL_ROUTES) is legal, chain


@pytest.mark.parametrize(
    "answer",
    [
        '{"route": ["map"]}',
        '{"route": ["planner"]}',
        '{"route": ["tutor"]}',
        '{"route": ["map", "tutor"]}',
        '{"route": ["map", "planner", "tutor"]}',
    ],
)
def test_a_legal_answer_gives_its_route(answer: str) -> None:
    assert parse_answer(answer) == tuple(json.loads(answer)["route"])


@pytest.mark.parametrize(
    "answer",
    [
        '{"route": []}',  # nothing fits: unroutable, not a route
        '{"route": ["tutor", "map"]}',  # out of order
        '{"route": ["map", "map"]}',  # a repeat
        '{"route": ["map", "planner", "tutor", "tutor"]}',  # longer than a chain of three
        '{"route": ["quiz"]}',  # a name outside the closed list
        '{"route": ["MAP"]}',  # case is part of the name
        '{"route": "map"}',  # not a list
        '{"route": ["map"], "state": "learned"}',  # a key other than route
        '{"route": ["map"], "tools": ["write_state"]}',  # a tool list is not a route
        '{"route": ["map"], "limit": 99}',  # nor a limit
        "I can't help with that.",  # a refusal in words
        "",
        "[]",
    ],
)
def test_an_answer_that_is_not_one_legal_route_is_no_route(answer: str) -> None:
    assert parse_answer(answer) == ()


def test_checked_route_accepts_a_legal_chain_and_rejects_the_rest() -> None:
    assert checked_route(["map", "tutor"]) == ("map", "tutor")
    assert checked_route(["tutor", "map"]) == ()
    assert checked_route([]) == ()
