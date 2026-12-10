"""Explain it back: what the grader is sent and what the rubric is. Pure rules, no database."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from synapse.learning.core import explain_back
from synapse.learning.core.grading import MAX_ANSWER_CHARS, MAX_POINTS


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", "empty"),
        ("   \n\t  ", "empty"),
        ("entropy", "one_word"),
        ("  entropy  ", "one_word"),
        ("entropy measures", None),
        ("a" * (MAX_ANSWER_CHARS + 1), "too_long"),
    ],
)
def test_refusals(text: str, expected: str | None) -> None:
    assert explain_back.refusal(text) == expected


def test_a_long_answer_within_the_limit_is_sent() -> None:
    text = "word " * (MAX_ANSWER_CHARS // 5)
    assert len(text) <= MAX_ANSWER_CHARS
    assert explain_back.refusal(text) is None


@given(st.text(alphabet=st.sampled_from([" ", "\t", "\n"]), max_size=40))
def test_blank_text_is_always_empty(text: str) -> None:
    assert explain_back.refusal(text) == "empty"


@given(st.lists(st.from_regex(r"[a-z]{1,8}", fullmatch=True), min_size=2, max_size=20))
def test_two_or_more_words_are_never_refused_for_length(words: list[str]) -> None:
    assert explain_back.refusal(" ".join(words)) is None


def test_word_count_counts_runs_of_characters() -> None:
    assert explain_back.word_count("  a  b\tc\n") == 3
    assert explain_back.word_count("") == 0


def test_the_rubric_is_the_union_of_the_questions_points() -> None:
    first = [{"key_point_id": "b_point", "text": "B."}, {"key_point_id": "a_point", "text": "A."}]
    second = [
        {"key_point_id": "a_point", "text": "A again."},
        {"key_point_id": "c_point", "text": "C."},
    ]
    points = explain_back.rubric_points([first, second])
    assert [p["key_point_id"] for p in points] == ["a_point", "b_point", "c_point"]
    assert points[0]["text"] == "A."  # the first text seen wins


def test_graded_points_come_back_in_rubric_order_and_unknown_ones_are_left_out() -> None:
    rubric = [{"key_point_id": "b_point", "text": "B."}, {"key_point_id": "a_point", "text": "A."}]
    assert explain_back.in_rubric_order(rubric, ["a_point", "b_point", "gone"]) == [
        "b_point",
        "a_point",
    ]
    assert explain_back.in_rubric_order(rubric, []) == []


def test_no_free_text_rubric_means_nothing_to_check() -> None:
    assert explain_back.rubric_points([]) == []
    assert explain_back.rubric_points([[]]) == []


@given(
    st.lists(st.from_regex(r"[a-z]{2,10}", fullmatch=True), min_size=0, max_size=12, unique=True)
)
def test_the_rubric_never_has_more_points_than_the_grader_accepts(keys: list[str]) -> None:
    rubric = [{"key_point_id": key, "text": "A point."} for key in keys]
    points = explain_back.rubric_points([rubric])
    assert len(points) == min(len(keys), MAX_POINTS)
    assert [p["key_point_id"] for p in points] == sorted(p["key_point_id"] for p in points)
