"""SQL for `memory_resets`, the job row of a memory reset, and the id view the scheduler reads.

The request and its status read run under the learner's `user_tx`; the job moves the row on under
`maint_tx` (the only role that may update it). Row-level security applies to both, and every
statement also filters by user. The sweeper reads only the id view under `system_tx`.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_INSERT: Final = text(
    """
    INSERT INTO memory_resets
        (id, user_id, status, idempotency_key, attempts, next_attempt_at, traceparent,
         request_id, created_at)
    VALUES (:id, :user_id, 'queued', :key, 0, :next_attempt_at, :traceparent, :request_id, :now)
    ON CONFLICT DO NOTHING
    RETURNING id
    """
)
_BY_KEY: Final = text(
    "SELECT id FROM memory_resets WHERE user_id = :user_id AND idempotency_key = :key"
)
_QUEUED: Final = text(
    "SELECT id FROM memory_resets WHERE user_id = :user_id AND status = 'queued' LIMIT 1"
)
_GET: Final = text(
    """
    SELECT id, status, created_at, ended_at, error_code
    FROM memory_resets WHERE id = :id AND user_id = :user_id
    """
)
_CLAIM: Final = text(
    """
    UPDATE memory_resets SET attempts = attempts + 1, lease_until = :lease_until
    WHERE id = :id AND user_id = :user_id AND status = 'queued'
        AND (lease_until IS NULL OR lease_until < :now)
    RETURNING attempts
    """
)
_RELEASE: Final = text(
    """
    UPDATE memory_resets SET lease_until = NULL, next_attempt_at = :next_attempt_at
    WHERE id = :id AND user_id = :user_id AND status = 'queued'
    """
)
_DONE: Final = text(
    """
    UPDATE memory_resets SET status = 'done', lease_until = NULL, ended_at = :now
    WHERE id = :id AND user_id = :user_id AND status = 'queued'
    RETURNING id
    """
)
_FAILED: Final = text(
    """
    UPDATE memory_resets SET status = 'failed', error_code = :error_code, lease_until = NULL,
        ended_at = :now
    WHERE id = :id AND user_id = :user_id AND status = 'queued'
    RETURNING id
    """
)
_DUE: Final = text(
    """
    SELECT id FROM pending_memory_resets
    WHERE next_attempt_at <= :now AND (lease_until IS NULL OR lease_until < :now)
    ORDER BY next_attempt_at LIMIT :limit
    """
)
_OWNER: Final = text("SELECT user_id FROM pending_memory_resets WHERE id = :id")

Status = Literal["queued", "done", "failed"]


@dataclass(frozen=True, slots=True)
class ResetRow:
    id: UUID
    status: Status
    created_at: datetime
    ended_at: datetime | None
    error_code: str | None


async def insert_queued(
    session: AsyncSession,
    *,
    reset_id: UUID,
    user_id: UUID,
    key: str,
    now: datetime,
    next_attempt_at: datetime,
    traceparent: str | None,
    request_id: str | None,
) -> UUID | None:
    """The new row's id, or None when the key was used before or a reset is already queued."""
    found: UUID | None = await session.scalar(
        _INSERT,
        {
            "id": reset_id,
            "user_id": user_id,
            "key": key,
            "now": now,
            "next_attempt_at": next_attempt_at,
            "traceparent": traceparent,
            "request_id": request_id,
        },
    )
    return found


async def by_key(session: AsyncSession, user_id: UUID, key: str) -> UUID | None:
    found: UUID | None = await session.scalar(_BY_KEY, {"user_id": user_id, "key": key})
    return found


async def queued_of(session: AsyncSession, user_id: UUID) -> UUID | None:
    found: UUID | None = await session.scalar(_QUEUED, {"user_id": user_id})
    return found


async def get(session: AsyncSession, user_id: UUID, reset_id: UUID) -> ResetRow | None:
    row = (await session.execute(_GET, {"id": reset_id, "user_id": user_id})).one_or_none()
    if row is None:
        return None
    return ResetRow(
        id=row.id,
        status=row.status,
        created_at=row.created_at,
        ended_at=row.ended_at,
        error_code=row.error_code,
    )


async def claim(
    session: AsyncSession, *, reset_id: UUID, user_id: UUID, now: datetime, lease_until: datetime
) -> int | None:
    """Take a queued row that no live lease holds. Returns the attempt number, or None."""
    attempts: int | None = await session.scalar(
        _CLAIM, {"id": reset_id, "user_id": user_id, "now": now, "lease_until": lease_until}
    )
    return attempts


async def release(
    session: AsyncSession, *, reset_id: UUID, user_id: UUID, next_attempt_at: datetime
) -> None:
    await session.execute(
        _RELEASE, {"id": reset_id, "user_id": user_id, "next_attempt_at": next_attempt_at}
    )


async def mark_done(session: AsyncSession, *, reset_id: UUID, user_id: UUID, now: datetime) -> bool:
    """False when the row is no longer queued (nothing changed)."""
    found = await session.scalar(_DONE, {"id": reset_id, "user_id": user_id, "now": now})
    return found is not None


async def mark_failed(
    session: AsyncSession, *, reset_id: UUID, user_id: UUID, error_code: str, now: datetime
) -> bool:
    found = await session.scalar(
        _FAILED, {"id": reset_id, "user_id": user_id, "error_code": error_code, "now": now}
    )
    return found is not None


async def due(session: AsyncSession, *, now: datetime, limit: int) -> list[UUID]:
    """Queued rows of active learners whose first message is overdue (scheduler view)."""
    result = await session.execute(_DUE, {"now": now, "limit": limit})
    return [row.id for row in result]


async def owner_of(session: AsyncSession, reset_id: UUID) -> UUID | None:
    """The learner of a queued row, through the scheduler view (None once it ended, or when the
    learner is being deleted or is the demo)."""
    found: UUID | None = await session.scalar(_OWNER, {"id": reset_id})
    return found
