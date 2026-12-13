"""`POST /v1/concepts/{id}/explain-back` ("Explain it back"): the learner explains a concept in
their own words and gets a checklist of the concept's key points. The grader's result is checked by
code; the response carries no score, and the state is what the API now stores (the chip reads it).
"""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints

from synapse.http.client import SIGNED_IN_LIMIT, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from synapse.identity import service as identity
from synapse.learning import explain_backs
from synapse.learning.core.grading import MAX_ANSWER_CHARS
from synapse.platform.settings import Settings

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])
State = Literal["unknown", "learning", "fading", "learned"]


class ExplainBackRequest(BaseModel):
    """The `idempotency_key` makes a retry safe: the same key returns the first result."""

    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=100)
    ]
    text: str = Field(
        max_length=MAX_ANSWER_CHARS,
        description="The explanation in the learner's own words. One word or less is refused.",
    )


class ExplainBackPoint(BaseModel):
    key_point_id: str
    text: str
    result: Literal["covered", "missed", "misconception"]
    misconception_id: str | None


class ExplainBackOut(BaseModel):
    """`points`: one per key point, in rubric order. `start_state` and `state` are the concept's
    state before and after this explanation was recorded; `changed` says whether they differ."""

    id: UUID
    concept_id: UUID
    points: list[ExplainBackPoint]
    start_state: State
    state: State
    changed: bool


@router.post(
    "/concepts/{concept_id}/explain-back", openapi_extra=effects("write", "llm") | csrf_header()
)
async def post_explain_back(
    concept_id: UUID,
    body: ExplainBackRequest,
    request: Request,
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("answers", per_user=True))],
) -> ExplainBackOut:
    """Grade an explanation of a concept. 403 `email_not_confirmed`, 404 for a concept that does not
    exist, 422 `invalid_answer` for an empty or one-word explanation (no model call), 409
    `explain_back_unavailable` when the concept has no key points yet, 503 `grader_unavailable`
    when grading cannot run (nothing is recorded)."""
    settings: Settings = request.app.state.settings
    await identity.require_confirmed_email(principal.uow, flags=settings.flags())
    view = await explain_backs.explain(
        principal.uow,
        request.app.state.gateway,
        concept_id,
        text=body.text,
        key=body.idempotency_key,
        now=datetime.now(UTC),
    )
    return ExplainBackOut(
        id=view.id,
        concept_id=view.concept_id,
        points=[
            ExplainBackPoint(
                key_point_id=p.key_point_id,
                text=p.text,
                result=p.result,
                misconception_id=p.misconception_id,
            )
            for p in view.points
        ],
        start_state=view.start_state,
        state=view.state,
        changed=view.changed,
    )
