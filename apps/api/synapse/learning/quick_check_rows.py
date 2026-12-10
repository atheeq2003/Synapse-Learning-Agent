"""SQL for `quick_checks` and `quick_check_items`. Runs under the caller's `user_tx` (row-level
security) and also filters by user."""

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_INSERT: Final = text(
    """
    INSERT INTO quick_checks (id, user_id, concept_id, status, start_state, idempotency_key,
                              created_at, updated_at)
    VALUES (:id, :user_id, :concept_id, :status, :start_state, :key, :now, :now)
    ON CONFLICT (user_id, idempotency_key) DO NOTHING RETURNING id
    """
)
_INSERT_ITEM: Final = text(
    """
    INSERT INTO quick_check_items (check_id, user_id, position, question_id)
    VALUES (:check_id, :user_id, :position, :question_id)
    """
)
_COLUMNS: Final = "id, concept_id, status, start_state, created_at, updated_at"
_BY_ID: Final = text(
    f"SELECT {_COLUMNS} FROM quick_checks WHERE id = :id AND user_id = :user_id"  # noqa: S608
)
_BY_KEY: Final = text(
    f"SELECT {_COLUMNS} FROM quick_checks WHERE user_id = :user_id"  # noqa: S608
    " AND idempotency_key = :key"
)
_DROP_OPEN: Final = text(
    """
    UPDATE quick_checks SET status = 'dropped', updated_at = :now, ended_at = :now
    WHERE user_id = :user_id AND concept_id = :concept_id AND status IN ('preparing', 'active')
    """
)
_SET_STATUS: Final = text(
    """
    UPDATE quick_checks
    SET status = :status, updated_at = :now,
        ended_at = CASE WHEN CAST(:status AS text) IN ('done', 'dropped')
                        THEN CAST(:now AS timestamptz) END
    WHERE id = :id AND user_id = :user_id AND status IN ('preparing', 'active')
    """
)
_ITEMS: Final = text(
    "SELECT question_id, position, passed FROM quick_check_items"
    " WHERE check_id = :check_id AND user_id = :user_id ORDER BY position"
)
_SET_RESULT: Final = text(
    """
    UPDATE quick_check_items SET passed = :passed
    WHERE check_id = :check_id AND user_id = :user_id AND question_id = :question_id
      AND passed IS NULL
    """
)
_PREVIOUS: Final = text(
    """
    SELECT i.question_id FROM quick_check_items i
    JOIN quick_checks c ON c.id = i.check_id AND c.user_id = i.user_id
    WHERE c.user_id = :user_id AND c.concept_id = :concept_id
      AND c.id = (SELECT id FROM quick_checks q WHERE q.user_id = :user_id
                  AND q.concept_id = :concept_id
                  AND EXISTS (SELECT 1 FROM quick_check_items qi WHERE qi.check_id = q.id)
                  ORDER BY q.created_at DESC, q.id DESC LIMIT 1)
    """
)
_LOCK: Final = text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))")


@dataclass(frozen=True, slots=True)
class Row:
    id: UUID
    concept_id: UUID
    status: str
    start_state: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ItemRow:
    question_id: UUID
    position: int
    passed: bool | None


def _row(r: object) -> Row:
    return Row(
        r.id,  # type: ignore[attr-defined]
        r.concept_id,  # type: ignore[attr-defined]
        r.status,  # type: ignore[attr-defined]
        r.start_state,  # type: ignore[attr-defined]
        r.created_at,  # type: ignore[attr-defined]
        r.updated_at,  # type: ignore[attr-defined]
    )


async def lock_concept(session: AsyncSession, user_id: UUID, concept_id: UUID) -> None:
    """Hold a transaction-long lock for (user, concept): one start or drop at a time."""
    await session.execute(_LOCK, {"name": f"quick-check:{user_id}:{concept_id}"})


async def by_id(session: AsyncSession, user_id: UUID, check_id: UUID) -> Row | None:
    found = (await session.execute(_BY_ID, {"id": check_id, "user_id": user_id})).first()
    return None if found is None else _row(found)


async def by_key(session: AsyncSession, user_id: UUID, key: str) -> Row | None:
    found = (await session.execute(_BY_KEY, {"user_id": user_id, "key": key})).first()
    return None if found is None else _row(found)


async def insert(
    session: AsyncSession,
    *,
    check_id: UUID,
    user_id: UUID,
    concept_id: UUID,
    status: str,
    start_state: str,
    key: str,
    now: datetime,
) -> bool:
    inserted = await session.scalar(
        _INSERT,
        {
            "id": check_id,
            "user_id": user_id,
            "concept_id": concept_id,
            "status": status,
            "start_state": start_state,
            "key": key,
            "now": now,
        },
    )
    return inserted is not None


async def drop_open(session: AsyncSession, user_id: UUID, concept_id: UUID, now: datetime) -> None:
    await session.execute(_DROP_OPEN, {"user_id": user_id, "concept_id": concept_id, "now": now})


async def set_status(
    session: AsyncSession, user_id: UUID, check_id: UUID, *, status: str, now: datetime
) -> None:
    await session.execute(
        _SET_STATUS, {"id": check_id, "user_id": user_id, "status": status, "now": now}
    )


async def insert_items(
    session: AsyncSession, user_id: UUID, check_id: UUID, question_ids: list[UUID]
) -> None:
    for position, question_id in enumerate(question_ids, start=1):
        await session.execute(
            _INSERT_ITEM,
            {
                "check_id": check_id,
                "user_id": user_id,
                "position": position,
                "question_id": question_id,
            },
        )


async def items(session: AsyncSession, user_id: UUID, check_id: UUID) -> list[ItemRow]:
    rows = (await session.execute(_ITEMS, {"check_id": check_id, "user_id": user_id})).all()
    return [ItemRow(r.question_id, r.position, r.passed) for r in rows]


async def set_result(
    session: AsyncSession, user_id: UUID, check_id: UUID, question_id: UUID, passed: bool
) -> None:
    await session.execute(
        _SET_RESULT,
        {"check_id": check_id, "user_id": user_id, "question_id": question_id, "passed": passed},
    )


async def previous_question_ids(
    session: AsyncSession, user_id: UUID, concept_id: UUID
) -> frozenset[UUID]:
    """The questions of the concept's latest quick check that had any. A check that was skipped
    while it waited has none, so it is passed over."""
    rows = (await session.execute(_PREVIOUS, {"user_id": user_id, "concept_id": concept_id})).all()
    return frozenset(r.question_id for r in rows)
