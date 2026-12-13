"""`POST /v1/topics` and `POST /v1/topics/{topic_id}/sense`: type a topic, pick its meaning."""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

import structlog
from celery import Celery
from fastapi import APIRouter, BackgroundTasks, Depends, Request
from pydantic import BaseModel, Field, StringConstraints

from synapse.graph import service, topiclist
from synapse.graph.core.policy import MAX_TOPIC_CHARS
from synapse.graph.core.senses import MAX_SENSES
from synapse.graph.errors import TopicUnavailableError
from synapse.graph.service import ConceptWriter
from synapse.http.client import SIGNED_IN_LIMIT, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, Principal, csrf_header
from synapse.identity import service as identity
from synapse.platform.jobs import MAP_BUILD_TASK, MAP_QUEUE, send_async, trace_headers
from synapse.platform.llm.gateway import LlmGateway
from synapse.platform.settings import Settings
from synapse.platform.telemetry.errors import report_exception

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])
log = structlog.get_logger("synapse.http")


class TopicRequest(BaseModel):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TOPIC_CHARS)
    ]


class SenseChoice(BaseModel):
    index: int = Field(
        ge=0, le=MAX_SENSES - 1, description="Position in the senses the response offered."
    )


class SenseOption(BaseModel):
    index: int
    name: str
    description: str


class TopicResolved(BaseModel):
    """`resolved`: `concept_id` and `name` are set, and `map_status` says what happened to the
    map: `cached` (it exists), `started` (a build was queued) or `attached` (one is running).
    `needs_sense`: pick one of `senses`. Read the map from `/topics/{topic_id}/map/stream`."""

    topic_id: UUID
    status: Literal["resolved", "needs_sense"]
    concept_id: UUID | None
    name: str | None
    senses: list[SenseOption]
    map_status: Literal["cached", "started", "attached"] | None = None


class CalibrationRequest(BaseModel):
    """`answers` maps a question (`goal`, `background`, `depth`) to an option id or `other`. Send
    2 or 3 answers, or none to skip."""

    answers: dict[str, str] = Field(default_factory=dict, max_length=3)


class CalibrationSaved(BaseModel):
    topic_id: UUID
    shown_depth: int = Field(ge=1, description="How many levels of the map to show.")
    skipped: bool


class StateCountsOut(BaseModel):
    """Concepts on the topic's map by state, in the order the progress bar shows them. They
    add up to `total`."""

    learned: int
    fading: int
    learning: int
    unknown: int
    total: int


class TopicListItem(BaseModel):
    """`topic_id` opens the map (`/topics/{topic_id}/map/stream`). `map_ready` is false while
    the map is still being built, and the counts are then zero."""

    topic_id: UUID
    concept_id: UUID
    name: str
    created_at: datetime
    map_ready: bool
    counts: StateCountsOut


class TopicList(BaseModel):
    items: list[TopicListItem]


def _body(
    found: service.TopicResolution,
    map_status: Literal["cached", "started", "attached"] | None = None,
) -> TopicResolved:
    return TopicResolved(
        topic_id=found.topic_id,
        status="resolved" if found.concept_id is not None else "needs_sense",
        concept_id=found.concept_id,
        name=found.name,
        senses=[
            SenseOption(index=i, name=s.name, description=s.description)
            for i, s in enumerate(found.senses)
        ],
        map_status=map_status,
    )


async def _start_map(
    request: Request,
    principal: Principal,
    background: BackgroundTasks,
    found: service.TopicResolution,
) -> TopicResolved:
    """Ask for the resolved topic's map. A build this call starts is queued once the user's
    transaction has committed (a background task runs after it)."""
    if found.concept_id is None:
        return _body(found)
    settings: Settings = request.app.state.settings
    headers = trace_headers()
    asked = await service.request_map_build(
        principal.uow,
        concept_id=found.concept_id,
        now=datetime.now(UTC),
        budget_config=request.app.state.budget_config if settings.flags().budgets else None,
        traceparent=headers.get("traceparent"),
        request_id=headers.get("request_id"),
    )
    if asked.status == "started" and asked.build_id is not None:
        background.add_task(_dispatch, request.app.state.celery, asked.build_id, headers)
    return _body(found, asked.status)


async def _dispatch(app: Celery, build_id: UUID, headers: dict[str, str]) -> None:
    """Send the build's message. A failure is logged and reported: the row stays `running` until
    the sweeper fails it, and only then can a new POST start another build."""
    try:
        await send_async(
            app,
            MAP_BUILD_TASK,
            build_id,
            queue=MAP_QUEUE,
            traceparent=headers.get("traceparent"),
            request_id=headers.get("request_id"),
        )
    except Exception as error:
        log.warning("map_build_dispatch_failed", build_id=str(build_id), error=type(error).__name__)
        report_exception(error)


