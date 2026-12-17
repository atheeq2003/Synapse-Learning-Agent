"""`/v1/agent/runs`: start an agent run, watch it as server-sent events, and cancel it.

The route holds no rules: it starts the run in the caller's scope, hands the request text to
Redis, and sends the job after the transaction committed. The stream reads the run's Redis Stream
and falls back to a snapshot from the row. Every run is the caller's; another learner's run is a
404 on all three routes.
"""

from datetime import UTC, date, datetime
from typing import Annotated, Any, Final, Literal
from uuid import UUID

import structlog
from celery import Celery
from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from synapse.agents import service
from synapse.agents.core import run as rules
from synapse.agents.core.events import AgentStopped
from synapse.agents.core.plan import MAX_DAILY_MINUTES, MIN_DAILY_MINUTES
from synapse.agents.core.stops import StopReason
from synapse.agents.stream import RunStream, put_request
from synapse.errors import NotFoundError
from synapse.http import stream_slots
from synapse.http.client import SIGNED_IN_LIMIT, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from synapse.platform.jobs import AGENT_QUEUE, AGENT_RUN_TASK, send_async, trace_headers
from synapse.platform.settings import Settings
from synapse.platform.telemetry.errors import report_exception

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])
log = structlog.get_logger("synapse.http")

# The schema every `data:` line of the run stream follows; `build_app` adds it and the models.
EVENT_SCHEMA: Final = "AgentEvent"
RunStatus = Literal["queued", "running", "finished"]

STREAM_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    200: {
        "description": (
            "`text/event-stream`. Each event has `event: <type>`, a JSON `data:` line shaped like"
            " `AgentEvent`, and, when it came from the run's stream, an `id:` to resume from with"
            " `Last-Event-ID`. Lines starting with `:` are pings."
        ),
        "content": {
            "text/event-stream": {"schema": {"$ref": f"#/components/schemas/{EVENT_SCHEMA}"}}
        },
    }
}


class PlanRequest(BaseModel):
    """A planning run's deadline (the last day to plan for, counted from today) and daily time."""

    model_config = ConfigDict(extra="forbid")

    due_on: date = Field(description="The deadline. Today or later.")
    daily_minutes: int = Field(
        ge=MIN_DAILY_MINUTES, le=MAX_DAILY_MINUTES, description="Minutes a day to study."
    )


class RunRequest(BaseModel):
    """The learner's request and a key that makes a retry safe. The same key returns the run it
    made, and holds nothing new. `concept_id` is the concept the run is about (the tutor needs
    one); an unknown concept is 404. `plan` gives a planning run its deadline and daily time."""

    model_config = ConfigDict(extra="forbid")

    request: str = Field(min_length=1, max_length=rules.REQUEST_CHARS)
    idempotency_key: str = Field(
        min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$", description="A client-made key."
    )
    concept_id: UUID | None = Field(default=None, description="The concept the run is about.")
    plan: PlanRequest | None = Field(default=None, description="The deadline and daily time.")


class RunStarted(BaseModel):
    run_id: UUID
    status: RunStatus


class Allowance(BaseModel):
    """What the learner may still start today. `available` is false for a demo account and on an
    instance with agents off; the counts are then still shown, and nothing can start."""

    available: bool
    runs_left: int = Field(ge=0)
    max_runs: int = Field(ge=1)
    resets_at: datetime = Field(description="When today's count resets (UTC midnight).")


class RunState(BaseModel):
    run_id: UUID
    status: RunStatus
    route: list[str]
    stop_reason: str | None
    cancelled: bool
    plan_id: UUID | None = Field(default=None, description="The study plan the run stored.")


def _state(row: service.RunRow) -> RunState:
    return RunState(
        run_id=row.id,
        status=row.status,
        route=list(rules.route_from_text(row.route)),
        stop_reason=row.stop_reason,
        cancelled=row.cancelled,
        plan_id=row.plan_id,
    )


async def _dispatch(app: Celery, run_id: UUID, user_id: UUID, headers: dict[str, str]) -> None:
    """Send the run's message. A failure is logged and reported; the queued row then waits for its
    lease to run out, and the sweeper ends it (a run is not sent twice)."""
    try:
        await send_async(
            app,
            AGENT_RUN_TASK,
            run_id,
            queue=AGENT_QUEUE,
            traceparent=headers.get("traceparent"),
            request_id=headers.get("request_id"),
            with_ids=(user_id,),
        )
    except Exception as error:
        log.warning("agent_dispatch_failed", run_id=str(run_id), error=type(error).__name__)
        report_exception(error)


