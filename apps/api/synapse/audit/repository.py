"""SQL for `audit_events`: insert, and read the caller's own rows. Never update or delete."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Final, cast
from uuid import UUID

from sqlalchemy import CursorResult, text
from sqlalchemy.ext.asyncio import AsyncSession

_INSERT: Final = text(
    """
    INSERT INTO audit_events
        (id, occurred_at, event_type, actor_user_id, actor_kind, result, ip_hash)
    VALUES (:id, :now, :event_type, :actor_user_id, :actor_kind, :result, :ip_hash)
    """
)

# One row more than a page, so the caller knows whether another page follows. The user filter is
# explicit here as well as in row-level security.
_LIST: Final = text(
    """
    SELECT id, occurred_at, event_type, result FROM audit_events
    WHERE actor_user_id = :user_id
      AND (CAST(:after_at AS timestamptz) IS NULL
           OR (occurred_at, id) < (CAST(:after_at AS timestamptz), CAST(:after_id AS uuid)))
    ORDER BY occurred_at DESC, id DESC
    LIMIT :limit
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


async def list_events(
    session: AsyncSession,
    *,
    user_id: UUID,
    after: tuple[datetime, UUID] | None,
    limit: int,
) -> Sequence[tuple[UUID, datetime, str, str]]:
    """Up to `limit` of the user's events, newest first, after the `(occurred_at, id)` pair."""
    params = {
        "user_id": user_id,
        "after_at": None if after is None else after[0],
        "after_id": None if after is None else after[1],
        "limit": limit,
    }
    rows = (await session.execute(_LIST, params)).all()
    return [(row.id, row.occurred_at, row.event_type, row.result) for row in rows]


# Only the maintenance role runs this (the retention job). The row policy allows it to see and
# delete an entry only when it is older than the retention period, as a second guard.
_PURGE_EXPIRED: Final = text("DELETE FROM audit_events WHERE occurred_at < :cutoff")


async def purge_expired(session: AsyncSession, *, cutoff: datetime) -> int:
    result = await session.execute(_PURGE_EXPIRED, {"cutoff": cutoff})
    return int(cast(CursorResult[Any], result).rowcount)
