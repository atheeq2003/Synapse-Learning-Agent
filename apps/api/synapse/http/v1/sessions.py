"""`/v1/sessions`: where the signed-in user is signed in, and signing other devices out."""

from datetime import UTC, datetime
from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Query, Response
from pydantic import AfterValidator, BaseModel

from synapse.http.client import SIGNED_IN_LIMIT, ClientIpHash
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from synapse.identity import service
from synapse.identity.core import devices

router = APIRouter(prefix="/sessions", dependencies=[SIGNED_IN_LIMIT])

DEFAULT_LIMIT = 20
MAX_LIMIT = 50


def _cursor(value: str) -> str:
    if devices.decode_cursor(value) is None:
        raise ValueError("not a cursor")
    return value


Cursor = Annotated[str, AfterValidator(_cursor)]


class SessionItem(BaseModel):
    id: UUID
    device: str
    country: str | None
    created_at: datetime
    last_seen_at: datetime
    current: bool

    @classmethod
    def of(cls, info: service.SessionInfo) -> Self:
        return cls(
            id=info.id,
            device=info.device,
            country=info.country,
            created_at=info.created_at,
            last_seen_at=info.last_seen_at,
            current=info.current,
        )


class SessionList(BaseModel):
    items: list[SessionItem]
    next_cursor: str | None


@router.get("", openapi_extra=effects("read"))
async def list_sessions(
    principal: CurrentSession,
    cursor: Annotated[Cursor | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> SessionList:
    """The caller's working sessions, newest first. Revoked and idle ones are not listed."""
    page = await service.list_sessions(
        principal.uow,
        current_id=principal.session_id,
        cursor=cursor,
        limit=limit,
        now=datetime.now(UTC),
    )
    return SessionList(
        items=[SessionItem.of(item) for item in page.items], next_cursor=page.next_cursor
    )


@router.delete(
    "/{session_id}",
    status_code=204,
    response_class=Response,
    openapi_extra={**effects("write"), **csrf_header()},
)
async def revoke_session(session_id: UUID, principal: CurrentSession, ip: ClientIpHash) -> Response:
    """Sign out another device: its next call gets 401 `not_authenticated`.

    404 `not_found` for an id that is not one of the caller's working sessions (another user's
    included); 409 `session_is_current` for the session making the call: sign out instead.
    """
    await service.revoke_session(
        principal.uow,
        session_id=session_id,
        current_id=principal.session_id,
        now=datetime.now(UTC),
        ip_hash=ip,
    )
    return Response(status_code=204)