@router.post(
    "/agent/runs",
    status_code=202,
    openapi_extra=effects("write", "llm") | csrf_header(),
    response_model=RunStarted,
)
async def post_run(
    body: RunRequest,
    request: Request,
    background: BackgroundTasks,
    _limit: Annotated[Limit, Depends(rate_limited("agent_run", per_user=True))],
    principal: CurrentSession,
) -> RunStarted:
    """Start an agent run. It is charged to the learner's budget (its worst case is held, never
    more than what is left). 403 `demo_refused` for the demo account; 402 `budget_exceeded` when
    the month's budget is used up; 503 `breaker_open` when the instance's daily limit is reached;
    429 `agent_daily_limit` with the time it resets; 404 `not_found` when agents are off here."""
    settings: Settings = request.app.state.settings
    if not settings.flags().agents:
        raise NotFoundError
    budget_config = request.app.state.budget_config if settings.flags().budgets else None
    started = await service.start(
        principal.uow,
        key=body.idempotency_key,
        now=datetime.now(UTC),
        limits=request.app.state.agents_config,
        budget_config=budget_config,
        concept_id=body.concept_id,
        plan=None
        if body.plan is None
        else service.RunPlanInput(body.plan.due_on, body.plan.daily_minutes),
    )
    if started.created:
        await put_request(request.app.state.redis, started.run_id, body.request)
        background.add_task(
            _dispatch, request.app.state.celery, started.run_id, principal.user_id, trace_headers()
        )
    return RunStarted(run_id=started.run_id, status=started.status)


@router.get("/agent/allowance", openapi_extra=effects("read"), response_model=Allowance)
async def get_allowance(
    request: Request,
    _limit: Annotated[Limit, Depends(rate_limited("agent_stream", per_user=True))],
    principal: CurrentSession,
) -> Allowance:
    """Whether the learner can start agent runs here, and how many they have left today. The ask
    box reads it; a demo account or an instance with agents off is `available: false`."""
    settings: Settings = request.app.state.settings
    view = await service.allowance(
        principal.uow,
        now=datetime.now(UTC),
        limits=request.app.state.agents_config,
        agents_on=settings.flags().agents,
    )
    return Allowance(
        available=view.available,
        runs_left=view.runs_left,
        max_runs=view.max_runs,
        resets_at=view.resets_at,
    )


@router.get(
    "/agent/runs/{run_id}",
    openapi_extra=effects("read"),
    response_model=RunState,
)
async def get_run(
    run_id: UUID,
    _limit: Annotated[Limit, Depends(rate_limited("agent_stream", per_user=True))],
    principal: CurrentSession,
) -> RunState:
    """A run's status, route, stop reason and the plan it stored, for a page that opens after the
    run started. 404 `not_found` for a run that is not yours."""
    return _state(await service.state(principal.uow, run_id))


@router.get(
    "/agent/runs/{run_id}/stream",
    openapi_extra=effects("read"),
    response_class=StreamingResponse,
    responses=STREAM_RESPONSES,
)
async def get_run_stream(
    run_id: UUID,
    request: Request,
    _limit: Annotated[Limit, Depends(rate_limited("agent_stream", per_user=True))],
    principal: CurrentSession,
    last_event_id: Annotated[
        str | None, Header(alias="Last-Event-ID", description="Entry id to resume after.")
    ] = None,
) -> StreamingResponse:
    """Stream a run's steps, tool calls, answer and stop. Reconnect with `Last-Event-ID` to get
    only what came after it. After the stream has expired (an hour after the run ended) the
    stream is a snapshot from the run's row. 404 `not_found` for a run that is not yours."""
    streamer = request.app.state.agent_streamer
    plan = await streamer.open(principal.uow, run_id=run_id, last_event_id=last_event_id)
    slot = await stream_slots.take(request, principal)
    return StreamingResponse(
        stream_slots.held(request, slot, streamer.frames(plan, signed_in=principal.signed_in)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.post(
    "/agent/runs/{run_id}/cancel",
    openapi_extra=effects("write") | csrf_header(),
    response_model=RunState,
)
async def cancel_run(
    run_id: UUID,
    request: Request,
    _limit: Annotated[Limit, Depends(rate_limited("agent_cancel", per_user=True))],
    principal: CurrentSession,
) -> RunState:
    """Stop a run. A queued run ends now; a running one stops at its next step as `done` and
    cancelled. What it spent is kept and the rest of its hold is released. 404 `not_found` for a
    run that is not yours."""
    settings: Settings = request.app.state.settings
    budget_config = request.app.state.budget_config if settings.flags().budgets else None
    before = await service.state(principal.uow, run_id)
    row = await service.cancel(
        principal.uow, run_id, now=datetime.now(UTC), budget_config=budget_config
    )
    if before.status == service.QUEUED and row.status == service.FINISHED:
        # No worker ever took this run, so no job will announce its end: the route does.
        stream = RunStream(request.app.state.redis, run_id)
        await stream.emit(AgentStopped(stop_reason=StopReason.DONE, cancelled=True, steps=0))
        await stream.end()
    return _state(row)
