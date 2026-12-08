"""SQL for `exports`, the job row of an archive, and the id views the scheduler reads.

Everything a learner's request or job touches runs under that learner's `user_tx` (row-level
security applies, and each statement also filters by user). The sweeper reads only the two id
views under `system_tx`.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_INSERT: Final = text(
    """
    INSERT INTO exports
        (id, user_id, status, attempts, next_attempt_at, traceparent, request_id, created_at)
    VALUES (:id, :user_id, 'queued', 0, :next_attempt_at, :traceparent, :request_id, :now)
    ON CONFLICT (user_id) WHERE status = 'queued' DO NOTHING
    RETURNING id
    """
)
_QUEUED: Final = text(
    "SELECT id FROM exports WHERE user_id = :user_id AND status = 'queued' LIMIT 1"
)
_GET: Final = text(
    """
    SELECT id, status, created_at, ready_at, expires_at, error_code, storage_key
    FROM exports WHERE id = :id AND user_id = :user_id
    """
)
_CLAIM: Final = text(
    """
    UPDATE exports SET attempts = attempts + 1, lease_until = :lease_until
    WHERE id = :id AND user_id = :user_id AND status = 'queued'
        AND (lease_until IS NULL OR lease_until < :now)
    RETURNING attempts
    """
)
_RELEASE: Final = text(
    """
    UPDATE exports SET lease_until = NULL, next_attempt_at = :next_attempt_at
    WHERE id = :id AND user_id = :user_id AND status = 'queued'
    """
)
_READY: Final = text(
    """
    UPDATE exports SET status = 'ready', storage_key = :storage_key, size_bytes = :size_bytes,
        lease_until = NULL, ready_at = :now, expires_at = :expires_at, ended_at = :now
    WHERE id = :id AND user_id = :user_id AND status = 'queued'
    RETURNING id
    """
)
_FAILED: Final = text(
    """
    UPDATE exports SET status = 'failed', error_code = :error_code, lease_until = NULL,
        ended_at = :now
    WHERE id = :id AND user_id = :user_id AND status = 'queued'
    RETURNING id
    """
)
_EXPIRED: Final = text(
    """
    UPDATE exports SET status = 'expired', storage_key = NULL, ended_at = COALESCE(ended_at, :now)
    WHERE id = :id AND user_id = :user_id AND status = 'ready'
    RETURNING id
    """
)
_DUE: Final = text(
    """
    SELECT id, user_id FROM pending_exports
    WHERE next_attempt_at <= :now AND (lease_until IS NULL OR lease_until < :now)
    ORDER BY next_attempt_at LIMIT :limit
    """
)
_OWNER: Final = text("SELECT user_id FROM pending_exports WHERE id = :id")
_EXPIRING: Final = text(
    """
    SELECT id, user_id, storage_key FROM ready_exports
    WHERE expires_at <= :now ORDER BY expires_at LIMIT :limit
    """
)


@dataclass(frozen=True, slots=True)
class ExportRow:
    id: UUID
    status: str
    created_at: datetime
    ready_at: datetime | None
    expires_at: datetime | None
    error_code: str | None
    storage_key: str | None


@dataclass(frozen=True, slots=True)
class DueExport:
    id: UUID
    user_id: UUID


@dataclass(frozen=True, slots=True)
class ExpiringExport:
    id: UUID
    user_id: UUID
    storage_key: str


async def insert_queued(
    session: AsyncSession,
    *,
    export_id: UUID,
    user_id: UUID,
    now: datetime,
    next_attempt_at: datetime,
    traceparent: str | None,
    request_id: str | None,
) -> UUID | None:
    """Create the queued row. None when the learner already has one queued (nothing written)."""
    value: UUID | None = await session.scalar(
        _INSERT,
        {
            "id": export_id,
            "user_id": user_id,
            "now": now,
            "next_attempt_at": next_attempt_at,
            "traceparent": traceparent,
            "request_id": request_id,
        },
    )
    return value


async def queued_of(session: AsyncSession, user_id: UUID) -> UUID | None:
    value: UUID | None = await session.scalar(_QUEUED, {"user_id": user_id})
    return value


async def get(session: AsyncSession, user_id: UUID, export_id: UUID) -> ExportRow | None:
    row = (await session.execute(_GET, {"id": export_id, "user_id": user_id})).first()
    if row is None:
        return None
    return ExportRow(*row)


async def claim(
    session: AsyncSession,
    *,
    export_id: UUID,
    user_id: UUID,
    now: datetime,
    lease_until: datetime,
) -> int | None:
    """Take a queued row for a run. Returns its attempt number, or None when it is not queued or
    another run holds its lease."""
    value: int | None = await session.scalar(
        _CLAIM,
        {"id": export_id, "user_id": user_id, "now": now, "lease_until": lease_until},
    )
    return value


async def release(
    session: AsyncSession,
    *,
    export_id: UUID,
    user_id: UUID,
    next_attempt_at: datetime,
) -> None:
    await session.execute(
        _RELEASE,
        {"id": export_id, "user_id": user_id, "next_attempt_at": next_attempt_at},
    )


async def mark_ready(
    session: AsyncSession,
    *,
    export_id: UUID,
    user_id: UUID,
    storage_key: str,
    size_bytes: int,
    now: datetime,
    expires_at: datetime,
) -> bool:
    result = await session.execute(
        _READY,
        {
            "id": export_id,
            "user_id": user_id,
            "storage_key": storage_key,
            "size_bytes": size_bytes,
            "now": now,
            "expires_at": expires_at,
        },
    )
    return result.first() is not None


async def mark_failed(
    session: AsyncSession,
    *,
    export_id: UUID,
    user_id: UUID,
    error_code: str,
    now: datetime,
) -> bool:
    result = await session.execute(
        _FAILED,
        {"id": export_id, "user_id": user_id, "error_code": error_code, "now": now},
    )
    return result.first() is not None


async def mark_expired(
    session: AsyncSession, *, export_id: UUID, user_id: UUID, now: datetime
) -> bool:
    result = await session.execute(_EXPIRED, {"id": export_id, "user_id": user_id, "now": now})
    return result.first() is not None


async def due(session: AsyncSession, *, now: datetime, limit: int) -> list[DueExport]:
    """Queued rows whose next attempt is due and that no run holds (the sweeper resends them)."""
    result = await session.execute(_DUE, {"now": now, "limit": limit})
    return [DueExport(r.id, r.user_id) for r in result]


async def owner_of(session: AsyncSession, export_id: UUID) -> UUID | None:
    value: UUID | None = await session.scalar(_OWNER, {"id": export_id})
    return value


async def expiring(session: AsyncSession, *, now: datetime, limit: int) -> list[ExpiringExport]:
    result = await session.execute(_EXPIRING, {"now": now, "limit": limit})
    return [ExpiringExport(r.id, r.user_id, r.storage_key) for r in result]
