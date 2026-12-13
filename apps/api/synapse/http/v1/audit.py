"""`GET /v1/audit/events`: the signed-in user's own security events, newest first. Read only."""

from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import AfterValidator, BaseModel

from synapse.audit import service
from synapse.audit.core import access_log
from synapse.http.client import SIGNED_IN_LIMIT
from synapse.http.effects import effects
from synapse.http.session import CurrentSession

router = APIRouter(prefix="/audit", dependencies=[SIGNED_IN_LIMIT])

DEFAULT_LIMIT = 20
MAX_LIMIT = 50


def _cursor(value: str) -> str:
    if access_log.decode_cursor(value) is None:
        raise ValueError("not a cursor")
    return value


Cursor = Annotated[str, AfterValidator(_cursor)]


class EventItem(BaseModel):
    id: UUID
    occurred_at: datetime
    event: str
    result: str

    @classmethod
    def of(cls, info: service.EventInfo) -> Self:
        return cls(
            id=info.id,
            occurred_at=info.occurred_at,
            event=info.event_type,
            result=info.result,
        )


class EventList(BaseModel):
    items: list[EventItem]
    next_cursor: str | None


@router.get("/events", openapi_extra=effects("read"))
async def list_events(
    principal: CurrentSession,
    cursor: Annotated[Cursor | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> EventList:
    """The caller's security events, newest first. Empty is a valid answer; another user's
    events are never listed, whatever cursor is sent."""
    page = await service.list_events(principal.uow, cursor=cursor, limit=limit)
    return EventList(
        items=[EventItem.of(item) for item in page.items], next_cursor=page.next_cursor
    )
