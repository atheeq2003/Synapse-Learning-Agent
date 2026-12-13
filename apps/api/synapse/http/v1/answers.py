"""`POST /v1/questions/{question_id}/answers` and `GET /v1/answers/{answer_id}`: answer a checked
question and read back its grade. The verdict comes from code; a free-text answer whose grading
cannot run right now comes back `pending`, with no evidence recorded."""

from datetime import UTC, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints, model_validator

from synapse.http.client import SIGNED_IN_LIMIT, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from synapse.identity import service as identity
from synapse.learning import grading, probes
from synapse.learning.core.grading import MAX_ANSWER_CHARS
from synapse.learning.errors import InvalidAnswerError
from synapse.platform.jobs import trace_headers
from synapse.platform.settings import Settings

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])


class AnswerRequest(BaseModel):
    """Send `selected_index` for a multiple-choice question, `text` for a free-text one. The
    `idempotency_key` makes a retry safe: the same key returns the first result."""

    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=100)
    ]
    selected_index: int | None = Field(default=None, ge=0, le=5)
    text: Annotated[str, StringConstraints(max_length=MAX_ANSWER_CHARS * 2)] | None = None
    probe_id: UUID | None = Field(
        default=None,
        description="Set when the question is one of an open probe's: the answer is recorded as"
        " a probe answer. Probe questions are multiple choice, so send `selected_index`.",
    )
    confidence: Literal["sure", "unsure"] | None = Field(
        default=None,
        description="How sure the learner was. A wrong answer sent as `sure` opens a"
        " misconception flag on the question's key points (until a later correct answer on one).",
    )

    @model_validator(mode="after")
    def _one_of(self) -> Self:
        if (self.selected_index is None) == (self.text is None):
            raise ValueError("send selected_index or text, not both")
        return self


class AnswerResult(BaseModel):
    """`graded`: `passed` says whether the answer was right. `pending`: grading could not run;
    it is retried and `passed` stays null (read `GET /answers/{answer_id}` later). `failed`:
    grading was given up; no evidence was recorded."""

    answer_id: UUID
    status: Literal["graded", "pending", "failed"]
    passed: bool | None
    rubric_version: str | None = None


@router.post(
    "/questions/{question_id}/answers", openapi_extra=effects("write", "llm") | csrf_header()
)
async def post_answer(
    question_id: UUID,
    body: AnswerRequest,
    request: Request,
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("answers", per_user=True))],
) -> AnswerResult:
    """Answer a checked question. 403 `email_not_confirmed`, 404 for a question that is not
    served to you (or a `probe_id` that is not yours), 422 `invalid_answer` when the answer does
    not fit the question."""
    settings: Settings = request.app.state.settings
    await identity.require_confirmed_email(principal.uow, flags=settings.flags())
    now = datetime.now(UTC)
    if body.probe_id is not None:
        if body.selected_index is None:
            raise InvalidAnswerError
        answered = await probes.answer(
            principal.uow,
            body.probe_id,
            question_id=question_id,
            selected_index=body.selected_index,
            key=body.idempotency_key,
            now=now,
            sure=body.confidence == "sure",
        )
        return AnswerResult(answer_id=answered.answer_id, status="graded", passed=answered.passed)
    if body.selected_index is not None:
        done = await grading.submit_mcq(
            principal.uow,
            question_id=question_id,
            selected_index=body.selected_index,
            key=body.idempotency_key,
            now=now,
            sure=body.confidence == "sure",
        )
        return AnswerResult(answer_id=done.answer_id, status="graded", passed=done.passed)
    if body.text is None:  # unreachable: the model needs one of the two
        raise InvalidAnswerError
    headers = trace_headers()
    outcome = await grading.submit_free_text(
        principal.uow,
        request.app.state.gateway,
        question_id=question_id,
        text=body.text,
        key=body.idempotency_key,
        now=now,
        traceparent=headers.get("traceparent"),
        request_id=headers.get("request_id"),
        sure=body.confidence == "sure",
    )
    if isinstance(outcome, grading.Graded):
        return AnswerResult(
            answer_id=outcome.answer_id,
            status="graded",
            passed=outcome.passed,
            rubric_version=outcome.rubric_version,
        )
    return AnswerResult(answer_id=outcome.answer_id, status=outcome.status, passed=None)


@router.get("/answers/{answer_id}", openapi_extra=effects("read"))
async def get_answer(answer_id: UUID, principal: CurrentSession) -> AnswerResult:
    """The state of one of your answers. 404 for an id that is not yours."""
    found = await grading.answer_status(principal.uow, answer_id)
    return AnswerResult(
        answer_id=found.answer_id,
        status=found.status,
        passed=found.passed,
        rubric_version=found.rubric_version,
    )
