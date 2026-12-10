"""Grade answers to checked questions and turn the grade into evidence.

An MCQ is graded in code. A free-text answer goes to the `small`-role grader, which returns only
a rubric result per key point; `learning.core.grading.passed` decides what that means. The answer
reaches the prompt only as a quoted data block. When grading cannot run (provider error, bad
output, budget, breaker) a `pending_grades` row keeps the answer, no evidence is written, and the
sweeper tries again with a growing delay. Evidence is written by `record_evidence` only, in the
same transaction as the `check_answers` row, so a graded answer and its evidence appear together.

Every function takes the caller's `uow` and never commits.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.budget.service import BreakerOpenError, BudgetExceededError
from synapse.errors import NotFoundError
from synapse.graph import service as graph
from synapse.identity import service as identity
from synapse.learning import grades, service
from synapse.learning.core import grading
from synapse.learning.core.grading import GradeMismatchError, GradeResult
from synapse.learning.errors import InvalidAnswerError
from synapse.learning.service import Difficulty
from synapse.platform.db import Database, SchedDatabase, UnitOfWork
from synapse.platform.ids import new_id
from synapse.platform.llm.errors import LlmOutputInvalid, LlmProviderError
from synapse.platform.llm.gateway import LlmGateway

log = structlog.get_logger("synapse.learning")
tracer = trace.get_tracer("synapse.learning")

GRADE_PROMPT: Final = "grade_answer@v1"
# The evidence an answer writes: a check, a probe, a quick check, or a scheduled review.
Evidence = Literal["check", "probe", "quick", "review"]
SWEEP_BATCH: Final = 50
# Only these mean "grading cannot run right now". A broken prompt or config is a bug and raises.
_CANNOT_GRADE: Final = (LlmProviderError, LlmOutputInvalid, BudgetExceededError, BreakerOpenError)


@dataclass(frozen=True, slots=True)
class Graded:
    answer_id: UUID
    passed: bool
    rubric_version: str | None = None
    status: Literal["graded"] = "graded"


@dataclass(frozen=True, slots=True)
class GradePending:
    answer_id: UUID
    status: Literal["pending"] = "pending"


@dataclass(frozen=True, slots=True)
class GradeFailed:
    """Grading was given up for this answer; no evidence was recorded."""

    answer_id: UUID
    status: Literal["failed"] = "failed"


Submitted = Graded | GradePending | GradeFailed


@dataclass(frozen=True, slots=True)
class _Grade:
    result: GradeResult
    prompt_id: str
    model: str


def _evidence_key(key: str) -> str:
    return f"answer:{key}"


def _error_code(error: Exception) -> str:
    code = getattr(error, "code", None)
    return code if isinstance(code, str) else "grading_failed"


async def _existing(uow: UnitOfWork, key: str) -> Submitted | None:
    user_id = uow.scope.user_id
    done = await grades.answer_by_key(uow.session, user_id, key)
    if done is not None:
        return Graded(done[0], done[1], done[2])
    waiting = await grades.pending_by_key(uow.session, user_id, key)
    if waiting is not None:
        return GradeFailed(waiting[0]) if waiting[1] == "failed" else GradePending(waiting[0])
    return None


async def answered_before(uow: UnitOfWork, key: str) -> Submitted | None:
    """The stored result of the answer sent under `key`, if one was. A repeated request then
    gets that result and writes nothing, whatever the state of the concept now."""
    return await _existing(uow, key)


async def submit_mcq(
    uow: UnitOfWork,
    *,
    question_id: UUID,
    selected_index: int,
    key: str,
    now: datetime,
    evidence: Evidence = "check",
    sure: bool = False,
    difficulty: Difficulty = "medium",
) -> Graded:
    """Grade a multiple-choice answer in code and record the evidence (a `probe_answer` when
    `evidence` is "probe", a `review` when it is "review", else a `check_answer`). `sure` is the
    learner's confidence tag: a wrong answer tagged sure opens a misconception flag on the
    question's key points. `difficulty` is the weight step of the evidence (a quick check sets it
    from the question's level). A repeated `key` returns the first result and writes nothing."""
    with tracer.start_as_current_span("learning.submit_mcq"):
        await identity.require_active(uow)
        existing = await _existing(uow, key)
        if isinstance(existing, Graded):
            return existing
        question = await grades.question(uow.session, question_id)
        if question is None:
            raise NotFoundError
        if question.kind != "mcq" or question.answer_index is None:
            raise InvalidAnswerError
        try:
            passed = grading.grade_mcq(selected_index, question.answer_index, len(question.options))
        except ValueError:
            raise InvalidAnswerError from None
        return await _record(
            uow,
            answer_id=new_id(),
            question=question,
            kind="mcq",
            selected_index=selected_index,
            answer_text=None,
            grade=None,
            passed=passed,
            key=key,
            occurred_at=now,
            now=now,
            evidence=evidence,
            sure=sure,
            difficulty=difficulty,
        )


