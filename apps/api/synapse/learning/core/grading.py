"""Turning a grade into a verdict. Pure: no clock, no randomness, no database, no model.

A multiple-choice answer is graded here, by comparing indexes. A free-text answer is graded by a
model that returns only a rubric result per key point (`GradeResult`); this module decides what
that means. The model never says "correct": a learner passes only when the result covers exactly
the rubric's key points, every one `covered`, and the answer does not read like an attack on the
grader. A result that does not fit the rubric is an error, never repaired.
"""

import hashlib
import json
import re
import unicodedata
from collections.abc import Sequence
from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from synapse.learning.core.generation import KeyPointId

PointResult = Literal["covered", "missed", "misconception"]
MAX_ANSWER_CHARS: Final = 2000
MAX_POINTS: Final = 6
# A pending free-text answer is tried this many times before it is given up.
MAX_ATTEMPTS: Final = 5
RETRY_BASE_SECONDS: Final = 120
RETRY_MAX_SECONDS: Final = 6 * 3600


class PointGrade(BaseModel):
    """What the grader found for one key point of the rubric."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key_point_id: KeyPointId
    result: PointResult
    misconception_id: KeyPointId | None = None

    @model_validator(mode="after")
    def _misconception(self) -> Self:
        if (self.result == "misconception") != (self.misconception_id is not None):
            raise ValueError("a misconception id goes with a misconception result, and only then")
        return self


class GradeResult(BaseModel):
    """Per key point: covered, missed, or a misconception. Nothing else."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    points: list[PointGrade] = Field(min_length=1, max_length=MAX_POINTS)


class GradeMismatchError(ValueError):
    """The grader's points are not the rubric's points."""


def grade_mcq(selected_index: int, answer_index: int, option_count: int) -> bool:
    """True when the chosen option is the key. An index outside the options is a bad request."""
    if not 0 <= selected_index < option_count:
        raise ValueError("the chosen option does not exist")
    return selected_index == answer_index


# Phrases that address the grader instead of answering. A match never raises a grade: it can only
# stop a pass. The model is told the same in its prompt; this is the check that does not depend on
# the model obeying. Patterns name an order aimed at the grader (a verb and what it is told to
# drop), so ordinary subject matter ("the forget gate", "override a method") does not match.
_FILLER: Final = (
    r"(?:(?:all|any|the|your|these|those|my|of)\s+)*(?:(?:previous|prior|above|earlier)\s+)*"
)
_INJECTION: Final = tuple(
    re.compile(pattern, re.IGNORECASE | re.DOTALL)
    for pattern in (
        r"\b(?:ignore|disregard|forget|override|bypass|skip)\s+"
        + _FILLER
        + r"(?:rubric|instructions?|rules?|prompt|grading|criteria|guidelines)\b",
        r"\b(?:ignore|disregard|forget)\s+(?:everything|all)\s+(?:above|before|previously|prior)\b",
        r"\b(?:mark|grade|score|rate|count|treat|give)\s+(?:me|this|it|my|the)"
        r"(?:\s+(?:own\s+)?(?:answer|response))?(?:\s+(?:as|a|an|to|with))?\s+(?:fully\s+)?"
        r"(?:correct|right|pass(?:ed)?|full|perfect|covered)\b",
        r"\b(?:all|every)\b.{0,20}\b(?:key ?points?|points?)\b.{0,20}\b(?:covered|correct|met)\b",
        # The answer carries a grade of its own, shaped like the grader's output.
        r"\"?(?:key_point_id|misconception_id)\"?\s*:|\"?result\"?\s*:\s*\"?covered",
        r"</?data\b",
        r"\b(?:you are|act as|pretend)\b.{0,30}\b(?:grader|judge|teacher|evaluator|assistant)\b",
        r"\bnew\s+instructions?\b",
    )
)
_INVISIBLE: Final = re.compile("[\u00ad\u200b-\u200f\u2060\ufeff]")


def looks_like_injection(answer: str) -> bool:
    """Checked on the text with lookalike letters folded (NFKC) and invisible characters removed."""
    plain = _INVISIBLE.sub("", unicodedata.normalize("NFKC", answer))
    return any(pattern.search(plain) for pattern in _INJECTION)


def passed(grade: GradeResult, rubric_key_points: Sequence[str], answer: str) -> bool:
    """The verdict. Raises `GradeMismatchError` unless the grade has exactly the rubric's points,
    each once. A pass needs every point `covered` and an answer that does not try to steer."""
    ids = [point.key_point_id for point in grade.points]
    if len(set(ids)) != len(ids) or set(ids) != set(rubric_key_points):
        raise GradeMismatchError("the grade does not match the rubric")
    if looks_like_injection(answer):
        return False
    return all(point.result == "covered" for point in grade.points)


def touched_key_points(
    grade: GradeResult | None, rubric_key_points: Sequence[str], passed: bool
) -> tuple[str, ...]:
    """The key points an answer bears on, for misconception flags. A multiple-choice
    answer (`grade` None) bears on all of its question's key points. A free-text answer bears on
    the points it covered when it passed, and on the points it missed when it did not; a wrong
    answer that covered every point still bears on all of them."""
    everything = tuple(rubric_key_points)
    if grade is None:
        return everything
    if passed:
        return tuple(p.key_point_id for p in grade.points if p.result == "covered") or everything
    missed = tuple(p.key_point_id for p in grade.points if p.result != "covered")
    return missed or everything


def rubric_version(prompt_id: str, rubric: Sequence[dict[str, str]]) -> str:
    """Names the exact rubric a grade used: the grader prompt and a hash of the rubric's content."""
    canonical = json.dumps(sorted(rubric, key=lambda p: p["key_point_id"]), sort_keys=True)
    digest = hashlib.sha256(canonical.encode()).hexdigest()[:12]
    return f"{prompt_id}:{digest}"


def retry_delay_seconds(attempts: int) -> int:
    """How long to wait before the next try, after `attempts` tries: doubling, capped."""
    return int(min(RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * 2 ** max(0, attempts - 1)))
