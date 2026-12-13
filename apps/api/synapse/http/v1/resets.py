"""Delete memory: `POST /v1/memory/reset` asks to wipe the signed-in learner's learning memory and
keep the account; `GET /v1/memory/reset/{reset_id}` reports how far it got."""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

import structlog
from celery import Celery
from fastapi import APIRouter, BackgroundTasks, Depends, Path, Request
from pydantic import BaseModel, Field, StringConstraints

from synapse.http.client import SIGNED_IN_LIMIT, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from synapse.memory import reset as resets
from synapse.platform.jobs import DEFAULT_QUEUE, RESET_TASK, send_async, trace_headers
from synapse.platform.telemetry.errors import report_exception

log = structlog.get_logger("synapse.http")
router = APIRouter(dependencies=[SIGNED_IN_LIMIT])

ResetId = Annotated[UUID, Path()]


class ResetRequest(BaseModel):
    """`confirm` is the word `delete`, as the learner typed it. The `idempotency_key` makes a
    retry safe: the same key returns the first reset and writes nothing."""

    confirm: str = Field(max_length=64)
    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=100)
    ]


class ResetStatus(BaseModel):
    """One memory reset. `queued` while it runs, `done` once every concept is back to Unknown,
    `failed` when it could not finish (nothing was deleted; ask again)."""

    id: UUID
    status: Literal["queued", "done", "failed"]
    created_at: datetime
    ended_at: datetime | None = None


def _body(row: resets.ResetRow) -> ResetStatus:
    return ResetStatus(
        id=row.id, status=row.status, created_at=row.created_at, ended_at=row.ended_at
    )


async def _dispatch(app: Celery, reset_id: UUID, headers: dict[str, str]) -> None:
    """Send the reset job's message. A failure is logged and reported: the sweep sends it again
    once the row is overdue."""
    try:
        await send_async(
            app,
            RESET_TASK,
            reset_id,
            queue=DEFAULT_QUEUE,
            traceparent=headers.get("traceparent"),
            request_id=headers.get("request_id"),
        )
    except Exception as error:
        log.warning("memory_reset_dispatch_failed", error_type=type(error).__name__)
        report_exception(error)


@router.post("/memory/reset", status_code=202, openapi_extra=effects("write") | csrf_header())
async def request_reset(
    body: ResetRequest,
    request: Request,
    background: BackgroundTasks,
    _limit: Annotated[Limit, Depends(rate_limited("memory_reset", per_user=True))],
    principal: CurrentSession,
) -> ResetStatus:
    """Delete the learner's learning memory and keep the account: every concept state, the
    evidence behind them, misconception flags, memory notes and tutor threads. Sign-in, sessions,
    settings and topics stay. If a reset is already running, that one is returned. Poll
    `GET /v1/memory/reset/{id}` until it is `done`. 422 `deletion_not_confirmed` unless `confirm`
    is `delete`. Needs the `X-Synapse-CSRF` header."""
    headers = trace_headers()
    row, created = await resets.request(
        principal.uow,
        confirm=body.confirm,
        key=body.idempotency_key,
        now=datetime.now(UTC),
        traceparent=headers.get("traceparent"),
        request_id=headers.get("request_id"),
    )
    if created:
        background.add_task(_dispatch, request.app.state.celery, row.id, headers)
    return _body(row)


@router.get("/memory/reset/{reset_id}", openapi_extra=effects("read"))
async def get_reset(reset_id: ResetId, principal: CurrentSession) -> ResetStatus:
    """The status of one of the learner's memory resets. 404 when it is not theirs."""
    return _body(await resets.status(principal.uow, reset_id))
