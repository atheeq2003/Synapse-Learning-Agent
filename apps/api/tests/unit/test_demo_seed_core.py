"""The demo fixture's rules: offsets, order of play and the checks that refuse a broken file."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from synapse.demo_seed.core.fixture import (
    FixtureError,
    check,
    moment,
    parse_offset,
    played_evidence,
)

SEED = datetime(2026, 12, 16, 4, 10, tzinfo=UTC)


def document(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "version": 1,
        "concepts": [
            {"key": "a", "name": "A", "description": "About A."},
            {"key": "b", "name": "B", "description": "About B."},
        ],
        "prerequisites": [["a", "b"]],
        "topics": [{"key": "b", "raw_text": "B", "at": "-10d", "root": "b", "map": [["b", 0]]}],
        "evidence": [
            {"concept": "a", "kind": "self_report", "passed": True, "at": "-2d"},
            {"concept": "b", "kind": "check_answer", "level": "apply", "passed": True, "at": "-5d"},
        ],
        "threads": [],
        "sessions": [],
    }
    base.update(overrides)
    return base


@pytest.mark.parametrize(
    ("text", "expected"),
    [("-40d", timedelta(days=-40)), ("-8h", timedelta(hours=-8)), ("-0d", timedelta(0))],
)
def test_an_offset_is_a_count_back_from_the_seed(text: str, expected: timedelta) -> None:
    assert parse_offset(text) == expected
    assert moment(SEED, text) == SEED + expected


@pytest.mark.parametrize("text", ["40d", "+1d", "-1w", "-d", "-1.5d", "yesterday", "-9999d"])
def test_an_offset_that_is_not_a_past_count_is_refused(text: str) -> None:
    with pytest.raises(ValueError):
        parse_offset(text)


def test_the_evidence_plays_oldest_first_and_keeps_the_fixture_order_for_ties() -> None:
    fixture = check(
        document(
            evidence=[
                {"concept": "a", "kind": "self_report", "passed": True, "at": "-1d"},
                {"concept": "b", "kind": "self_report", "passed": True, "at": "-3d"},
                {"concept": "a", "kind": "review", "passed": True, "at": "-3d"},
            ]
        )
    )
    played = played_evidence(fixture, SEED)
    assert [row.index for row in played] == [1, 2, 0]
    assert played[0].at == played[1].at < played[2].at


def test_a_valid_document_is_accepted() -> None:
    fixture = check(document())
    assert fixture.tour_concepts() == {"a", "b"}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"prerequisites": [["a", "missing"]]}, "a reference names a concept"),
        ({"prerequisites": [["a", "a"]]}, "not its own prerequisite"),
        (
            {"evidence": [{"concept": "a", "kind": "check_answer", "passed": True, "at": "-1d"}]},
            "names its level",
        ),
        (
            {
                "evidence": [
                    {
                        "concept": "a",
                        "kind": "self_report",
                        "level": "apply",
                        "passed": True,
                        "at": "-1d",
                    }
                ]
            },
            "only a check answer has a level",
        ),
        (
            {"evidence": [{"concept": "a", "kind": "self_report", "passed": True, "at": "later"}]},
            "an offset",
        ),
        (
            {
                "topics": [
                    {"key": "b", "raw_text": "B", "at": "-10d", "root": "b", "map": [["b", 1]]}
                ]
            },
            "depth 0",
        ),
        (
            {
                "concepts": [
                    {"key": "a", "name": "A", "description": "x"},
                    {"key": "a", "name": "B", "description": "y"},
                ]
            },
            "used twice",
        ),
        ({"unexpected": True}, "Extra inputs"),
    ],
)
def test_a_broken_document_is_refused_and_the_rule_is_named(
    change: dict[str, Any], reason: str
) -> None:
    with pytest.raises(FixtureError) as refused:
        check(document(**change))
    assert reason in str(refused.value)


def test_a_relate_link_must_point_back_to_an_earlier_thread_on_the_named_concept() -> None:
    threads: list[dict[str, Any]] = [
        {"key": "first", "concept": "a", "at": "-5d", "question": "Q", "reply": "R"},
        {
            "key": "second",
            "concept": "b",
            "at": "-1d",
            "question": "Q",
            "reply": "R",
            "relate": {"concept": "a", "thread": "first"},
        },
    ]
    assert check(document(threads=threads)).threads[1].relate is not None

    later = [dict(threads[0], at="-0h"), threads[1]]
    with pytest.raises(FixtureError, match="earlier thread"):
        check(document(threads=later))

    wrong_concept = [threads[0], dict(threads[1], relate={"concept": "b", "thread": "first"})]
    with pytest.raises(FixtureError, match="on the concept it names"):
        check(document(threads=wrong_concept))

    unknown = [threads[1]]
    with pytest.raises(FixtureError, match="a relate link names a thread"):
        check(document(threads=unknown))


def test_a_check_answer_is_recorded_with_its_level() -> None:
    fixture = check(document())
    checks = [row for row in played_evidence(fixture, SEED) if row.kind == "check_answer"]
    assert checks[0].level == "apply"
