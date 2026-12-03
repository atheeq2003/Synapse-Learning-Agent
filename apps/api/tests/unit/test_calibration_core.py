"""Calibration answers become a depth in code; skipping gives the default (AD-10)."""

import pytest

from synapse.graph.core.calibration import (
    DEFAULT_DEPTH,
    OPTIONS,
    InvalidAnswersError,
    default_depth,
    shown_depth,
    validate,
)


def test_skip_gives_the_default_depth() -> None:
    assert shown_depth({}, max_depth=3) == DEFAULT_DEPTH


def test_the_default_depth_never_passes_the_map_depth() -> None:
    assert default_depth(1) == 1
    assert shown_depth({}, max_depth=1) == 1


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        ({"depth": "quick", "background": "some"}, 1),
        ({"depth": "balanced", "background": "some"}, 2),
        ({"depth": "thorough", "background": "some"}, 3),
        ({"depth": "balanced", "background": "new"}, 3),
        ({"depth": "balanced", "background": "experienced"}, 1),
        ({"goal": "overview", "background": "some"}, 1),
        ({"goal": "mastery", "background": "some"}, 3),
        ({"goal": "work", "background": "other"}, 2),
        ({"goal": "other", "background": "other", "depth": "other"}, 2),
    ],
)
def test_answers_map_to_a_depth(answers: dict[str, str], expected: int) -> None:
    assert shown_depth(answers, max_depth=6) == expected


@pytest.mark.parametrize("max_depth", [1, 2, 3, 6])
def test_every_answer_set_stays_between_one_and_the_map_depth(max_depth: int) -> None:
    for goal in OPTIONS["goal"]:
        for background in OPTIONS["background"]:
            for depth in OPTIONS["depth"]:
                answers = {"goal": goal, "background": background, "depth": depth}
                assert 1 <= shown_depth(answers, max_depth=max_depth) <= max_depth


def test_a_deeper_wish_never_shows_less() -> None:
    order = ["quick", "balanced", "thorough"]
    depths = [shown_depth({"depth": d, "background": "some"}, max_depth=6) for d in order]
    assert depths == sorted(depths)


@pytest.mark.parametrize(
    "answers",
    [
        {"goal": "work"},
        {"goal": "work", "background": "new", "depth": "quick", "extra": "x"},
        {"goal": "nope", "background": "new"},
        {"mood": "work", "background": "new"},
    ],
)
def test_bad_answers_are_refused(answers: dict[str, str]) -> None:
    with pytest.raises(InvalidAnswersError):
        validate(answers)
    with pytest.raises(InvalidAnswersError):
        shown_depth(answers, max_depth=3)
