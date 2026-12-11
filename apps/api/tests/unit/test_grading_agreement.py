"""Agreement between the grader and hand labels: the metric on tiny hand-made rubrics, the rubric
validation, and properties that must hold for any labels."""

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from synapse.learning.core.grading_agreement import (
    TARGET,
    LabelledRubric,
    RubricAgreement,
    normalise,
    pair_agreement,
    rubric_agreement,
)

POINTS = [
    {"key_point_id": "p_one", "text": "First point."},
    {"key_point_id": "p_two", "text": "Second point."},
]


def rubric(answers: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "rubric_id": "tiny",
        "concept": "Tiny",
        "stem": "Say two things.",
        "key_points": POINTS,
        "answers": answers,
    }


def answer(id_: str, one: str, two: str) -> dict[str, Any]:
    return {"id": id_, "text": f"answer {id_}", "labels": {"p_one": one, "p_two": two}}


def test_every_matching_point_agrees() -> None:
    labels = {"p_one": "covered", "p_two": "missed"}
    assert pair_agreement(labels, {"p_one": "covered", "p_two": "missed"}) == (2, 2)


def test_every_point_disagreeing_agrees_on_none() -> None:
    labels = {"p_one": "covered", "p_two": "covered"}
    assert pair_agreement(labels, {"p_one": "missed", "p_two": "missed"}) == (0, 2)


def test_a_misconception_counts_as_not_covered() -> None:
    assert normalise("misconception") == "missed"
    assert pair_agreement({"p_one": "missed"}, {"p_one": "misconception"}) == (1, 1)
    assert pair_agreement({"p_one": "covered"}, {"p_one": "misconception"}) == (0, 1)


def test_a_missing_or_extra_key_point_disagrees() -> None:
    assert pair_agreement({"p_one": "covered", "p_two": "covered"}, {"p_one": "covered"}) == (1, 2)
    assert pair_agreement({"p_one": "covered"}, {"p_one": "covered", "p_three": "covered"}) == (
        1,
        2,
    )


def test_rubric_rate_is_the_share_over_all_answers() -> None:
    pairs = [
        ({"p_one": "covered", "p_two": "covered"}, {"p_one": "covered", "p_two": "covered"}),
        ({"p_one": "missed", "p_two": "missed"}, {"p_one": "covered", "p_two": "missed"}),
    ]
    result = rubric_agreement("tiny", pairs)
    assert (result.agree, result.total) == (3, 4)
    assert result.rate == pytest.approx(0.75)


def test_no_labelled_points_has_no_rate_and_no_verdict() -> None:
    result = rubric_agreement("tiny", [])
    assert result.rate is None
    assert result.meets() is None


def test_the_target_is_85_percent_and_is_inclusive() -> None:
    assert TARGET == 0.85
    assert RubricAgreement("tiny", 17, 20).meets() is True
    assert RubricAgreement("tiny", 16, 20).meets() is False


def test_a_rubric_labels_every_key_point_of_every_answer() -> None:
    LabelledRubric.model_validate(rubric([answer("a1", "covered", "missed")]))
    short = {"id": "a1", "text": "x", "labels": {"p_one": "covered"}}
    with pytest.raises(ValidationError):
        LabelledRubric.model_validate(rubric([short]))


def test_answer_ids_are_unique_and_labels_are_known() -> None:
    with pytest.raises(ValidationError):
        LabelledRubric.model_validate(
            rubric([answer("a1", "covered", "missed"), answer("a1", "missed", "missed")])
        )
    with pytest.raises(ValidationError):
        LabelledRubric.model_validate(rubric([answer("a1", "maybe", "missed")]))


@given(
    st.lists(
        st.tuples(
            st.fixed_dictionaries({"p_one": st.booleans(), "p_two": st.booleans()}),
            st.fixed_dictionaries({"p_one": st.booleans(), "p_two": st.booleans()}),
        ),
        min_size=1,
        max_size=8,
    )
)
def test_agreement_is_a_share_and_is_symmetric_under_flipping(
    raw: list[tuple[dict[str, bool], dict[str, bool]]],
) -> None:
    def named(d: dict[str, bool]) -> dict[str, str]:
        return {k: ("covered" if v else "missed") for k, v in d.items()}

    pairs = [(named(labels), named(predicted)) for labels, predicted in raw]
    result = rubric_agreement("tiny", pairs)
    assert 0 <= result.agree <= result.total == 2 * len(pairs)
    assert 0.0 <= result.rate <= 1.0  # type: ignore[operator]

    flipped = [
        (
            {k: ("missed" if v == "covered" else "covered") for k, v in labels.items()},
            predicted,
        )
        for labels, predicted in pairs
    ]
    opposite = rubric_agreement("tiny", flipped)
    assert opposite.agree + result.agree == result.total


@given(st.lists(st.booleans(), min_size=1, max_size=10))
def test_a_grader_that_matches_the_labels_scores_one(labels: list[bool]) -> None:
    pairs = [
        ({"p_one": ("covered" if v else "missed")}, {"p_one": ("covered" if v else "missed")})
        for v in labels
    ]
    assert rubric_agreement("tiny", pairs).rate == 1.0


@given(st.lists(st.booleans(), min_size=1, max_size=10))
def test_agreement_does_not_depend_on_answer_order(labels: list[bool]) -> None:
    pairs = [({"p_one": ("covered" if v else "missed")}, {"p_one": "covered"}) for v in labels]
    assert rubric_agreement("tiny", pairs) == rubric_agreement("tiny", list(reversed(pairs)))
