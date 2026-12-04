"""What the model returns when it writes or checks questions. Content and rubric results only.

No field holds a learner's state; the model never says whether anyone knows anything. A model
answer that does not fit these shapes is an error, never repaired.
"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

KeyPointId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{1,39}$")]
MAX_QUESTIONS = 12


class RubricPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key_point_id: KeyPointId
    text: str = Field(min_length=1, max_length=300)


class GeneratedQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    level: Literal["recall", "apply", "transfer"]
    kind: Literal["mcq", "free_text"]
    stem: str = Field(min_length=1, max_length=1000)
    options: list[str] = Field(default_factory=list, max_length=6)
    answer_index: int | None = None
    rubric: list[RubricPoint] = Field(default_factory=list, max_length=6)
    key_point_ids: list[KeyPointId] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if not self.stem.strip():
            raise ValueError("a question needs a stem")
        if self.kind == "mcq":
            if any(not option.strip() for option in self.options):
                raise ValueError("an mcq option cannot be blank")
            if not 3 <= len(self.options) <= 5 or len({o.strip() for o in self.options}) != len(
                self.options
            ):
                raise ValueError("an mcq needs 3 to 5 different options")
            if self.answer_index is None or not 0 <= self.answer_index < len(self.options):
                raise ValueError("an mcq needs the index of its key")
        else:
            if self.options or self.answer_index is not None:
                raise ValueError("a free-text question has no options or key")
            if not self.rubric:
                raise ValueError("a free-text question needs a rubric")
            known = {point.key_point_id for point in self.rubric}
            if not set(self.key_point_ids) <= known:
                raise ValueError("key points must come from the rubric")
        return self


class GeneratedQuestions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    questions: list[GeneratedQuestion] = Field(min_length=1, max_length=MAX_QUESTIONS)


class KeyCheck(BaseModel):
    """A second opinion on one multiple-choice key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key_correct: bool
    only_one_correct: bool

    @property
    def passed(self) -> bool:
        return self.key_correct and self.only_one_correct
