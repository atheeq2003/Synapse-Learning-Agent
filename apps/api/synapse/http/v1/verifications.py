"""`POST /v1/concepts/{id}/know`, `POST /v1/concepts/{id}/dont-know` and the verification that
follows "I know this" (`GET` / `DELETE /v1/verifications/{id}`).

"I know this" records a self-report (the state does not change) and starts a 2-question
verification; the answers go through `POST /v1/questions/{id}/answers`. "I don't know this" makes
the concept Unknown at once. The API decides every state; the web only shows it.
"""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

import structlog
from celery import Celery
from fastapi import APIRouter, BackgroundTasks, Depends, Request
from pydantic import BaseModel, StringConstraints

from synapse.http.client import SIGNED_IN_LIMIT, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from synapse.identity import service as identity
from synapse.learning import verifications
from synapse.platform.jobs import DEFAULT_QUEUE, QUESTION_FILL_TASK, send_async, trace_headers
from synapse.platform.settings import Settings
from synapse.platform.telemetry.errors import report_exception

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])
log = structlog.get_logger("synapse.http")


class SelfReportRequest(BaseModel):
    """The `idempotency_key` makes a retry safe: the same key returns the first result."""

    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=100)
    ]


class VerificationQuestion(BaseModel):
    """A question as the learner sees it: never the key or the rubric."""

    id: UUID
    level: Literal["recall", "apply", "transfer"]
    kind: Literal["mcq", "free_text"]
    stem: str
    options: list[str]
    answered: bool


class VerificationOut(BaseModel):
    """`status`: `preparing` (questions are being made; poll `GET`), `verifying`, `done` or
    `dropped`. `chip` is the words for the concept's chip ("Preparing questions", "Verifying"),
    or null. `questions` holds the two asked questions once there are any."""

    id: UUID
    concept_id: UUID
    status: Literal["preparing", "verifying", "done", "dropped"]
    chip: str | None
    questions: list[VerificationQuestion]


class DontKnowOut(BaseModel):
    concept_id: UUID
    state: Literal["unknown", "learning", "fading", "learned"]


def _out(view: verifications.View) -> VerificationOut:
    return VerificationOut(
        id=view.id,
        concept_id=view.concept_id,
        status=view.status,
        chip=view.chip,
        questions=[
            VerificationQuestion(
                id=i.question.id,
                level=i.question.level,
                kind=i.question.kind,
                stem=i.question.stem,
                options=list(i.question.options),
                answered=i.answered,
            )
            for i in view.items
        ],
    )


async def _dispatch(app: Celery, fill_id: UUID, headers: dict[str, str]) -> None:
    """Send the fill's message after the transaction committed. A failure is logged and
    reported; the fill row stays `running` until the sweeper fails it."""
    try:
        await send_async(
            app,
            QUESTION_FILL_TASK,
            fill_id,
            queue=DEFAULT_QUEUE,
            traceparent=headers.get("traceparent"),
            request_id=headers.get("request_id"),
        )
    except Exception as error:
        log.warning(
            "question_fill_dispatch_failed", fill_id=str(fill_id), error=type(error).__name__
        )
        report_exception(error)


def _llm_available(request: Request) -> bool:
    return getattr(request.app.state, "gateway", None) is not None


@router.post("/concepts/{concept_id}/know", openapi_extra=effects("write") | csrf_header())
async def post_know(
    concept_id: UUID,
    body: SelfReportRequest,
    request: Request,
    background: BackgroundTasks,
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("answers", per_user=True))],
) -> VerificationOut:
    """ "I know this": record the self-report and start a verification. The state does not change
    until the answers are graded. 403 `email_not_confirmed`, 404 for a concept that does not
    exist."""
    settings: Settings = request.app.state.settings
    await identity.require_confirmed_email(principal.uow, flags=settings.flags())
    headers = trace_headers()
    view = await verifications.know(
        principal.uow,
        concept_id=concept_id,
        key=body.idempotency_key,
        llm_available=_llm_available(request),
        now=datetime.now(UTC),
        traceparent=headers.get("traceparent"),
        request_id=headers.get("request_id"),
    )
    if view.fill_id is not None:
        background.add_task(_dispatch, request.app.state.celery, view.fill_id, headers)
    return _out(view)


@router.post("/concepts/{concept_id}/dont-know", openapi_extra=effects("write") | csrf_header())
async def post_dont_know(
    concept_id: UUID,
    body: SelfReportRequest,
    request: Request,
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("answers", per_user=True))],
) -> DontKnowOut:
    """ "I don't know this": the concept is Unknown again at once and goes back on the path; any
    verification of it ends. 403 `email_not_confirmed`, 404 for a concept that does not exist."""
    settings: Settings = request.app.state.settings
    await identity.require_confirmed_email(principal.uow, flags=settings.flags())
    done = await verifications.dont_know(
        principal.uow,
        concept_id=concept_id,
        key=body.idempotency_key,
        now=datetime.now(UTC),
    )
    return DontKnowOut(concept_id=done.concept_id, state=done.state)


@router.get("/verifications/{verification_id}", openapi_extra=effects("read", "write"))
async def get_verification(
    verification_id: UUID,
    request: Request,
    background: BackgroundTasks,
    principal: CurrentSession,
) -> VerificationOut:
    """The verification now. Polling a `preparing` one looks for questions again; an idle one is
    dropped; one whose questions are all answered becomes `done`. 404 for an id that is not
    yours."""
    headers = trace_headers()
    view = await verifications.read(
        principal.uow,
        verification_id,
        llm_available=_llm_available(request),
        now=datetime.now(UTC),
        traceparent=headers.get("traceparent"),
        request_id=headers.get("request_id"),
    )
    if view.fill_id is not None:
        background.add_task(_dispatch, request.app.state.celery, view.fill_id, headers)
    return _out(view)


@router.delete("/verifications/{verification_id}", openapi_extra=effects("write") | csrf_header())
async def delete_verification(verification_id: UUID, principal: CurrentSession) -> VerificationOut:
    """ "Skip check": drop the verification. No state changes. Safe to repeat. 404 for an id that
    is not yours."""
    return _out(await verifications.drop(principal.uow, verification_id, now=datetime.now(UTC)))
