"""SQL for `user_topics`, the topics a user typed. Every query filters by the user (AD-6)."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import ARRAY, bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

_INSERT: Final = text(
    """
    INSERT INTO user_topics
        (id, user_id, raw_text, concept_id, status, senses, policy_version, prompt_id, model,
         created_at)
    VALUES (:id, :user_id, :raw_text, :concept_id, :status, :senses, :policy_version,
            :prompt_id, :model, :now)
    """
).bindparams(bindparam("senses", type_=JSONB(none_as_null=True)))
_GET: Final = text(
    "SELECT id, raw_text, concept_id, status, senses, prompt_id, model, shown_depth"
    " FROM user_topics WHERE id = :id AND user_id = :user_id"
)
_GET_MANY: Final = text(
    "SELECT id, raw_text, concept_id, status, senses, prompt_id, model, shown_depth"
    " FROM user_topics WHERE id = ANY(:ids) AND user_id = :user_id"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_RESOLVE: Final = text(
    """
    UPDATE user_topics SET concept_id = :concept_id, status = 'resolved', senses = NULL
    WHERE id = :id AND user_id = :user_id AND status = 'needs_sense' RETURNING id
    """
)


_CALIBRATE: Final = text(
    """
    UPDATE user_topics SET calibration = :calibration, shown_depth = :shown_depth
    WHERE id = :id AND user_id = :user_id AND status = 'resolved' RETURNING id
    """
).bindparams(bindparam("calibration", type_=JSONB))
# The learner's newest calibrated topic that holds the concept: the topic's own concept, or any
# concept on the stored base map of it. An empty answer set (calibration skipped) counts as none.
# `same` is the concept and every older id merged into it (stored ids can still be old ones).
_CALIBRATION_FOR: Final = text(
    """
    WITH RECURSIVE same(id) AS (
        SELECT CAST(:concept_id AS uuid)
        UNION
        SELECT a.old_id FROM concept_aliases a JOIN same s ON a.new_id = s.id
    )
    SELECT ut.calibration FROM user_topics ut
    WHERE ut.user_id = :user_id AND ut.status = 'resolved'
        AND ut.calibration IS NOT NULL AND ut.calibration <> '{}'::jsonb
        AND (ut.concept_id IN (SELECT id FROM same) OR EXISTS (
            SELECT 1 FROM base_maps bm
            JOIN base_map_nodes n ON n.base_map_id = bm.id
            WHERE bm.root_concept_id = ut.concept_id AND n.concept_id IN (SELECT id FROM same)))
    ORDER BY ut.created_at DESC, ut.id DESC LIMIT 1
    """
)


@dataclass(frozen=True, slots=True)
class TopicRow:
    id: UUID
    raw_text: str
    concept_id: UUID | None
    status: str
    senses: list[dict[str, Any]] | None
    prompt_id: str
    model: str
    shown_depth: int | None = None  # None until the learner answers or skips calibration


async def insert(
    session: AsyncSession,
    *,
    topic_id: UUID,
    user_id: UUID,
    raw_text: str,
    concept_id: UUID | None,
    senses: list[dict[str, str]] | None,
    policy_version: str,
    prompt_id: str,
    model: str,
    now: datetime,
) -> None:
    await session.execute(
        _INSERT,
        {
            "id": topic_id,
            "user_id": user_id,
            "raw_text": raw_text,
            "concept_id": concept_id,
            "status": "resolved" if concept_id is not None else "needs_sense",
            "senses": senses,
            "policy_version": policy_version,
            "prompt_id": prompt_id,
            "model": model,
            "now": now,
        },
    )


async def get(session: AsyncSession, topic_id: UUID, user_id: UUID) -> TopicRow | None:
    row = (await session.execute(_GET, {"id": topic_id, "user_id": user_id})).first()
    if row is None:
        return None
    return _topic_row(row)


async def get_many(session: AsyncSession, topic_ids: list[UUID], user_id: UUID) -> list[TopicRow]:
    """The caller's topics among `topic_ids`, in one read. Other users' ids are left out."""
    if not topic_ids:
        return []
    result = await session.execute(_GET_MANY, {"ids": topic_ids, "user_id": user_id})
    return [_topic_row(row) for row in result]


def _topic_row(row: Any) -> TopicRow:
    return TopicRow(
        row.id,
        row.raw_text,
        row.concept_id,
        row.status,
        row.senses,
        row.prompt_id,
        row.model,
        row.shown_depth,
    )


async def resolve(session: AsyncSession, topic_id: UUID, user_id: UUID, concept_id: UUID) -> bool:
    """Set the chosen concept. False when the topic was not waiting for a choice."""
    result = await session.execute(
        _RESOLVE, {"id": topic_id, "user_id": user_id, "concept_id": concept_id}
    )
    return result.first() is not None


async def calibrate(
    session: AsyncSession,
    topic_id: UUID,
    user_id: UUID,
    answers: dict[str, str],
    shown_depth: int,
) -> bool:
    """Save the answers (empty: skipped) and their depth. False when the topic is not resolved."""
    result = await session.execute(
        _CALIBRATE,
        {"id": topic_id, "user_id": user_id, "calibration": answers, "shown_depth": shown_depth},
    )
    return result.first() is not None


async def calibration_for_concept(
    session: AsyncSession, user_id: UUID, concept_id: UUID
) -> dict[str, str] | None:
    """The calibration answers (option ids) of the user's newest calibrated topic that holds the
    concept; None when there is none."""
    row = (
        await session.execute(_CALIBRATION_FOR, {"user_id": user_id, "concept_id": concept_id})
    ).first()
    return None if row is None else {str(k): str(v) for k, v in row.calibration.items()}


_RESOLVED_LIST: Final = text(
    "SELECT id, concept_id, created_at FROM ("
    " SELECT DISTINCT ON (concept_id) id, concept_id, created_at FROM user_topics"
    " WHERE user_id = :user_id AND status = 'resolved'"
    " ORDER BY concept_id, created_at DESC, id DESC) newest"
    " ORDER BY created_at DESC, id DESC LIMIT :limit"
)


@dataclass(frozen=True, slots=True)
class ResolvedTopic:
    id: UUID
    concept_id: UUID
    created_at: datetime


async def resolved_newest_first(
    session: AsyncSession, user_id: UUID, limit: int
) -> list[ResolvedTopic]:
    """The user's topics that have a meaning, newest first, one per concept (the newest wins)."""
    result = await session.execute(_RESOLVED_LIST, {"user_id": user_id, "limit": limit})
    return [ResolvedTopic(r.id, r.concept_id, r.created_at) for r in result]