def _parts(request: Request) -> tuple[ConceptWriter, LlmGateway]:
    concepts = getattr(request.app.state, "concepts", None)
    gateway = getattr(request.app.state, "gateway", None)
    if concepts is None or gateway is None:
        raise TopicUnavailableError
    return concepts, gateway


@router.get("/topics", openapi_extra=effects("read"))
async def get_topics(principal: CurrentSession) -> TopicList:
    """The topics the signed-in learner started, newest first (at most 100), each with its
    concepts counted by state. States and counts are computed by the server from the learner's
    evidence; the same concept has the same state on every topic that holds it."""
    found = await topiclist.topic_progress(principal.uow, now=datetime.now(UTC))
    return TopicList(
        items=[
            TopicListItem(
                topic_id=t.topic_id,
                concept_id=t.concept_id,
                name=t.name,
                created_at=t.created_at,
                map_ready=t.map_ready,
                counts=StateCountsOut(
                    learned=t.counts.learned,
                    fading=t.counts.fading,
                    learning=t.counts.learning,
                    unknown=t.counts.unknown,
                    total=t.counts.total,
                ),
            )
            for t in found
        ]
    )


@router.post("/topics", openapi_extra=effects("write", "llm") | csrf_header())
async def post_topic(
    body: TopicRequest,
    request: Request,
    background: BackgroundTasks,
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("topics", per_user=True))],
) -> TopicResolved:
    """Resolve a typed topic to a canonical concept, or list 2 to 4 meanings to choose from.

    A resolved topic without a map also starts its build (`map_status`). 422 `topic_refused`
    when the content policy says no (nothing is stored); 403 `email_not_confirmed`; 503
    `topic_unavailable` when the check cannot run; 429 `map_allowance_exceeded` and 503
    `breaker_open` when no new map may start (the topic is not stored).
    """
    settings: Settings = request.app.state.settings
    await identity.require_confirmed_email(principal.uow, flags=settings.flags())
    concepts, gateway = _parts(request)
    found = await service.resolve_topic(
        principal.uow, text=body.text, gateway=gateway, concepts=concepts, now=datetime.now(UTC)
    )
    return await _start_map(request, principal, background, found)


@router.post("/topics/{topic_id}/sense", openapi_extra=effects("write", "llm") | csrf_header())
async def post_topic_sense(
    topic_id: UUID,
    body: SenseChoice,
    request: Request,
    background: BackgroundTasks,
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("topics", per_user=True))],
) -> TopicResolved:
    """Pick one of the meanings a topic offered. 403 `email_not_confirmed`, 404 for a topic that
    is not yours, 409 `topic_already_resolved` when it already has a meaning, 422 `invalid_sense`
    for a bad index."""
    settings: Settings = request.app.state.settings
    await identity.require_confirmed_email(principal.uow, flags=settings.flags())
    concepts, _ = _parts(request)
    found = await service.choose_sense(
        principal.uow, topic_id=topic_id, index=body.index, concepts=concepts
    )
    return await _start_map(request, principal, background, found)


@router.post("/topics/{topic_id}/map/retry", openapi_extra=effects("write", "llm") | csrf_header())
async def post_topic_map_retry(
    topic_id: UUID,
    request: Request,
    background: BackgroundTasks,
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("topics", per_user=True))],
) -> TopicResolved:
    """Ask again for the map of a resolved topic after `map.failed`. `map_status` says what
    happened: `started` (a new build is queued), `attached` (one is already running) or `cached`.
    404 for a topic that is not yours, 409 `topic_not_resolved`, 429 `map_allowance_exceeded` and
    503 `breaker_open` as for a new topic."""
    settings: Settings = request.app.state.settings
    await identity.require_confirmed_email(principal.uow, flags=settings.flags())
    found = await service.topic_for_retry(principal.uow, topic_id=topic_id)
    return await _start_map(request, principal, background, found)


@router.put("/topics/{topic_id}/calibration", openapi_extra=effects("write") | csrf_header())
async def put_topic_calibration(
    topic_id: UUID,
    body: CalibrationRequest,
    request: Request,
    principal: CurrentSession,
) -> CalibrationSaved:
    """Save the answers to the calibration questions, or skip with no answers. The server turns
    them into the depth to show (the default depth on skip); the base map never changes. Saving
    again replaces the earlier answers. 404 for a topic that is not yours, 409
    `topic_not_resolved` while it waits for a meaning, 422 `invalid_calibration`."""
    settings: Settings = request.app.state.settings
    depth = await service.save_calibration(
        principal.uow, topic_id=topic_id, answers=body.answers, max_depth=settings.map_max_depth
    )
    return CalibrationSaved(topic_id=topic_id, shown_depth=depth, skipped=not body.answers)
