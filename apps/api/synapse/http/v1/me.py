"""`GET /v1/me`: the signed-in user's own account."""

from datetime import UTC, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

import structlog
from celery import Celery
from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from pydantic import BaseModel, Field

from synapse.http.client import SIGNED_IN_LIMIT, ClientIpHash, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, clear_session_cookies, csrf_header
from synapse.identity import service
from synapse.memory import service as memory
from synapse.platform.jobs import DEFAULT_QUEUE, DELETION_TASK, send_async, trace_headers
from synapse.platform.telemetry.errors import report_exception

log = structlog.get_logger("synapse.http")

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])


class Me(BaseModel):
    id: UUID
    email: str
    email_confirmed: bool
    created_at: datetime

    # True for a visitor of the demo account: the web shows the banner and disables writes.
    is_demo: bool = False

    @classmethod
    def of(cls, account: service.Account, *, is_demo: bool = False) -> Self:
        return cls(
            id=account.id,
            email=account.email,
            email_confirmed=account.email_confirmed,
            created_at=account.created_at,
            is_demo=is_demo,
        )


@router.get("/me", openapi_extra=effects("read"))
async def get_me(principal: CurrentSession) -> Me:
    """The account of the session's user. 401 `not_authenticated` without a working session."""
    return Me.of(await service.me(principal.uow), is_demo=principal.is_demo)


class DeletionRequest(BaseModel):
    confirm: str = Field(max_length=64, description="The word `delete`, as the learner typed it.")


class DeletionRequested(BaseModel):
    status: Literal["deleting"]


@router.post(
    "/me/deletion",
    status_code=202,
    openapi_extra={**effects("write"), **csrf_header()},
)
async def request_deletion(
    body: DeletionRequest,
    request: Request,
    response: Response,
    background: BackgroundTasks,
    _limit: Annotated[Limit, Depends(rate_limited("account_deletion", per_user=True))],
    principal: CurrentSession,
    ip: ClientIpHash,
) -> DeletionRequested:
    """Delete the signed-in account and everything in it.

    The account becomes `deleting`, every session ends (the cookies are cleared) and a background
    job removes the data, within 24 hours. 422 `deletion_not_confirmed` unless `confirm` is
    `delete`. Needs the `X-Synapse-CSRF` header.
    """
    await memory.request_deletion(
        principal.uow, confirm=body.confirm, now=datetime.now(UTC), ip_hash=ip
    )
    clear_session_cookies(response, request.app.state.settings)
    background.add_task(_dispatch, request.app.state.celery, principal.user_id, trace_headers())
    return DeletionRequested(status="deleting")


async def _dispatch(app: Celery, user_id: UUID, headers: dict[str, str]) -> None:
    """Send the job's message. A failure is logged and reported: the sweeper sends it again."""
    try:
        await send_async(
            app,
            DELETION_TASK,
            user_id,
            queue=DEFAULT_QUEUE,
            traceparent=headers.get("traceparent"),
            request_id=headers.get("request_id"),
        )
    except Exception as error:
        log.warning("account_deletion_dispatch_failed", error=type(error).__name__)
        report_exception(error)