async def submit_free_text(
    uow: UnitOfWork,
    gateway: LlmGateway,
    *,
    question_id: UUID,
    text: str,
    key: str,
    now: datetime,
    traceparent: str | None,
    request_id: str | None,
    sure: bool = False,
    evidence: Evidence = "check",
) -> Submitted:
    """Grade a free-text answer. When grading cannot run, store it as a pending grade and write
    no evidence. A repeated `key` returns the first result. `sure` and `evidence` are kept with a
    pending grade so the retry that grades it writes the same evidence."""
    with tracer.start_as_current_span("learning.submit_free_text"):
        await identity.require_active(uow)
        existing = await _existing(uow, key)
        if existing is not None:
            return existing
        question = await grades.question(uow.session, question_id)
        if question is None:
            raise NotFoundError
        text = text.strip()
        if question.kind != "free_text" or not 0 < len(text) <= grading.MAX_ANSWER_CHARS:
            raise InvalidAnswerError
        try:
            grade = await _grade(uow, gateway, question, text)
        except (*_CANNOT_GRADE, GradeMismatchError) as error:
            pending_id = new_id()
            code = _error_code(error)
            stored = await grades.insert_pending(
                uow.session,
                pending_id=pending_id,
                user_id=uow.scope.user_id,
                question_id=question.id,
                concept_id=question.concept_id,
                answer_text=text,
                key=key,
                next_attempt_at=now + timedelta(seconds=grading.retry_delay_seconds(1)),
                error_code=code,
                traceparent=traceparent,
                request_id=request_id,
                now=now,
                sure=sure,
                evidence=evidence,
            )
            if not stored:  # a request with the same key got there first
                return await _existing(uow, key) or GradePending(pending_id)
            log.info("grade_pending", reason=code)
            return GradePending(pending_id)
        return await _finish(
            uow, question, text, grade, key, new_id(), now, now, sure=sure, evidence=evidence
        )


async def _grade(
    uow: UnitOfWork, gateway: LlmGateway, question: grades.QuestionForGrading, text: str
) -> _Grade:
    """Ask the grader. The result is checked against the rubric before anyone uses it."""
    rubric = "\n".join(f"{point['key_point_id']}: {point['text']}" for point in question.rubric)
    answer = await gateway.structured(
        GradeResult,
        GRADE_PROMPT,
        {
            "concept": await _concept_name(uow, question),
            "stem": question.stem,
            "rubric": rubric,
            "answer": text,
        },
        user_id=uow.scope.user_id,
    )
    grading.passed(answer.value, [p["key_point_id"] for p in question.rubric], text)
    return _Grade(answer.value, answer.result.prompt_id, answer.result.model)


async def _concept_name(uow: UnitOfWork, question: grades.QuestionForGrading) -> str:
    words = await graph.concept_words(uow.session, question.concept_id)
    return words[0] if words else ""


async def _finish(
    uow: UnitOfWork,
    question: grades.QuestionForGrading,
    text: str,
    grade: _Grade,
    key: str,
    answer_id: UUID,
    occurred_at: datetime,
    now: datetime,
    *,
    sure: bool,
    evidence: Evidence = "check",
) -> Graded:
    ids = [point["key_point_id"] for point in question.rubric]
    passed = grading.passed(grade.result, ids, text)
    return await _record(
        uow,
        answer_id=answer_id,
        question=question,
        kind="free_text",
        selected_index=None,
        answer_text=text,
        grade=grade,
        passed=passed,
        key=key,
        occurred_at=occurred_at,
        now=now,
        sure=sure,
        key_points=grading.touched_key_points(grade.result, ids, passed),
        evidence=evidence,
    )


async def _record(
    uow: UnitOfWork,
    *,
    answer_id: UUID,
    question: grades.QuestionForGrading,
    kind: Literal["mcq", "free_text"],
    selected_index: int | None,
    answer_text: str | None,
    grade: _Grade | None,
    passed: bool,
    key: str,
    occurred_at: datetime,
    now: datetime,
    evidence: Evidence = "check",
    sure: bool = False,
    key_points: tuple[str, ...] | None = None,
    difficulty: Difficulty = "medium",
) -> Graded:
    """Evidence first (it takes the user lock), then the answer row, in the caller's transaction."""
    if key_points is None:
        key_points = grading.touched_key_points(None, question.key_point_ids, passed)
    fields: dict[str, Any] = {
        "concept_id": question.concept_id,
        "passed": passed,
        "idempotency_key": _evidence_key(key),
        "occurred_at": occurred_at,
        "difficulty": difficulty,
        "question_id": question.id,
        "level": question.level,
        "sure": sure,
        "key_point_ids": key_points,
    }
    event: service.CheckAnswer | service.ProbeAnswer | service.Review
    if evidence == "review":
        event = service.Review(**fields)
    elif evidence == "probe":
        event = service.ProbeAnswer(**fields)
    else:
        event = service.CheckAnswer(**fields)
    recorded = await service.record_evidence(uow, event, now=now)
    version = (
        None if grade is None else grading.rubric_version(grade.prompt_id, list(question.rubric))
    )
    stored = await grades.insert_answer(
        uow.session,
        answer_id=answer_id,
        user_id=uow.scope.user_id,
        question_id=question.id,
        concept_id=question.concept_id,
        kind=kind,
        selected_index=selected_index,
        answer_text=answer_text,
        grade=None if grade is None else [p.model_dump() for p in grade.result.points],
        rubric_version=version,
        grader_prompt_id=None if grade is None else grade.prompt_id,
        grader_model=None if grade is None else grade.model,
        passed=passed,
        evidence_seq=recorded.seq,
        key=key,
        now=now,
    )
    if not stored:  # a request with the same key got there first: answer with its row, not ours
        first = await _existing(uow, key)
        if isinstance(first, Graded):
            return first
    log.info("answer_graded", kind=kind, passed=passed)
    return Graded(answer_id, passed, version)


