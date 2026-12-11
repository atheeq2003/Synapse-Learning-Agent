"""What the relate planner's models must answer. Each answer is parsed into one of these models;
an answer that does not fit is an error, never repaired. None of them holds state or a decision:
code reads the ids, the text and the scores, and decides.
"""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from synapse.tutor.core.relate import Rubric


class Choice(BaseModel):
    """The `small` model's pick: the id of one candidate it was offered."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_id: UUID


class Bridge(BaseModel):
    """The `large` model's draft: two or three sentences, "like X, except…"."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str = Field(min_length=1, max_length=600)


class Judge(BaseModel):
    """The `small` model's rubric: one score from 0 to 1 per line. Nothing else."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    correct: float = Field(ge=0.0, le=1.0)
    relevant: float = Field(ge=0.0, le=1.0)
    uses_anchor: float = Field(ge=0.0, le=1.0)

    def rubric(self) -> Rubric:
        return Rubric(self.correct, self.relevant, self.uses_anchor)
