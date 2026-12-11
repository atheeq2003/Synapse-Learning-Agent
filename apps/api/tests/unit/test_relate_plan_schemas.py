"""What the relate planner's models may answer: parsed, bounded, and nothing extra."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from synapse.platform.llm.schema_guard import forbidden_fields
from synapse.tutor.relate.schemas import Bridge, Choice, Judge


def test_a_choice_is_one_uuid_and_nothing_else() -> None:
    value = uuid4()
    assert Choice.model_validate({"candidate_id": str(value)}).candidate_id == value
    with pytest.raises(ValidationError):
        Choice.model_validate({"candidate_id": "not-an-id"})
    with pytest.raises(ValidationError):
        Choice.model_validate({"candidate_id": str(value), "state": "learned"})


def test_a_bridge_is_a_bounded_text() -> None:
    assert Bridge.model_validate({"text": "Like RNNs, except it has gates."}).text
    with pytest.raises(ValidationError):
        Bridge.model_validate({"text": ""})
    with pytest.raises(ValidationError):
        Bridge.model_validate({"text": "x" * 601})


@pytest.mark.parametrize("score", [-0.1, 1.1])
def test_a_judge_score_is_a_fraction(score: float) -> None:
    with pytest.raises(ValidationError):
        Judge.model_validate({"correct": score, "relevant": 1, "uses_anchor": 1})


def test_a_judge_maps_to_a_rubric() -> None:
    rubric = Judge(correct=0.9, relevant=0.8, uses_anchor=0.7).rubric()
    assert (rubric.correct, rubric.relevant, rubric.uses_anchor) == (0.9, 0.8, 0.7)


@pytest.mark.parametrize("model", [Choice, Bridge, Judge])
def test_the_output_models_name_no_state_words(model: type) -> None:
    """The output schema check of the prompt loader refuses state words; this keeps them out."""
    assert forbidden_fields(model) == []
