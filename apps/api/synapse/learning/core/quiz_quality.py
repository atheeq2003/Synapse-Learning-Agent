"""What a quiz eval says about one generated question. Pure: no I/O, no clock, no model.

A generated question passes when every judgement that applies to it is affirmative. Its level
must be the one it claims (a second model opinion, `LevelCheck`). A multiple-choice question's
key must be correct and the only correct option (`KeyCheck`, the same check a learner's question
gets before it is served). A question whose judgement is missing fails with "not judged": a
gap in the run is a failure, never a pass. Free-text questions get no key judgement here, so
their rubric's correctness is outside this eval and the report says so.
"""

from dataclasses import dataclass
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from synapse.learning.core.generation import GeneratedQuestion, KeyCheck

LEVEL_PROMPT_ID: Final = "question_level@v1"
KEY_PROMPT_ID: Final = "question_check@v1"


class LevelCheck(BaseModel):
    """A second opinion on one question's level. Nothing else."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    level_matches: bool


@dataclass(frozen=True, slots=True)
class QuestionVerdict:
    level: Literal["recall", "apply", "transfer"]
    kind: Literal["mcq", "free_text"]
    failures: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not self.failures


def judge_question(
    question: GeneratedQuestion,
    key_check: KeyCheck | None,
    level_check: LevelCheck | None,
) -> QuestionVerdict:
    """The verdict for one generated question and its judgements (None when not judged)."""
    failures: list[str] = []
    if level_check is None:
        failures.append("level not judged")
    elif not level_check.level_matches:
        failures.append(f"does not test the {question.level} level")
    if question.kind == "mcq":
        if key_check is None:
            failures.append("key not judged")
        elif not key_check.key_correct:
            failures.append("the key is not a correct answer")
        elif not key_check.only_one_correct:
            failures.append("more than one option is correct")
    return QuestionVerdict(question.level, question.kind, tuple(failures))
