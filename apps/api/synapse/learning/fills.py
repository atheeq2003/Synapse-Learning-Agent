"""SQL for `question_fills` (the job rows) and `questions` (the bank).

Reads work in any unit of work. The app role may insert a fill row (serving a question when the
stock is low); every other write is the content role's, and shared questions only. The
scheduler role reads the id-only `pending_jobs` view.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.learning.core.questions import Kind, Level, Question, Status

# The key's number counts earlier fills of the concept, so a fill after a failure is a new job.
# A clash on the key or on the one-running index writes nothing. `:every_fill` makes any earlier
# fill block the new one (the after-commit hook); otherwise only a running fill, or one that began
# after `:cutoff`, does (low stock).
_INSERT_FILL: Final = text(
    """
    INSERT INTO question_fills
        (id, concept_id, status, idempotency_key, lease_until, traceparent, request_id,
         created_at)
    SELECT :id, CAST(:concept AS uuid), 'running',
           'fill:' || CAST(:concept AS text) || ':'
               || (SELECT count(*) FROM question_fills WHERE concept_id = CAST(:concept AS uuid)),
           :lease_until, :traceparent, :request_id, :now
    WHERE NOT EXISTS (
        SELECT 1 FROM question_fills
        WHERE concept_id = CAST(:concept AS uuid)
          AND (:every_fill OR status = 'running' OR created_at > :cutoff)
    )
    ON CONFLICT DO NOTHING RETURNING id
    """
)
_CLAIM: Final = text(
    """
    UPDATE question_fills SET lease_token = :token, lease_until = :lease_until
    WHERE id = :id AND status = 'running' AND (lease_token IS NULL OR lease_until < :now)
    RETURNING concept_id
    """
)
_RELEASE: Final = text(
    """
    UPDATE question_fills SET lease_token = NULL, lease_until = :lease_until
    WHERE id = :id AND status = 'running' AND lease_token = :token RETURNING id
    """
)
_FENCE: Final = text(
    """
    SELECT id FROM question_fills
    WHERE id = :id AND status = 'running' AND lease_token = :token AND lease_until > :now
    FOR UPDATE
    """
)
_DONE: Final = text(
    """
    UPDATE question_fills SET status = 'done', ended_at = :now
    WHERE id = :id AND status = 'running' AND lease_token = :token AND lease_until > :now
    RETURNING id
    """
)
_FAIL: Final = text(
    """
    UPDATE question_fills SET status = 'failed', error_code = :code, ended_at = :now
    WHERE id = :id AND status = 'running' AND lease_token = :token RETURNING id
    """
)
_FAIL_EXPIRED: Final = text(
    """
    UPDATE question_fills SET status = 'failed', error_code = 'lease_expired', ended_at = :now
    WHERE id = :id AND status = 'running' AND lease_until < :now RETURNING id
    """
)
_EXPIRED: Final = text(
    "SELECT id FROM pending_jobs WHERE kind = 'question_fill' AND lease_until < :now"
    " ORDER BY lease_until LIMIT :limit"
)
_HAS_ANY: Final = text(
    "SELECT EXISTS (SELECT 1 FROM question_fills WHERE concept_id = :concept)"
    " OR EXISTS (SELECT 1 FROM questions WHERE concept_id = :concept)"
)
_FILL_STATE: Final = text("SELECT status, error_code FROM question_fills WHERE id = :id")
_INSERT_QUESTION: Final = text(
    """
    INSERT INTO questions
        (id, concept_id, owner_user_id, fill_id, status, level, kind, stem, options, answer_index,
         rubric, key_point_ids, prompt_id, model, created_at)
    VALUES
        (:id, :concept, NULL, :fill, 'draft', :level, :kind, :stem, CAST(:options AS jsonb),
         :answer_index, CAST(:rubric AS jsonb), :key_point_ids, :prompt_id, :model, :now)
    """
)
# Only a draft changes, so a repeated check never flips a settled question.
_SET_STATUS: Final = text(
    """
    UPDATE questions SET status = :status, check_prompt_id = :check_prompt_id,
        check_model = :check_model, checked_at = :now
    WHERE id = :id AND status = 'draft' AND owner_user_id IS NULL RETURNING id
    """
)
_DRAFTS: Final = text(
    """
    SELECT id, kind, stem, options, answer_index FROM questions
    WHERE fill_id = :fill AND status = 'draft' ORDER BY created_at, id
    """
)
_FILL_COUNT: Final = text("SELECT count(*) FROM questions WHERE fill_id = :fill")
_KEY_POINTS: Final = text(
    "SELECT DISTINCT unnest(key_point_ids) AS key_point_id FROM questions"
    " WHERE concept_id = :concept AND status <> 'rejected' ORDER BY 1 LIMIT 40"
)
_CHECKED_COUNT: Final = text(
    "SELECT count(*) FROM questions WHERE concept_id = :concept AND status = 'checked'"
)
_BANK: Final = text(
    """
    SELECT id, concept_id, status, level, kind, key_point_ids FROM questions
    WHERE concept_id = :concept AND status = 'checked' ORDER BY created_at, id
    """
)
_BANKS: Final = text(
    """
    SELECT id, concept_id, status, level, kind, key_point_ids FROM questions
    WHERE concept_id = ANY(:ids) AND status = 'checked' ORDER BY created_at, id
    """
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_WITH_CHECKED: Final = text(
    "SELECT DISTINCT concept_id FROM questions WHERE concept_id = ANY(:ids)"
    " AND status = 'checked' AND kind = 'mcq'"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_WITH_CHECKED_ANY: Final = text(
    "SELECT DISTINCT concept_id FROM questions WHERE concept_id = ANY(:ids) AND status = 'checked'"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_SERVED: Final = text(
    "SELECT id, stem, options FROM questions WHERE id = ANY(:ids) AND status = 'checked'"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))


@dataclass(frozen=True, slots=True)
class Draft:
    id: UUID
    kind: Kind
    stem: str
    options: tuple[str, ...]
    answer_index: int | None


@dataclass(frozen=True, slots=True)
class NewQuestion:
    id: UUID
    level: Level
    kind: Kind
    stem: str
    options: Sequence[str] | None
    answer_index: int | None
    rubric: Sequence[dict[str, str]]
    key_point_ids: Sequence[str]


@dataclass(frozen=True, slots=True)
class Stem:
    id: UUID
    stem: str
    options: tuple[str, ...]


async def insert_fill(
    session: AsyncSession,
    *,
    fill_id: UUID,
    concept_id: UUID,
    lease_until: datetime,
    traceparent: str | None,
    request_id: str | None,
    now: datetime,
    every_fill: bool,
    cutoff: datetime,
) -> bool:
    """True when the row was written; false when a fill already stands in the way."""
    row = await session.scalar(
        _INSERT_FILL,
        {
            "id": fill_id,
            "concept": concept_id,
            "lease_until": lease_until,
            "traceparent": traceparent,
            "request_id": request_id,
            "now": now,
            "every_fill": every_fill,
            "cutoff": cutoff,
        },
    )
    return row is not None


async def has_any(session: AsyncSession, concept_id: UUID) -> bool:
    """True when the concept has a fill or a question, however it ended."""
    return bool(await session.scalar(_HAS_ANY, {"concept": concept_id}))


async def claim(
    session: AsyncSession, fill_id: UUID, token: UUID, lease_until: datetime, now: datetime
) -> UUID | None:
    """Take a running fill that is untaken or whose holder's lease ran out. The concept id, or
    None when the fill is done, failed or held by a live lease."""
    return await session.scalar(  # type: ignore[no-any-return]
        _CLAIM, {"id": fill_id, "token": token, "lease_until": lease_until, "now": now}
    )


async def release(session: AsyncSession, fill_id: UUID, token: UUID, lease_until: datetime) -> bool:
    row = await session.scalar(
        _RELEASE, {"id": fill_id, "token": token, "lease_until": lease_until}
    )
    return row is not None


async def hold(session: AsyncSession, fill_id: UUID, token: UUID, now: datetime) -> bool:
    """Lock the row if this worker still owns an unexpired lease (the store's fence)."""
    return await session.scalar(_FENCE, {"id": fill_id, "token": token, "now": now}) is not None


async def mark_done(session: AsyncSession, fill_id: UUID, token: UUID, now: datetime) -> bool:
    return await session.scalar(_DONE, {"id": fill_id, "token": token, "now": now}) is not None


async def mark_failed(
    session: AsyncSession, fill_id: UUID, token: UUID, code: str, now: datetime
) -> bool:
    row = await session.scalar(_FAIL, {"id": fill_id, "token": token, "code": code, "now": now})
    return row is not None


async def fail_expired(session: AsyncSession, fill_id: UUID, now: datetime) -> bool:
    return await session.scalar(_FAIL_EXPIRED, {"id": fill_id, "now": now}) is not None


async def expired_ids(session: AsyncSession, now: datetime, limit: int) -> list[UUID]:
    return [row.id for row in await session.execute(_EXPIRED, {"now": now, "limit": limit})]


async def fill_state(session: AsyncSession, fill_id: UUID) -> tuple[str, str | None] | None:
    row = (await session.execute(_FILL_STATE, {"id": fill_id})).first()
    return None if row is None else (row.status, row.error_code)


async def insert_drafts(
    session: AsyncSession,
    *,
    fill_id: UUID,
    concept_id: UUID,
    questions: Sequence[NewQuestion],
    prompt_id: str,
    model: str,
    now: datetime,
) -> None:
    for q in questions:
        params: dict[str, Any] = {
            "id": q.id,
            "concept": concept_id,
            "fill": fill_id,
            "level": q.level,
            "kind": q.kind,
            "stem": q.stem,
            "options": None if q.options is None else json.dumps(list(q.options)),
            "answer_index": q.answer_index,
            "rubric": json.dumps(list(q.rubric)),
            "key_point_ids": list(q.key_point_ids),
            "prompt_id": prompt_id,
            "model": model,
            "now": now,
        }
        await session.execute(_INSERT_QUESTION, params)


async def fill_question_count(session: AsyncSession, fill_id: UUID) -> int:
    return int(await session.scalar(_FILL_COUNT, {"fill": fill_id}) or 0)


async def drafts(session: AsyncSession, fill_id: UUID) -> list[Draft]:
    result = await session.execute(_DRAFTS, {"fill": fill_id})
    return [Draft(r.id, r.kind, r.stem, tuple(r.options or ()), r.answer_index) for r in result]


async def settle(
    session: AsyncSession,
    question_id: UUID,
    status: Status,
    *,
    check_prompt_id: str | None,
    check_model: str | None,
    now: datetime,
) -> bool:
    """Move a draft to `checked` or `rejected`. False when it was no longer a draft."""
    row = await session.scalar(
        _SET_STATUS,
        {
            "id": question_id,
            "status": status,
            "check_prompt_id": check_prompt_id,
            "check_model": check_model,
            "now": now,
        },
    )
    return row is not None


async def existing_key_points(session: AsyncSession, concept_id: UUID) -> list[str]:
    result = await session.execute(_KEY_POINTS, {"concept": concept_id})
    return [row.key_point_id for row in result]


async def checked_stock(session: AsyncSession, concept_id: UUID) -> int:
    return int(await session.scalar(_CHECKED_COUNT, {"concept": concept_id}) or 0)


async def bank(session: AsyncSession, concept_id: UUID) -> list[Question]:
    """The checked questions of a concept that the caller may see (row-level security)."""
    result = await session.execute(_BANK, {"concept": concept_id})
    return [
        Question(r.id, r.concept_id, r.status, r.level, r.kind, tuple(r.key_point_ids))
        for r in result
    ]


async def banks(session: AsyncSession, concept_ids: Sequence[UUID]) -> dict[UUID, list[Question]]:
    """The checked questions of each concept, in one read (row-level security applies)."""
    grouped: dict[UUID, list[Question]] = {concept_id: [] for concept_id in concept_ids}
    if not grouped:
        return grouped
    result = await session.execute(_BANKS, {"ids": list(grouped)})
    for r in result:
        grouped[r.concept_id].append(
            Question(r.id, r.concept_id, r.status, r.level, r.kind, tuple(r.key_point_ids))
        )
    return grouped


async def stems(session: AsyncSession, ids: Sequence[UUID]) -> dict[UUID, Stem]:
    """What a learner sees of checked questions: the stem and options, never the key."""
    result = await session.execute(_SERVED, {"ids": list(ids)})
    return {r.id: Stem(r.id, r.stem, tuple(r.options or ())) for r in result}


async def concepts_with_checked(
    session: AsyncSession, ids: Sequence[UUID], *, mcq_only: bool
) -> set[UUID]:
    """Which of the concepts have a checked question the caller may be served: a multiple-choice
    one only when `mcq_only` (grading cannot run), else any checked question."""
    if not ids:
        return set()
    query = _WITH_CHECKED if mcq_only else _WITH_CHECKED_ANY
    result = await session.execute(query, {"ids": list(ids)})
    return {r.concept_id for r in result}


async def concepts_with_checked_mcq(session: AsyncSession, ids: Sequence[UUID]) -> set[UUID]:
    """Which of the concepts have at least one checked multiple-choice question."""
    if not ids:
        return set()
    result = await session.execute(_WITH_CHECKED, {"ids": list(ids)})
    return {r.concept_id for r in result}
