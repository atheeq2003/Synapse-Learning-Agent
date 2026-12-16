"""The tutor: `POST /v1/concepts/{id}/thread`, `GET /v1/threads/{id}` and the streamed
`POST /v1/threads/{id}/messages`.

Opening a concept's thread resumes the learner's thread or creates it. Sending a message stores it
and an assistant message in one short transaction, then streams the reply as server-sent events
with no transaction open; the text is stored when the stream ends. The model writes the words of a
reply only: what the learner knows is decided elsewhere, from evidence.
"""

import time
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal, Self
from uuid import UUID

import structlog
from celery import Celery
from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator
from starlette.types import Receive, Scope, Send

from synapse.http.client import SIGNED_IN_LIMIT, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.problems import problem_handler
from synapse.http.session import CurrentSession, csrf_header
from synapse.identity import service as identity
from synapse.platform.db import Database
from synapse.platform.jobs import DEFAULT_QUEUE, RELATE_PLAN_TASK, send_async, trace_headers
from synapse.platform.llm.gateway import LlmGateway
from synapse.platform.settings import Settings
from synapse.platform.telemetry.errors import report_exception
from synapse.tutor import service
from synapse.tutor.core.analogy import ID_PATTERN
from synapse.tutor.core.history import MAX_LEARNER_CHARS
from synapse.tutor.stream import REFUSALS, ReplyStream

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])
log = structlog.get_logger("synapse.http")

# The schema every `data:` line of a reply stream follows; `build_app` adds it and the models.
EVENT_SCHEMA: Final = "TutorStreamEvent"

STREAM_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    200: {
        "description": (
            "`text/event-stream`: `msg.start`, then `msg.delta` events, then `msg.done` or"
            " `msg.error`. Each has `event: <type>` and a JSON `data:` line shaped like"
            " `TutorStreamEvent`. Wait for `msg.done` or `msg.error` before sending again."
        ),
        "content": {
            "text/event-stream": {"schema": {"$ref": f"#/components/schemas/{EVENT_SCHEMA}"}}
        },
    }
}


class SendMessageRequest(BaseModel):
    """Either `content` (a new message) or `retry_message_id` (the failed reply to continue)."""

    content: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_LEARNER_CHARS),
        ]
        | None
    ) = None
    retry_message_id: UUID | None = None

    @field_validator("content")
    @classmethod
    def _no_nul(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("content cannot hold a NUL character")
        return value

    @model_validator(mode="after")
    def _one_of(self) -> Self:
        if (self.content is None) == (self.retry_message_id is None):
            raise ValueError("send either content or retry_message_id")
        return self


class RelateOut(BaseModel):
    """A reply's relate callout: the familiar concept it builds on, and the message it was learned
    in (one of the caller's own). `topic_*` name a topic of the caller's that holds the concept, if
    any, so the panel can say when it is another topic."""

    concept_id: UUID
    concept_name: str
    message_id: UUID
    topic_id: UUID | None
    topic_name: str | None


class QuestionOut(BaseModel):
    """A checked multiple-choice question a reply asks. Answer it at `POST /questions/{id}/answers`
    with `selected_index`; the key is never sent."""

    id: UUID
    level: Literal["recall", "apply", "transfer"]
    stem: str
    options: list[str]


class MessageOut(BaseModel):
    """`failed` replies keep the text that arrived; `error_code` says why they stopped."""

    id: UUID
    role: Literal["user", "assistant"]
    content: str
    status: Literal["complete", "streaming", "failed"]
    error_code: str | None
    created_at: datetime
    relate: RelateOut | None = None
    question: QuestionOut | None = None


class ThreadOut(BaseModel):
    id: UUID
    concept_id: UUID
    messages: list[MessageOut]


def _out(view: service.ThreadView) -> ThreadOut:
    return ThreadOut(
        id=view.id,
        concept_id=view.concept_id,
        messages=[
            MessageOut(
                id=m.id,
                role=m.role,
                content=m.content,
                status=m.status,
                error_code=m.error_code,
                created_at=m.created_at,
                relate=None
                if m.relate is None
                else RelateOut(
                    concept_id=m.relate.concept_id,
                    concept_name=m.relate.concept_name,
                    message_id=m.relate.message_id,
                    topic_id=m.relate.topic_id,
                    topic_name=m.relate.topic_name,
                ),
                question=None
                if m.question is None
                else QuestionOut(
                    id=m.question.id,
                    level=m.question.level,
                    stem=m.question.stem,
                    options=list(m.question.options),
                ),
            )
            for m in view.messages
        ],
    )


class RatingRequest(BaseModel):
    """Rate a finished tutor message, or one analogy block in it (`block_id`). The
    `idempotency_key` makes a retry safe: the same key returns the first rating. To change a
    rating, send the other value with a new key; the newest rating counts."""

    rating: Literal["helpful", "not_helpful"]
    block_id: Annotated[str, StringConstraints(pattern=f"^{ID_PATTERN}$")] | None = None
    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=100)
    ] = Field(description="A new random value per click.")


class RelateFeedbackRequest(BaseModel):
    """Call a reply's relate callout not helpful. The `idempotency_key` makes a retry safe."""

    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=100)
    ] = Field(description="A new random value per click.")


class RatingOut(BaseModel):
    rating: Literal["helpful", "not_helpful"]
    block_id: str | None


def received() -> float:
    """When the API got the request (a dependency, so it runs before authentication)."""
    return time.perf_counter()


