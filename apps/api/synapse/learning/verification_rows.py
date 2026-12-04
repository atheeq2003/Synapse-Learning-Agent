"""SQL for `verifications`. Runs under the caller's `user_tx` (row-level security) and also
filters by user."""

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

_UUID_ARRAY: Final = ARRAY(PG_UUID(as_uuid=True))

_INSERT: Final = text(
    """
    INSERT INTO verifications
        (id, user_id, concept_id, status, question_ids, self_report_seq, idempotency_key,
         created_at, updated_at)
    VALUES (:id, :user_id, :concept_id, :status, :question_ids, :seq, :key, :now, :now)
    ON CONFLICT (user_id, idempotency_key) DO NOTHING RETURNING id
    """
).bindparams(bindparam("question_ids", type_=_UUID_ARRAY))
_COLUMNS: Final = (
    "id, concept_id, status, question_ids, created_at, updated_at"  # shared by the reads below
)
_BY_ID: Final = text(
    f"SELECT {_COLUMNS} FROM verifications WHERE id = :id AND user_id = :user_id"  # noqa: S608
)
_BY_KEY: Final = text(
    f"SELECT {_COLUMNS} FROM verifications"  # noqa: S608
    " WHERE user_id = :user_id AND idempotency_key = :key"
)
_PREVIOUS: Final = text(
    "SELECT question_ids FROM verifications WHERE user_id = :user_id AND concept_id = :concept_id"
    " AND cardinality(question_ids) > 0 ORDER BY created_at DESC LIMIT 1"
)
_DROP_OPEN: Final = text(
    """
    UPDATE verifications SET status = 'dropped', updated_at = :now, ended_at = :now
    WHERE user_id = :user_id AND concept_id = :concept_id AND status IN ('preparing', 'verifying')
    """
)
_SET: Final = text(
    """
    UPDATE verifications
    SET status = :status, question_ids = :question_ids, updated_at = :now,
        ended_at = CASE WHEN CAST(:status AS text) IN ('done', 'dropped')
                        THEN CAST(:now AS timestamptz) END
    WHERE id = :id AND user_id = :user_id AND status IN ('preparing', 'verifying')
    """
).bindparams(bindparam("question_ids", type_=_UUID_ARRAY))
_ANSWERED: Final = text(
    "SELECT DISTINCT question_id FROM check_answers WHERE user_id = :user_id"
    " AND question_id = ANY(:ids) AND created_at >= :since"
).bindparams(bindparam("ids", type_=_UUID_ARRAY))
_LAST_ANSWER: Final = text(
    "SELECT max(created_at) FROM check_answers WHERE user_id = :user_id"
    " AND question_id = ANY(:ids) AND created_at >= :since"
).bindparams(bindparam("ids", type_=_UUID_ARRAY))
_LOCK: Final = text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))")


@dataclass(frozen=True, slots=True)
class Row:
    id: UUID
    concept_id: UUID
    status: str
    question_ids: tuple[UUID, ...]
    created_at: datetime
    updated_at: datetime


def _row(r: object) -> Row:
    return Row(
        r.id,  # type: ignore[attr-defined]
        r.concept_id,  # type: ignore[attr-defined]
        r.status,  # type: ignore[attr-defined]
        tuple(r.question_ids),  # type: ignore[attr-defined]
        r.created_at,  # type: ignore[attr-defined]
        r.updated_at,  # type: ignore[attr-defined]
    )


async def insert(
    session: AsyncSession,
    *,
    verification_id: UUID,
    user_id: UUID,
    concept_id: UUID,
    status: str,
    question_ids: list[UUID],
    seq: int | None,
    key: str,
    now: datetime,
) -> bool:
    row = await session.scalar(
        _INSERT,
        {
            "id": verification_id,
            "user_id": user_id,
            "concept_id": concept_id,
            "status": status,
            "question_ids": question_ids,
            "seq": seq,
            "key": key,
            "now": now,
        },
    )
    return row is not None


async def by_id(session: AsyncSession, user_id: UUID, verification_id: UUID) -> Row | None:
    found = (await session.execute(_BY_ID, {"id": verification_id, "user_id": user_id})).first()
    return None if found is None else _row(found)


async def by_key(session: AsyncSession, user_id: UUID, key: str) -> Row | None:
    found = (await session.execute(_BY_KEY, {"user_id": user_id, "key": key})).first()
    return None if found is None else _row(found)


async def previous_question_ids(
    session: AsyncSession, user_id: UUID, concept_id: UUID
) -> frozenset[UUID]:
    """The questions of the concept's latest verification that had any."""
    found = (
        await session.execute(_PREVIOUS, {"user_id": user_id, "concept_id": concept_id})
    ).first()
    return frozenset() if found is None else frozenset(found.question_ids)


async def drop_open(session: AsyncSession, user_id: UUID, concept_id: UUID, now: datetime) -> None:
    await session.execute(_DROP_OPEN, {"user_id": user_id, "concept_id": concept_id, "now": now})


async def set_status(
    session: AsyncSession,
    user_id: UUID,
    verification_id: UUID,
    *,
    status: str,
    question_ids: list[UUID],
    now: datetime,
) -> None:
    await session.execute(
        _SET,
        {
            "id": verification_id,
            "user_id": user_id,
            "status": status,
            "question_ids": question_ids,
            "now": now,
        },
    )


async def answered(
    session: AsyncSession, user_id: UUID, question_ids: list[UUID], since: datetime
) -> set[UUID]:
    result = await session.execute(
        _ANSWERED, {"user_id": user_id, "ids": question_ids, "since": since}
    )
    return {r.question_id for r in result}


async def last_answer_at(
    session: AsyncSession, user_id: UUID, question_ids: list[UUID], since: datetime
) -> datetime | None:
    """When the learner last answered one of the questions (since `since`), or None."""
    found: datetime | None = await session.scalar(
        _LAST_ANSWER, {"user_id": user_id, "ids": question_ids, "since": since}
    )
    return found


async def lock_concept(session: AsyncSession, user_id: UUID, concept_id: UUID) -> None:
    """Hold a transaction-long lock for (user, concept), so two starts cannot interleave."""
    await session.execute(_LOCK, {"name": f"verification:{user_id}:{concept_id}"})
