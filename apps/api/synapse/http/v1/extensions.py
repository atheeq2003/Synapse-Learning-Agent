"""`POST /v1/topics/{topic_id}/extensions` and its progress stream: "More depth".

The request body carries a concept id and a depth, and nothing else. The topic in the path is the
learner's own map; the concept must be on it (404 otherwise).
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

import structlog
from celery import Celery
from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from synapse.graph import extensions
from synapse.graph.core.extend import MAX_EXTEND_DEPTH
from synapse.graph.extendstream import ExtensionStreamer
from synapse.http import stream_slots
from synapse.http.client import SIGNED_IN_LIMIT, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from synapse.http.v1.map_stream import STREAM_RESPONSES, received
from synapse.platform.jobs import MAP_EXTEND_TASK, MAP_QUEUE, send_async, trace_headers
from synapse.platform.settings import Settings
from synapse.platform.telemetry.errors import report_exception

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])
log = structlog.get_logger("synapse.http")


class ExtensionRequest(BaseModel):
    """The only two things a "More depth" request carries. No free text: the concept is named by
    its id and the levels by a number."""

    model_config = ConfigDict(extra="forbid")

    concept_id: UUID
    depth: int = Field(ge=1, le=MAX_EXTEND_DEPTH, description="Levels to add below the concept.")


class ExtensionStarted(BaseModel):
    """`status` `running`: the children stream from `.../extensions/{extension_id}/stream`.
    `done`: the concept was already extended; reload the map to see its children."""

    extension_id: UUID
    status: Literal["running", "done"]


async def _dispatch(
    app: Celery, extension_id: UUID, user_id: UUID, headers: dict[str, str]
) -> None:
    """Send the extension's message. A failure is logged and reported: the row stays `running`
    until its lease runs out, and then a new request can start it again."""
    try:
        await send_async(
            app,
            MAP_EXTEND_TASK,
            extension_id,
            queue=MAP_QUEUE,
            traceparent=headers.get("traceparent"),
            request_id=headers.get("request_id"),
            with_ids=(user_id,),
        )
    except Exception as error:
        log.warning(
            "extension_dispatch_failed", extension_id=str(extension_id), error=type(error).__name__
        )
        report_exception(error)


@router.post(
    "/topics/{topic_id}/extensions",
    status_code=202,
    openapi_extra=effects("write", "llm") | csrf_header(),
    response_model=ExtensionStarted,
)
async def post_extension(
    topic_id: UUID,
    body: ExtensionRequest,
    request: Request,
    background: BackgroundTasks,
    _limit: Annotated[Limit, Depends(rate_limited("extensions", per_user=True))],
    principal: CurrentSession,
) -> ExtensionStarted:
    """Ask for more depth below a concept on the caller's map. Charged to the learner's budget
    (or to their own key). 404 `not_found` for a topic or concept that is not theirs or not on
    the map; 409 `map_not_ready` while the base map is still building; 422
    `invalid_extension_depth` for more levels than the instance allows."""
    settings: Settings = request.app.state.settings
    headers = trace_headers()
    now = datetime.now(UTC)
    started = await extensions.request(
        principal.uow,
        topic_id=topic_id,
        concept_id=body.concept_id,
        depth=body.depth,
        max_depth=settings.map_extend_max_depth,
        now=now,
        lease_until=now + timedelta(seconds=settings.map_build_timeout_seconds),
        budget_config=request.app.state.budget_config if settings.flags().budgets else None,
    )
    if started.started:
        background.add_task(
            _dispatch, request.app.state.celery, started.extension_id, principal.user_id, headers
        )
    return ExtensionStarted(extension_id=started.extension_id, status=started.status)


@router.get(
    "/topics/{topic_id}/extensions/{extension_id}/stream",
    openapi_extra=effects("read"),
    response_class=StreamingResponse,
    responses=STREAM_RESPONSES,
)
async def get_extension_stream(
    topic_id: UUID,
    extension_id: UUID,
    request: Request,
    started: Annotated[float, Depends(received)],
    principal: CurrentSession,
    last_event_id: Annotated[
        str | None, Header(alias="Last-Event-ID", description="Entry id to resume after.")
    ] = None,
) -> StreamingResponse:
    """The children of one extension as they are accepted, then `map.done` (reload the map) or
    `map.failed`. 404 `not_found` for an extension that is not the caller's or not on this topic's
    map."""
    streamer: ExtensionStreamer = request.app.state.extension_streamer
    plan = await streamer.open(
        principal.uow, topic_id=topic_id, extension_id=extension_id, last_event_id=last_event_id
    )
    slot = await stream_slots.take(request, principal)
    return StreamingResponse(
        stream_slots.held(
            request, slot, streamer.frames(plan, started=started, signed_in=principal.signed_in)
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
