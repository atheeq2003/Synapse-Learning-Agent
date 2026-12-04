"""SQL for `probes` and `probe_items`. Runs under the caller's `user_tx` (row-level security) and
also filters by user."""

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_INSERT: Final = text(
    """
    INSERT INTO probes (id, user_id, topic_id, status, idempotency_key, created_at, updated_at)
    VALUES (:id, :user_id, :topic_id, 'active', :key, :now, :now)
    ON CONFLICT (user_id, idempotency_key) DO NOTHING RETURNING id
    """
)
_INSERT_ITEM: Final = text(
    """
    INSERT INTO probe_items (probe_id, user_id, position, concept_id, question_id)
    VALUES (:probe_id, :user_id, :position, :concept_id, :question_id)
    """
)
_COLUMNS: Final = "id, topic_id, status"
_BY_ID: Final = text(
    f"SELECT {_COLUMNS} FROM probes WHERE id = :id AND user_id = :user_id"  # noqa: S608
)
_BY_KEY: Final = text(
    f"SELECT {_COLUMNS} FROM probes WHERE user_id = :user_id"  # noqa: S608
    " AND idempotency_key = :key"
)
_ACTIVE: Final = text(
    f"SELECT {_COLUMNS} FROM probes WHERE user_id = :user_id"  # noqa: S608
    " AND topic_id = :topic_id AND status = 'active'"
)
_TAKEN: Final = text(
    "SELECT EXISTS (SELECT 1 FROM probes WHERE user_id = :user_id AND topic_id = :topic_id"
    " AND status = 'done')"
)
_SET_STATUS: Final = text(
    """
    UPDATE probes SET status = :status, updated_at = :now, ended_at = :now
    WHERE id = :id AND user_id = :user_id AND status = 'active'
    """
)
_DROP_ACTIVE: Final = text(
    """
    UPDATE probes SET status = 'dropped', updated_at = :now, ended_at = :now
    WHERE user_id = :user_id AND topic_id = :topic_id AND status = 'active'
    """
)
_ITEMS: Final = text(
    "SELECT concept_id, question_id, outcome FROM probe_items"
    " WHERE probe_id = :probe_id AND user_id = :user_id ORDER BY position"
)
_SET_OUTCOME: Final = text(
    """
    UPDATE probe_items SET outcome = :outcome
    WHERE probe_id = :probe_id AND user_id = :user_id AND concept_id = :concept_id
      AND outcome = 'pending'
    """
)
_LOCK: Final = text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))")


@dataclass(frozen=True, slots=True)
class Row:
    id: UUID
    topic_id: UUID
    status: str


@dataclass(frozen=True, slots=True)
class ItemRow:
    concept_id: UUID
    question_id: UUID
    outcome: str


def _row(r: object) -> Row:
    return Row(r.id, r.topic_id, r.status)  # type: ignore[attr-defined]


async def lock_topic(session: AsyncSession, user_id: UUID, topic_id: UUID) -> None:
    """Hold a transaction-long lock for (user, topic), so two starts cannot interleave."""
    await session.execute(_LOCK, {"name": f"probe:{user_id}:{topic_id}"})


async def insert(
    session: AsyncSession,
    *,
    probe_id: UUID,
    user_id: UUID,
    topic_id: UUID,
    key: str,
    now: datetime,
) -> bool:
    row = await session.scalar(
        _INSERT,
        {"id": probe_id, "user_id": user_id, "topic_id": topic_id, "key": key, "now": now},
    )
    return row is not None


async def insert_item(
    session: AsyncSession,
    *,
    probe_id: UUID,
    user_id: UUID,
    position: int,
    concept_id: UUID,
    question_id: UUID,
) -> None:
    await session.execute(
        _INSERT_ITEM,
        {
            "probe_id": probe_id,
            "user_id": user_id,
            "position": position,
            "concept_id": concept_id,
            "question_id": question_id,
        },
    )


async def by_id(session: AsyncSession, user_id: UUID, probe_id: UUID) -> Row | None:
    found = (await session.execute(_BY_ID, {"id": probe_id, "user_id": user_id})).first()
    return None if found is None else _row(found)


async def by_key(session: AsyncSession, user_id: UUID, key: str) -> Row | None:
    found = (await session.execute(_BY_KEY, {"user_id": user_id, "key": key})).first()
    return None if found is None else _row(found)


async def active_for_topic(session: AsyncSession, user_id: UUID, topic_id: UUID) -> Row | None:
    found = (await session.execute(_ACTIVE, {"user_id": user_id, "topic_id": topic_id})).first()
    return None if found is None else _row(found)


async def taken(session: AsyncSession, user_id: UUID, topic_id: UUID) -> bool:
    return bool(await session.scalar(_TAKEN, {"user_id": user_id, "topic_id": topic_id}))


async def set_status(
    session: AsyncSession, user_id: UUID, probe_id: UUID, *, status: str, now: datetime
) -> None:
    await session.execute(
        _SET_STATUS, {"id": probe_id, "user_id": user_id, "status": status, "now": now}
    )


async def drop_active(session: AsyncSession, user_id: UUID, topic_id: UUID, now: datetime) -> None:
    await session.execute(_DROP_ACTIVE, {"user_id": user_id, "topic_id": topic_id, "now": now})


async def items(session: AsyncSession, user_id: UUID, probe_id: UUID) -> list[ItemRow]:
    result = await session.execute(_ITEMS, {"probe_id": probe_id, "user_id": user_id})
    return [ItemRow(r.concept_id, r.question_id, r.outcome) for r in result]


async def set_outcome(
    session: AsyncSession, user_id: UUID, probe_id: UUID, concept_id: UUID, outcome: str
) -> None:
    await session.execute(
        _SET_OUTCOME,
        {
            "probe_id": probe_id,
            "user_id": user_id,
            "concept_id": concept_id,
            "outcome": outcome,
        },
    )
