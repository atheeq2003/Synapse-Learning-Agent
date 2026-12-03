"""SQL for `audit_events`: insert only."""

from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_INSERT: Final = text(
    """
    INSERT INTO audit_events
        (id, occurred_at, event_type, actor_user_id, actor_kind, result, ip_hash)
    VALUES (:id, :now, :event_type, :actor_user_id, :actor_kind, :result, :ip_hash)
    """
)


async def insert_event(
    session: AsyncSession,
    *,
    event_id: UUID,
    now: datetime,
    event_type: str,
    actor_user_id: UUID | None,
    actor_kind: str,
    result: str,
    ip_hash: str | None,
) -> None:
    await session.execute(
        _INSERT,
        {
            "id": event_id,
            "now": now,
            "event_type": str(event_type),
            "actor_user_id": actor_user_id,
            "actor_kind": actor_kind,
            "result": str(result),
            "ip_hash": ip_hash,
        },
    )
