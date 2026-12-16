"""SQL for `memory_extractions`, the `quiet_threads` and `pending_extractions` id views, and the
notes an extraction writes to `episodic_entries`.

The views are read under `system_tx` (ids and times only); everything else runs under the owner's
`user_tx`, so row-level security applies, and each statement also filters by user.
"""

import json
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

_QUIET: Final = text(
    """
    SELECT id, user_id, last_message_id, last_message_at FROM quiet_threads
    WHERE last_message_at < :cutoff ORDER BY last_message_at LIMIT :limit
    """
)
_DUE: Final = text(
    """
    SELECT id, traceparent, request_id FROM pending_extractions
    WHERE next_attempt_at <= :now ORDER BY next_attempt_at LIMIT :limit
    """
)
_OWNER: Final = text("SELECT user_id FROM pending_extractions WHERE id = :id")
_OLDEST: Final = text("SELECT min(created_at) FROM pending_extractions")
_DEPTH: Final = text("SELECT count(*) FROM pending_extractions")
_LAST_COVERED: Final = text(
    "SELECT max(to_seq) FROM memory_extractions WHERE thread_id = :thread_id AND user_id = :user_id"
)
_LAST_MESSAGES: Final = text(
    "SELECT id, last_message_id FROM memory_extractions WHERE user_id = :user_id AND id = ANY(:ids)"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_INSERT: Final = text(
    """
    INSERT INTO memory_extractions
        (id, user_id, thread_id, last_message_id, from_seq, to_seq, quiet_since, status,
         next_attempt_at, traceparent, request_id, created_at)
    VALUES (:id, :user_id, :thread_id, :last_message_id, :from_seq, :to_seq, :quiet_since,
            'pending', :now, :traceparent, :request_id, :now)
    ON CONFLICT (thread_id, last_message_id) DO NOTHING
    """
)
# The claim: a job takes a waiting row that is due and holds it with a lease. Two workers cannot
# both get it, and a worker that dies lets go when the lease ends.
_CLAIM: Final = text(
    """
    UPDATE memory_extractions SET next_attempt_at = :lease_until
    WHERE id = :id AND user_id = :user_id AND status = 'pending' AND next_attempt_at <= :now
    RETURNING thread_id, last_message_id, from_seq, to_seq, quiet_since, attempts, created_at
    """
)
_RETRY: Final = text(
    """
    UPDATE memory_extractions SET attempts = :attempts, next_attempt_at = :next_attempt_at,
        error_code = :error_code
    WHERE id = :id AND user_id = :user_id AND status = 'pending'
    """
)
_SETTLE: Final = text(
    """
    UPDATE memory_extractions SET status = :status, error_code = :error_code,
        notes_count = :notes_count, prompt_id = :prompt_id, model = :model, ended_at = :now
    WHERE id = :id AND user_id = :user_id AND status = 'pending'
    """
)
_INSERT_ENTRY: Final = text(
    """
    INSERT INTO episodic_entries
        (id, user_id, kind, concept_id, thread_id, message_id, payload, idempotency_key, created_at)
    VALUES (:id, :user_id, :kind, :concept_id, :thread_id, :message_id,
            CAST(:payload AS jsonb), :key, :now)
    ON CONFLICT (user_id, idempotency_key) DO NOTHING
    """
)


@dataclass(frozen=True, slots=True)
class QuietThread:
    thread_id: UUID
    user_id: UUID
    last_message_id: UUID
    last_message_at: datetime


@dataclass(frozen=True, slots=True)
class DueExtraction:
    id: UUID
    traceparent: str | None
    request_id: str | None


@dataclass(frozen=True, slots=True)
class Claimed:
    thread_id: UUID
    last_message_id: UUID
    from_seq: int
    to_seq: int
    quiet_since: datetime
    attempts: int
    created_at: datetime


async def quiet_threads(session: AsyncSession, cutoff: datetime, limit: int) -> list[QuietThread]:
    """Threads whose last message change is before `cutoff` and that have no extraction yet for
    their newest finished message (the sweeper's id-only view)."""
    result = await session.execute(_QUIET, {"cutoff": cutoff, "limit": limit})
    return [QuietThread(r.id, r.user_id, r.last_message_id, r.last_message_at) for r in result]


async def due(session: AsyncSession, now: datetime, limit: int) -> list[DueExtraction]:
    result = await session.execute(_DUE, {"now": now, "limit": limit})
    return [DueExtraction(r.id, r.traceparent, r.request_id) for r in result]


async def owner_of(session: AsyncSession, extraction_id: UUID) -> UUID | None:
    value: UUID | None = await session.scalar(_OWNER, {"id": extraction_id})
    return value


async def oldest_pending(session: AsyncSession) -> datetime | None:
    value: datetime | None = await session.scalar(_OLDEST)
    return value


async def pending_count(session: AsyncSession) -> int:
    """How many extraction rows are waiting (the queue depth)."""
    return int(await session.scalar(_DEPTH) or 0)


async def last_covered_seq(session: AsyncSession, user_id: UUID, thread_id: UUID) -> int:
    """The newest message position an earlier extraction of this thread covered (0: none)."""
    value = await session.scalar(_LAST_COVERED, {"thread_id": thread_id, "user_id": user_id})
    return int(value or 0)


async def last_messages(
    session: AsyncSession, user_id: UUID, extraction_ids: Collection[UUID]
) -> dict[UUID, UUID]:
    """The newest message each of the user's extractions read."""
    if not extraction_ids:
        return {}
    result = await session.execute(
        _LAST_MESSAGES, {"user_id": user_id, "ids": list(extraction_ids)}
    )
    return {r.id: r.last_message_id for r in result}


async def insert(
    session: AsyncSession,
    *,
    extraction_id: UUID,
    user_id: UUID,
    thread_id: UUID,
    last_message_id: UUID,
    from_seq: int,
    to_seq: int,
    quiet_since: datetime,
    traceparent: str | None,
    request_id: str | None,
    now: datetime,
) -> bool:
    """Create the row; False when this thread and last message already have one."""
    result = await session.execute(
        _INSERT,
        {
            "id": extraction_id,
            "user_id": user_id,
            "thread_id": thread_id,
            "last_message_id": last_message_id,
            "from_seq": from_seq,
            "to_seq": to_seq,
            "quiet_since": quiet_since,
            "traceparent": traceparent,
            "request_id": request_id,
            "now": now,
        },
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]


async def claim(
    session: AsyncSession,
    user_id: UUID,
    extraction_id: UUID,
    *,
    now: datetime,
    lease_until: datetime,
) -> Claimed | None:
    row = (
        await session.execute(
            _CLAIM,
            {"id": extraction_id, "user_id": user_id, "now": now, "lease_until": lease_until},
        )
    ).first()
    if row is None:
        return None
    return Claimed(
        row.thread_id,
        row.last_message_id,
        int(row.from_seq),
        int(row.to_seq),
        row.quiet_since,
        row.attempts,
        row.created_at,
    )


async def retry_later(
    session: AsyncSession,
    user_id: UUID,
    extraction_id: UUID,
    *,
    attempts: int,
    next_attempt_at: datetime,
    error_code: str,
) -> None:
    await session.execute(
        _RETRY,
        {
            "id": extraction_id,
            "user_id": user_id,
            "attempts": attempts,
            "next_attempt_at": next_attempt_at,
            "error_code": error_code,
        },
    )


async def settle(
    session: AsyncSession,
    user_id: UUID,
    extraction_id: UUID,
    *,
    status: str,
    error_code: str | None,
    notes_count: int | None,
    prompt_id: str | None,
    model: str | None,
    now: datetime,
) -> bool:
    result = await session.execute(
        _SETTLE,
        {
            "id": extraction_id,
            "user_id": user_id,
            "status": status,
            "error_code": error_code,
            "notes_count": notes_count,
            "prompt_id": prompt_id,
            "model": model,
            "now": now,
        },
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]


async def insert_entry(
    session: AsyncSession,
    *,
    entry_id: UUID,
    user_id: UUID,
    kind: str,
    concept_id: UUID,
    thread_id: UUID,
    message_id: UUID,
    payload: dict[str, str],
    key: str,
    now: datetime,
) -> bool:
    """Append one note; False when the key was already used (the note is already there)."""
    result = await session.execute(
        _INSERT_ENTRY,
        {
            "id": entry_id,
            "user_id": user_id,
            "kind": kind,
            "concept_id": concept_id,
            "thread_id": thread_id,
            "message_id": message_id,
            "payload": json.dumps(payload),
            "key": key,
            "now": now,
        },
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]
