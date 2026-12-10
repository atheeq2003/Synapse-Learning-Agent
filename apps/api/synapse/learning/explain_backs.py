"""Explain it back: the learner explains a concept in their own words and a `small`-role grader
checks the explanation against the concept's key points.

The grader returns only a rubric result per key point (`GradeResult`).
`learning.core.grading.passed` decides the verdict, and one `explain_back` evidence event is
recorded through `record_evidence` in the same transaction as the stored explanation. Nothing here
writes a state: the chip reads the state after the event is stored. The feedback shows the
checklist and no score.

Every function takes the caller's `uow` (or the gateway) and never commits.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.errors import NotFoundError
from synapse.graph import service as graph
from synapse.identity import service as identity
from synapse.learning import explain_back_rows, service
from synapse.learning import grading as free_text
from synapse.learning.core import explain_back as rules
from synapse.learning.core import grading as verdict
from synapse.learning.core.grading import GradeMismatchError, GradeResult
from synapse.learning.core.knowledge import EffectiveState
from synapse.learning.errors import (
    ExplainBackUnavailableError,
    GraderUnavailableError,
    InvalidAnswerError,
)
from synapse.platform.db import UnitOfWork
from synapse.platform.ids import new_id
from synapse.platform.llm.errors import LlmOutputInvalid, LlmProviderError
from synapse.platform.llm.gateway import LlmGateway

log = structlog.get_logger("synapse.learning")
tracer = trace.get_tracer("synapse.learning")

# The same grader prompt as a checked free-text answer: it grades a quoted answer against a rubric.
GRADE_PROMPT: Final = free_text.GRADE_PROMPT
STEM: Final = "Explain {concept} in your own words, as if to a colleague."
_GRADER_FAILED: Final = (LlmProviderError, LlmOutputInvalid, GradeMismatchError)

Result = Literal["covered", "missed", "misconception"]


@dataclass(frozen=True, slots=True)
class Point:
    key_point_id: str
    text: str
    result: Result
    misconception_id: str | None


@dataclass(frozen=True, slots=True)
class View:
    id: UUID
    concept_id: UUID
    points: list[Point]
    start_state: EffectiveState
    state: EffectiveState

    @property
    def changed(self) -> bool:
        return self.start_state != self.state


async def _require_concept(uow: UnitOfWork, concept_id: UUID) -> tuple[UUID, str]:
    resolved = await graph.resolve_concept(uow.session, concept_id)
    words = await graph.concept_words(uow.session, resolved)
    if words is None:
        raise NotFoundError
    return resolved, words[0]


def _points(grade: GradeResult, rubric: list[dict[str, str]]) -> list[Point]:
    """One point per key point, in rubric order (the grader's own order is not kept)."""
    graded = {point.key_point_id: point for point in grade.points}
    texts = {point["key_point_id"]: point["text"] for point in rubric}
    return [
        Point(
            key_point_id=key,
            text=texts.get(key, ""),
            result=graded[key].result,
            misconception_id=graded[key].misconception_id,
        )
        for key in rules.in_rubric_order(rubric, graded)
    ]


async def explain(
    uow: UnitOfWork,
    gateway: LlmGateway,
    concept_id: UUID,
    *,
    text: str,
    key: str,
    now: datetime,
) -> View:
    """Grade the learner's explanation of a concept and record its evidence. A repeated `key`
    returns the first result and writes nothing. Raises `InvalidAnswerError` (no model call) for
    an empty, one-word or over-long explanation, `ExplainBackUnavailableError` when the concept has
    no key points yet, and `GraderUnavailableError` (nothing recorded) when grading cannot run."""
    with tracer.start_as_current_span("learning.explain_back"):
        await identity.require_active(uow)
        user_id = uow.scope.user_id
        concept, name = await _require_concept(uow, concept_id)
        stored = await explain_back_rows.by_key(uow.session, user_id, key)
        if stored is not None:
            if stored.concept_id != concept:  # the key was used for another concept
                raise NotFoundError
            return await _stored_view(uow, stored, now=now)
        if rules.refusal(text) is not None:
            raise InvalidAnswerError
        rubric = rules.rubric_points(await explain_back_rows.rubrics(uow.session, concept))
        if not rubric:
            raise ExplainBackUnavailableError
        start = (await service.states_for(uow, [concept], now=now))[concept]
        ids = [point["key_point_id"] for point in rubric]
        answer_text = text.strip()
        try:
            answer = await gateway.structured(
                GradeResult,
                GRADE_PROMPT,
                {
                    "concept": name,
                    "stem": STEM.format(concept=name),
                    "rubric": "\n".join(f"{p['key_point_id']}: {p['text']}" for p in rubric),
                    "answer": answer_text,
                },
                user_id=user_id,
            )
            passed = verdict.passed(answer.value, ids, answer_text)
        except _GRADER_FAILED as error:
            log.info("explain_back_grader_unavailable", reason=type(error).__name__)
            raise GraderUnavailableError from None
        touched = verdict.touched_key_points(answer.value, ids, passed)
        recorded = await service.record_evidence(
            uow,
            service.ExplainBack(
                concept_id=concept,
                passed=passed,
                idempotency_key=f"explain:{key}",
                occurred_at=now,
                key_point_ids=touched,
            ),
            now=now,
        )
        grade = [point.model_dump() for point in answer.value.points]
        explain_id = new_id()
        inserted = await explain_back_rows.insert(
            uow.session,
            explain_id=explain_id,
            user_id=user_id,
            concept_id=concept,
            key=key,
            answer_text=answer_text,
            grade=grade,
            passed=passed,
            grader_prompt_id=answer.result.prompt_id,
            grader_model=answer.result.model,
            evidence_seq=recorded.seq,
            now=now,
        )
        if not inserted:  # a request with the same key got there first: its result stands
            first = await explain_back_rows.by_key(uow.session, user_id, key)
            if first is None:
                raise RuntimeError("explain-back key clash without a row")
            return await _stored_view(uow, first, now=now)
        log.info("explain_back_graded", passed=passed)
        after = (await service.states_for(uow, [concept], now=now))[concept]
        return View(explain_id, concept, _points(answer.value, rubric), start, after)


async def _stored_view(uow: UnitOfWork, stored: explain_back_rows.Stored, *, now: datetime) -> View:
    rubric = rules.rubric_points(await explain_back_rows.rubrics(uow.session, stored.concept_id))
    grade = GradeResult.model_validate({"points": stored.grade})
    state = (await service.states_for(uow, [stored.concept_id], now=now))[stored.concept_id]
    # The start state of a replayed answer is not kept: the state now is what the caller can see.
    return View(stored.id, stored.concept_id, _points(grade, rubric), state, state)
