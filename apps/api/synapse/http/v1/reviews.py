"""The review session: `GET /v1/reviews` (the session now), `GET /v1/reviews/summary` (how many
are due, for the app rail and the empty state), and
`POST /v1/reviews/{concept_id}/questions/{question_id}/answer` (grade one review). The weak-
prerequisite refresh shown before a concept: `GET /v1/concepts/{id}/refresh-offer` (the
prerequisite to refresh, if any) and `GET /v1/concepts/{id}/refresh-review` (its one review).

The session serves checked questions only and calls no model. Grading may be unavailable (the
breaker is open, the monthly limit is used, or no model is configured); then only multiple-choice
questions are served and the response says when grading returns. The API decides every state and
due date; the web only shows them.
"""

from datetime import UTC, date, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints, model_validator

from synapse.budget import service as budget
from synapse.budget.config import BudgetConfig
from synapse.http.client import SIGNED_IN_LIMIT, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from synapse.identity import service as identity
from synapse.learning import refresh_config, reviews
from synapse.learning.core.grading import MAX_ANSWER_CHARS
from synapse.platform.jobs import trace_headers
from synapse.platform.settings import Settings

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])

State = Literal["unknown", "learning", "fading", "learned"]


class ReviewAnswerRequest(BaseModel):
    """Send `selected_index` for a multiple-choice question, `text` for a free-text one. The
    `idempotency_key` makes a retry safe: the same key returns the first result."""

    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=100)
    ]
    selected_index: int | None = Field(default=None, ge=0, le=5)
    text: Annotated[str, StringConstraints(max_length=MAX_ANSWER_CHARS * 2)] | None = None
    confidence: Literal["sure", "unsure"] | None = None

    @model_validator(mode="after")
    def _one_of(self) -> Self:
        if (self.selected_index is None) == (self.text is None):
            raise ValueError("send selected_index or text, not both")
        return self


class ReviewQuestion(BaseModel):
    """A question as the learner sees it: never the key or the rubric."""

    id: UUID
    level: Literal["recall", "apply", "transfer"]
    kind: Literal["mcq", "free_text"]
    stem: str
    options: list[str]


class ReviewItem(BaseModel):
    concept_id: UUID
    concept_name: str
    topic_name: str | None
    last_reviewed_days_ago: int
    start_state: State
    question: ReviewQuestion


class ReviewSessionOut(BaseModel):
    """`due_total` counts every due review; `items` are the ones this session covers, most overdue
    first, at most `cap`. `left_out` are due reviews with no question to serve now (they stay due).
    When `grading_available` is false only multiple-choice questions are served, and
    `grading_resets_on` is the day written answers come back (null when no model is configured)."""

    due_total: int
    items: list[ReviewItem]
    left_out: int
    cap: int
    grading_available: bool
    grading_resets_on: date | None
    next_due_at: datetime | None


class ReviewSummaryOut(BaseModel):
    due: int
    next_due_at: datetime | None


class ReviewAnswerOut(BaseModel):
    """`status`: `graded` (the card is rescheduled now), `pending` (the grade waits for the model;
    no evidence yet, the review stays due) or `failed`. `state` is the concept's state now."""

    answer_id: UUID
    status: Literal["graded", "pending", "failed"]
    passed: bool | None
    state: State


class RefreshOfferItem(BaseModel):
    concept_id: UUID
    name: str
    state: State


class RefreshOfferOut(BaseModel):
    """The weak prerequisite to refresh before this concept, or null. `state` is its state now
    (Fading, or below the mastery threshold). Only the learner's own prerequisites are named."""

    offer: RefreshOfferItem | None


class RefreshReviewOut(BaseModel):
    """The one review of the prerequisite for the refresh, or null when it is not due, is waiting
    for a grade, or has no question to serve. The grading fields follow the review session."""

    item: ReviewItem | None
    grading_available: bool
    grading_resets_on: date | None


async def _capacity(
    principal: CurrentSession, request: Request, settings: Settings, now: datetime
) -> reviews.Capacity:
    """Whether grading can run now: a model is configured, the instance breaker is closed, and the
    learner's monthly limit is not used up (budgets on). Budget rules live in `budget`."""
    if getattr(request.app.state, "gateway", None) is None:
        return reviews.Capacity(grading=False, resets_on=None)
    config: BudgetConfig | None = (
        request.app.state.budget_config if settings.flags().budgets else None
    )
    if config is None:
        return reviews.Capacity(grading=True, resets_on=None)
    found = await budget.llm_capacity(principal.uow, now=now, config=config)
    return reviews.Capacity(grading=found.available, resets_on=found.resets_on)