class ReplyResponse(StreamingResponse):
    """Starts the model call before the first byte, so a budget or breaker refusal is a normal
    problem response (and the learner's message is kept, with the reply marked failed)."""

    def __init__(self, stream: ReplyStream) -> None:
        super().__init__(
            stream.frames(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )
        self._stream = stream

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            try:
                await self._stream.prime()
            except REFUSALS as refusal:
                request = Request(scope, receive)
                await (await problem_handler(request, refusal))(scope, receive, send)
                return
            await super().__call__(scope, receive, send)
        finally:
            # A client that left before `frames` started never runs its `finally`.
            await self._stream.abort()


async def _dispatch_relate(app: Celery, plan_id: UUID, headers: dict[str, str]) -> None:
    """Send the relate plan's message after the transaction committed. A failure is logged; the
    plan row stays queued and is not run until it is sent again."""
    try:
        await send_async(
            app,
            RELATE_PLAN_TASK,
            plan_id,
            queue=DEFAULT_QUEUE,
            traceparent=headers.get("traceparent"),
            request_id=headers.get("request_id"),
        )
    except Exception as error:
        log.warning("relate_plan_dispatch_failed", error_type=type(error).__name__)
        report_exception(error)


@router.post("/concepts/{concept_id}/thread", openapi_extra=effects("write") | csrf_header())
async def open_thread(
    concept_id: UUID, request: Request, background: BackgroundTasks, principal: CurrentSession
) -> ThreadOut:
    """The learner's thread on this concept: the same one every time, created on first use, with
    its messages. Opening it also queues the concept's relate plan when the learner has enough
    Learned concepts; the plan is computed in the background. 404 for a concept that does not
    exist."""
    now = datetime.now(UTC)
    view = await service.open_thread(principal.uow, concept_id, now=now)
    headers = trace_headers()
    plan_id = await service.request_relate_plan(
        principal.uow,
        concept_id,
        now=now,
        traceparent=headers.get("traceparent"),
        request_id=headers.get("request_id"),
    )
    if plan_id is not None:
        background.add_task(_dispatch_relate, request.app.state.celery, plan_id, headers)
    return _out(view)


@router.get("/concepts/{concept_id}/thread", openapi_extra=effects("read"))
async def get_concept_thread(concept_id: UUID, principal: CurrentSession) -> ThreadOut:
    """The learner's thread on this concept, if it has one, with its messages. Nothing is
    created: 404 when there is none yet (open it with the POST, which a visitor cannot use)."""
    return _out(await service.existing_thread(principal.uow, concept_id))


@router.get("/threads/{thread_id}", openapi_extra=effects("read"))
async def get_thread(thread_id: UUID, principal: CurrentSession) -> ThreadOut:
    """The thread and its messages. 404 for an id that is not yours."""
    return _out(await service.read_thread(principal.uow, thread_id))


@router.post(
    "/threads/{thread_id}/messages",
    openapi_extra=effects("write", "llm") | csrf_header(),
    response_class=StreamingResponse,
    responses=STREAM_RESPONSES,
)
async def post_message(
    thread_id: UUID,
    body: SendMessageRequest,
    request: Request,
    started: Annotated[float, Depends(received)],
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("tutor", per_user=True))],
) -> StreamingResponse:
    """Send a message and stream the tutor's reply.

    To retry a reply that ended in `msg.error` (or was failed by the sweeper), send
    `retry_message_id`: the same assistant message id is used again and its text starts over.
    403 `email_not_confirmed`; 404 for a thread that is not yours; 409 `stream_in_progress` while
    the last reply is still streaming, or `retry_not_possible`; 402 `budget_exceeded` or 503
    `breaker_open` before any model call (the message is kept, the reply is marked failed).
    """
    settings: Settings = request.app.state.settings
    await identity.require_confirmed_email(principal.uow, flags=settings.flags())
    reply = await service.begin_reply(
        principal.uow,
        thread_id,
        content=body.content,
        retry_message_id=body.retry_message_id,
        now=datetime.now(UTC),
    )
    database: Database = request.app.state.database
    gateway: LlmGateway = request.app.state.gateway
    return ReplyResponse(
        ReplyStream(
            database,
            gateway,
            principal.user_id,
            reply,
            started=started,
            signed_in=principal.signed_in,
        )
    )


@router.post("/messages/{message_id}/rating", openapi_extra=effects("write") | csrf_header())
async def rate_message(
    message_id: UUID,
    body: RatingRequest,
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("ratings", per_user=True))],
) -> RatingOut:
    """Say whether a tutor reply, or one analogy in it, helped. An analogy rated not helpful is
    left out of the tutor's later prompts for you. 404 for a message that is not your tutor
    reply; 409 `message_not_finished` while it still streams or if it failed; 422
    `unknown_block` for an analogy id the message does not hold."""
    stored = await service.rate_message(
        principal.uow,
        message_id,
        helpful=body.rating == "helpful",
        block_id=body.block_id,
        key=body.idempotency_key,
        now=datetime.now(UTC),
    )
    return RatingOut(
        rating="helpful" if stored.helpful else "not_helpful", block_id=stored.block_id
    )


@router.post(
    "/messages/{message_id}/relate-feedback",
    status_code=204,
    response_class=Response,
    openapi_extra=effects("write") | csrf_header(),
)
async def rate_relate(
    message_id: UUID,
    body: RelateFeedbackRequest,
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("ratings", per_user=True))],
) -> Response:
    """Call a reply's relate callout not helpful: that familiar concept is not used again for this
    concept. 404 for a message that is not your tutor reply or has no callout; 409
    `message_not_finished` while it still streams or if it failed."""
    await service.rate_relate(
        principal.uow, message_id, key=body.idempotency_key, now=datetime.now(UTC)
    )
    return Response(status_code=204)
