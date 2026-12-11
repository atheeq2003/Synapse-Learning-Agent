"""How often the grader agrees with hand labels, per rubric. Pure: no I/O, no clock, no model.

A labelled answer says, for each key point of its rubric, whether the answer covers it. The
grader returns the same per point (`covered`, `missed`, or `misconception`). Agreement is the
share of key points where the two match, counted over every answer of the rubric. A misconception
counts as not covered, the same as a miss, because a learner does not pass on either.

A grader result that names a key point the labels lack, or leaves one out, disagrees on that key
point: a result that does not fit the rubric is never repaired. A rubric with no labelled key
points has no rate (it is pending, not a pass).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from synapse.learning.core.generation import KeyPointId, RubricPoint

TARGET: Final = 0.85

Label = Literal["covered", "missed"]


class LabelledAnswer(BaseModel):
    """One answer and its hand label for every key point of its rubric."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,60}$")
    text: str = Field(min_length=1, max_length=2000)
    labels: dict[KeyPointId, Label] = Field(min_length=1)


class LabelledRubric(BaseModel):
    """A rubric with the answers labelled against it. Labels cover exactly its key points."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    rubric_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,60}$")
    concept: str = Field(min_length=1)
    stem: str = Field(min_length=1)
    key_points: list[RubricPoint] = Field(min_length=1, max_length=6)
    answers: list[LabelledAnswer] = Field(min_length=1)

    @model_validator(mode="after")
    def _labels_match_rubric(self) -> "LabelledRubric":
        ids = {point.key_point_id for point in self.key_points}
        if len(ids) != len(self.key_points):
            raise ValueError("a rubric names each key point once")
        for answer in self.answers:
            if set(answer.labels) != ids:
                raise ValueError(f"answer {answer.id} is not labelled for every key point")
        if len({a.id for a in self.answers}) != len(self.answers):
            raise ValueError("answer ids are not unique")
        return self


@dataclass(frozen=True, slots=True)
class RubricAgreement:
    rubric_id: str
    agree: int
    total: int

    @property
    def rate(self) -> float | None:
        """The share of key points that agree, or None when nothing was labelled."""
        return self.agree / self.total if self.total else None

    def meets(self, target: float = TARGET) -> bool | None:
        """True or False against the target; None when there is no rate to judge."""
        rate = self.rate
        return None if rate is None else rate >= target


def normalise(result: str) -> Label:
    """What the grader's result counts as for agreement: covered, or not covered."""
    return "covered" if result == "covered" else "missed"


def pair_agreement(labels: Mapping[str, str], predicted: Mapping[str, str]) -> tuple[int, int]:
    """`(agree, total)` for one answer. Key points named on either side are counted; a key point
    that is labelled but not predicted, or predicted but not labelled, disagrees."""
    keys = set(labels) | set(predicted)
    agree = 0
    for key in keys:
        if key in labels and key in predicted and normalise(predicted[key]) == labels[key]:
            agree += 1
    return agree, len(keys)


def rubric_agreement(
    rubric_id: str, pairs: Sequence[tuple[Mapping[str, str], Mapping[str, str]]]
) -> RubricAgreement:
    """Agreement over every answer of one rubric. `pairs` holds `(labels, predicted)` per answer,
    each a map from key point id to a result."""
    agree = 0
    total = 0
    for labels, predicted in pairs:
        a, t = pair_agreement(labels, predicted)
        agree += a
        total += t
    return RubricAgreement(rubric_id, agree, total)