def _review_item(item: reviews.SessionItem) -> ReviewItem:
    return ReviewItem(
        concept_id=item.concept_id,
        concept_name=item.concept_name,
        topic_name=item.topic_name,
        last_reviewed_days_ago=item.days_since_review,
        start_state=item.start_state,
        question=ReviewQuestion(
            id=item.question.id,
            level=item.question.level,
            kind=item.question.kind,
            stem=item.question.stem,
            options=list(item.question.options),
        ),
    )


@router.get("/reviews", openapi_extra=effects("read"))
async def get_session(request: Request, principal: CurrentSession) -> ReviewSessionOut:
    """The review session now: the most overdue due reviews, each with one checked question.
    Nothing is written and no model is called."""
    settings: Settings = request.app.state.settings
    now = datetime.now(UTC)
    capacity = await _capacity(principal, request, settings, now)
    found = await reviews.session(principal.uow, now=now, capacity=capacity)
    return ReviewSessionOut(
        due_total=found.due_total,
        items=[_review_item(item) for item in found.items],
        left_out=found.left_out,
        cap=found.cap,
        grading_available=found.capacity.grading,
        grading_resets_on=found.capacity.resets_on,
        next_due_at=found.next_due_at,
    )


@router.get("/reviews/summary", openapi_extra=effects("read"))
async def get_summary(principal: CurrentSession) -> ReviewSummaryOut:
    """How many reviews are due now and when the next one falls due."""
    found = await reviews.summary(principal.uow, now=datetime.now(UTC))
    return ReviewSummaryOut(due=found.due, next_due_at=found.next_due_at)


@router.post(
    "/reviews/{concept_id}/questions/{question_id}/answer",
    openapi_extra=effects("write", "llm") | csrf_header(),
)
async def post_review_answer(
    concept_id: UUID,
    question_id: UUID,
    body: ReviewAnswerRequest,
    request: Request,
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("answers", per_user=True))],
) -> ReviewAnswerOut:
    """Grade one review of a concept that is due now. A repeated `idempotency_key` returns the
    first result. 403 `email_not_confirmed`; 404 for a concept or question that is not yours to
    review; 409 `review_not_due` when the concept is not due; 503 `grader_unavailable` for a
    free-text answer when no model is configured."""
    settings: Settings = request.app.state.settings
    await identity.require_confirmed_email(principal.uow, flags=settings.flags())
    headers = trace_headers()
    done = await reviews.answer(
        principal.uow,
        concept_id=concept_id,
        question_id=question_id,
        key=body.idempotency_key,
        selected_index=body.selected_index,
        text=body.text,
        sure=body.confidence == "sure",
        now=datetime.now(UTC),
        gateway=getattr(request.app.state, "gateway", None),
        traceparent=headers.get("traceparent"),
        request_id=headers.get("request_id"),
    )
    return ReviewAnswerOut(
        answer_id=done.answer_id,
        status=done.status,
        passed=done.passed,
        state=done.state,
    )


@router.get("/concepts/{concept_id}/refresh-offer", openapi_extra=effects("read"))
async def get_refresh_offer(
    concept_id: UUID, request: Request, principal: CurrentSession
) -> RefreshOfferOut:
    """The weak prerequisite to offer before this concept: a direct prerequisite that the learner
    Learned and that is now Fading or below the mastery threshold, and that has a review due now.
    Null when there is none. Nothing is written. 404 when the concept is not there."""
    settings: Settings = request.app.state.settings
    now = datetime.now(UTC)
    capacity = await _capacity(principal, request, settings, now)
    found = await reviews.refresh_offer(
        principal.uow,
        concept_id,
        now=now,
        capacity=capacity,
        threshold=refresh_config.get().threshold,
    )
    if found is None:
        return RefreshOfferOut(offer=None)
    return RefreshOfferOut(
        offer=RefreshOfferItem(
            concept_id=found.concept_id, name=found.concept_name, state=found.state
        )
    )


@router.get("/concepts/{concept_id}/refresh-review", openapi_extra=effects("read"))
async def get_refresh_review(
    concept_id: UUID, request: Request, principal: CurrentSession
) -> RefreshReviewOut:
    """The one review of this prerequisite for a refresh, with its question. Answer it through
    `POST /v1/reviews/{concept_id}/questions/{question_id}/answer`, which records the evidence on
    this concept. Null when the review is not due or cannot be served. 404 when the concept is not
    there."""
    settings: Settings = request.app.state.settings
    now = datetime.now(UTC)
    capacity = await _capacity(principal, request, settings, now)
    found = await reviews.refresh_item(principal.uow, concept_id, now=now, capacity=capacity)
    return RefreshReviewOut(
        item=None if found is None else _review_item(found),
        grading_available=capacity.grading,
        grading_resets_on=capacity.resets_on,
    )
