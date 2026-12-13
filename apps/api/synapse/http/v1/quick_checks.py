"""`POST /v1/concepts/{id}/quick-check` ("Check me") and the quick check that follows: `GET` and
`DELETE /v1/quick-checks/{id}`, and `POST /v1/quick-checks/{id}/questions/{question_id}/answer`.

A check has 3 to 5 multiple-choice questions. Each answer is graded in code and records one
`check_answer` event with the difficulty of its level. The response says where the concept's state
started and where it is now, so the page can show a change; the API decides every state.
"""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from pydantic import BaseModel, Field, StringConstraints

from synapse.http.client import SIGNED_IN_LIMIT, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from synapse.http.v1.verifications import _dispatch
from synapse.identity import service as identity
from synapse.learning import quick_checks
from synapse.platform.jobs import trace_headers
from synapse.platform.settings import Settings

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])


class QuickCheckStart(BaseModel):
    """The `idempotency_key` makes a retry safe: the same key returns the first check."""

    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=100)
    ]


class QuickCheckAnswer(BaseModel):
    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=100)
    ]
    selected_index: int = Field(ge=0, le=5)
    confidence: Literal["sure", "unsure"] | None = Field(
        default=None,
        description="How sure the learner was. A wrong answer sent as `sure` opens a"
        " misconception flag on the question's key points.",
    )


class QuickCheckQuestion(BaseModel):
    """A question as the learner sees it: never the key. `passed` is null until it is graded."""

    id: UUID
    level: Literal["recall", "apply", "transfer"]
    kind: Literal["mcq", "free_text"]
    stem: str
    options: list[str]
    passed: bool | None


class QuickCheckOut(BaseModel):
    """`status`: `preparing` (questions are being made; poll `GET`), `active`, `done` or `dropped`.
    `position` is the question to show next, 1-based ("2 of 4"). `start_state` and `state` are the
    concept's state when the check began and now; `changed` says whether they differ. `score` is
    the mastery to show (0 to 1), or null while the concept is Unknown."""

    id: UUID
    concept_id: UUID
    status: Literal["preparing", "active", "done", "dropped"]
    questions: list[QuickCheckQuestion]
    position: int
    total: int
    start_state: Literal["unknown", "learning", "fading", "learned"]
    state: Literal["unknown", "learning", "fading", "learned"]
    changed: bool
    score: float | None


class QuickCheckAnswerOut(BaseModel):
    passed: bool
    check: QuickCheckOut


def _out(view: quick_checks.View) -> QuickCheckOut:
    return QuickCheckOut(
        id=view.id,
        concept_id=view.concept_id,
        status=view.status,
        questions=[
            QuickCheckQuestion(
                id=i.question.id,
                level=i.question.level,
                kind=i.question.kind,
                stem=i.question.stem,
                options=list(i.question.options),
                passed=i.passed,
            )
            for i in view.items
        ],
        position=view.position,
        total=len(view.items),
        start_state=view.start_state,
        state=view.state,
        changed=view.changed,
        score=view.score,
    )


@router.post("/concepts/{concept_id}/quick-check", openapi_extra=effects("write") | csrf_header())
async def post_quick_check(
    concept_id: UUID,
    body: QuickCheckStart,
    request: Request,
    background: BackgroundTasks,
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("answers", per_user=True))],
) -> QuickCheckOut:
    """Start a quick check on a concept. 403 `email_not_confirmed`, 404 for a concept that does
    not exist."""
    settings: Settings = request.app.state.settings
    await identity.require_confirmed_email(principal.uow, flags=settings.flags())
    headers = trace_headers()
    view = await quick_checks.start(
        principal.uow,
        concept_id,
        key=body.idempotency_key,
        now=datetime.now(UTC),
        traceparent=headers.get("traceparent"),
        request_id=headers.get("request_id"),
    )
    if view.fill_id is not None:
        background.add_task(_dispatch, request.app.state.celery, view.fill_id, headers)
    return _out(view)


@router.get("/quick-checks/{check_id}", openapi_extra=effects("read", "write"))
async def get_quick_check(
    check_id: UUID,
    request: Request,
    background: BackgroundTasks,
    principal: CurrentSession,
) -> QuickCheckOut:
    """The check now. A `preparing` one looks for questions again. 404 for an id that is not
    yours."""
    headers = trace_headers()
    view = await quick_checks.read(
        principal.uow,
        check_id,
        now=datetime.now(UTC),
        traceparent=headers.get("traceparent"),
        request_id=headers.get("request_id"),
    )
    if view.fill_id is not None:
        background.add_task(_dispatch, request.app.state.celery, view.fill_id, headers)
    return _out(view)


@router.post(
    "/quick-checks/{check_id}/questions/{question_id}/answer",
    openapi_extra=effects("write") | csrf_header(),
)
async def post_quick_check_answer(
    check_id: UUID,
    question_id: UUID,
    body: QuickCheckAnswer,
    request: Request,
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("answers", per_user=True))],
) -> QuickCheckAnswerOut:
    """Answer one question of the check. A repeated answer returns the first result. 403
    `email_not_confirmed`, 404 for a check or question that is not yours, 409 `quick_check_closed`
    once the check has ended, 422 `invalid_answer` for an option that does not exist."""
    settings: Settings = request.app.state.settings
    await identity.require_confirmed_email(principal.uow, flags=settings.flags())
    passed, view = await quick_checks.answer(
        principal.uow,
        check_id,
        question_id=question_id,
        selected_index=body.selected_index,
        key=body.idempotency_key,
        sure=body.confidence == "sure",
        now=datetime.now(UTC),
    )
    return QuickCheckAnswerOut(passed=passed, check=_out(view))


@router.delete("/quick-checks/{check_id}", openapi_extra=effects("write") | csrf_header())
async def delete_quick_check(check_id: UUID, principal: CurrentSession) -> QuickCheckOut:
    """ "Skip check": end the check. Answers already graded stay; nothing else changes. Safe to
    repeat. 404 for an id that is not yours."""
    return _out(await quick_checks.drop(principal.uow, check_id, now=datetime.now(UTC)))