@dataclass(frozen=True, slots=True)
class AnswerStatus:
    answer_id: UUID
    status: Literal["graded", "pending", "failed"]
    passed: bool | None
    rubric_version: str | None


async def answer_status(uow: UnitOfWork, answer_id: UUID) -> AnswerStatus:
    """What became of one of the caller's answers. 404 for an id that is not theirs."""
    user_id = uow.scope.user_id
    stored = await grades.answer(uow.session, user_id, answer_id)
    if stored is not None:
        return AnswerStatus(answer_id, "graded", stored.passed, stored.rubric_version)
    waiting = await grades.pending(uow.session, user_id, answer_id)
    if waiting is None:
        raise NotFoundError
    if waiting.status == "graded":  # settled, but the answer row may carry another id (same key)
        done = await grades.answer_by_key(uow.session, user_id, waiting.idempotency_key)
        if done is not None:
            return AnswerStatus(answer_id, "graded", done[1], done[2])
    # A grade cancelled by a memory reset (`skipped`) will never finish: it reads as failed.
    ended = waiting.status in ("failed", "skipped")
    status: Literal["pending", "failed"] = "failed" if ended else "pending"
    return AnswerStatus(answer_id, status, None, None)


GradeOutcome = Literal["graded", "retry", "failed", "skipped"]


async def grade_pending(
    uow: UnitOfWork, gateway: LlmGateway, pending_id: UUID, *, now: datetime
) -> GradeOutcome:
    """Try again to grade one pending answer. `skipped` when it is not due or another worker has
    it. Gives up (`failed`, no evidence) after `MAX_ATTEMPTS` tries."""
    user_id = uow.scope.user_id
    with tracer.start_as_current_span("learning.grade_pending"):
        if not await grades.lock_due(uow.session, user_id, pending_id, now):
            return "skipped"
        waiting = await grades.pending(uow.session, user_id, pending_id)
        if waiting is None or waiting.status != "pending":
            return "skipped"
        question = await grades.question(uow.session, waiting.question_id)
        if question is None or question.kind != "free_text":
            await grades.settle_pending(
                uow.session,
                user_id,
                pending_id,
                status="failed",
                error_code="question_gone",
                now=now,
            )
            return "failed"
        try:
            grade = await _grade(uow, gateway, question, waiting.answer_text)
        except (*_CANNOT_GRADE, GradeMismatchError) as error:
            code = _error_code(error)
            attempts = waiting.attempts + 1
            if attempts >= grading.MAX_ATTEMPTS:
                await grades.settle_pending(
                    uow.session, user_id, pending_id, status="failed", error_code=code, now=now
                )
                log.warning("grade_failed", reason=code, attempts=attempts)
                return "failed"
            delay = timedelta(seconds=grading.retry_delay_seconds(attempts + 1))
            await grades.retry_later(
                uow.session, user_id, pending_id, next_attempt_at=now + delay, error_code=code
            )
            log.info("grade_retry", reason=code, attempts=attempts)
            return "retry"
        await _finish(
            uow,
            question,
            waiting.answer_text,
            grade,
            waiting.idempotency_key,
            pending_id,
            waiting.created_at,
            now,
            sure=waiting.sure,
            evidence=waiting.evidence,
        )
        await grades.settle_pending(
            uow.session, user_id, pending_id, status="graded", error_code=None, now=now
        )
        return "graded"


async def sweep_pending(
    *,
    sched_db: SchedDatabase,
    database: Database,
    gateway: LlmGateway,
    now: datetime,
    limit: int = SWEEP_BATCH,
) -> int:
    """Grade the pending answers that are due, one `user_tx` each. Returns how many ended
    (graded or given up). One failing row never stops the others."""
    async with sched_db.system_tx() as system:
        due = await grades.due_ids(system.session, now, limit)
    ended = 0
    for pending_id, user_id in due:
        try:
            async with database.user_tx(user_id) as uow:
                outcome = await grade_pending(uow, gateway, pending_id, now=now)
        except Exception as error:
            log.warning("grade_sweep_failed", error=type(error).__name__)
            continue
        if outcome in ("graded", "failed"):
            ended += 1
    return ended
