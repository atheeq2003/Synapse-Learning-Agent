"""SQL for account deletion. Everything runs under `maint_tx(user_id)`: row-level security limits
each statement to that one user, and every statement also filters by the id.

The table and column names come only from the registry (checked to be plain identifiers), never
from input.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.memory.core.registry import Entry

_USER_STATE: Final = text("SELECT status, deletion_requested_at FROM users WHERE id = :id")
_NEWEST_STREAMING: Final = text(
    "SELECT max(updated_at) FROM messages WHERE user_id = :id AND status = 'streaming'"
)
_ANONYMISE_AUDIT: Final = text(
    """
    UPDATE audit_events SET actor_user_id = NULL, actor_kind = 'anonymous', ip_hash = NULL
    WHERE actor_user_id = :id
    """
)
_INSERT_TOMBSTONE: Final = text(
    """
    INSERT INTO deletion_tombstones (user_ref, requested_at, deleted_at)
    VALUES (:user_ref, :requested_at, :now)
    ON CONFLICT (user_ref) DO NOTHING
    """
)
_HAS_TOMBSTONE: Final = text("SELECT 1 FROM deletion_tombstones WHERE user_ref = :user_ref")
_PENDING: Final = text(
    """
    SELECT user_id FROM pending_deletions WHERE deletion_requested_at < :cutoff
    ORDER BY deletion_requested_at LIMIT :limit
    """
)
_ADVISORY_LOCK: Final = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")


@dataclass(frozen=True, slots=True)
class UserState:
    status: str
    requested_at: datetime | None


async def lock_user(session: AsyncSession, user_id: UUID) -> None:
    """Two runs for one user take turns (released when the transaction ends)."""
    await session.execute(_ADVISORY_LOCK, {"key": f"account-deletion:{user_id}"})


async def user_state(session: AsyncSession, user_id: UUID) -> UserState | None:
    row = (await session.execute(_USER_STATE, {"id": user_id})).one_or_none()
    return (
        None
        if row is None
        else UserState(status=row.status, requested_at=row.deletion_requested_at)
    )


async def newest_streaming_update(session: AsyncSession, user_id: UUID) -> datetime | None:
    value: datetime | None = await session.scalar(_NEWEST_STREAMING, {"id": user_id})
    return value


async def delete_rows(session: AsyncSession, entry: Entry, user_id: UUID) -> int:
    # Identifiers are checked in `Entry`; the id is a bound parameter.
    sql = f"DELETE FROM {entry.table} WHERE {entry.owner_column} = :id"  # noqa: S608
    result = await session.execute(text(sql), {"id": user_id})
    return int(result.rowcount)  # type: ignore[attr-defined]


async def anonymise_audit(session: AsyncSession, user_id: UUID) -> int:
    result = await session.execute(_ANONYMISE_AUDIT, {"id": user_id})
    return int(result.rowcount)  # type: ignore[attr-defined]


async def insert_tombstone(
    session: AsyncSession, *, user_ref: str, requested_at: datetime | None, now: datetime
) -> None:
    await session.execute(
        _INSERT_TOMBSTONE, {"user_ref": user_ref, "requested_at": requested_at or now, "now": now}
    )


async def has_tombstone(session: AsyncSession, user_ref: str) -> bool:
    return await session.scalar(_HAS_TOMBSTONE, {"user_ref": user_ref}) is not None


async def pending_ids(session: AsyncSession, cutoff: datetime, limit: int) -> list[UUID]:
    """Ids of accounts `deleting` since before `cutoff` (the sweeper's id-only view)."""
    result = await session.execute(_PENDING, {"cutoff": cutoff, "limit": limit})
    return [row.user_id for row in result]
