"""SQL for `check_answers` and `pending_grades`, and the read of a question's key and rubric.

Everything runs under the caller's `user_tx` (row-level security) and also filters by user. The
key and rubric are read here for grading only; `learning.service.serve_questions` never returns
them.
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

from synapse.learning.core.questions import Kind

_QUESTION: Final = text(
    """
    SELECT id, concept_id, kind, stem, options, answer_index, rubric
    FROM questions WHERE id = :id AND status = 'checked'
    """
)
_INSERT_ANSWER: Final = text(
    """
    INSERT INTO check_answers
        (id, user_id, question_id, concept_id, kind, selected_index, answer_text, grade,
         rubric_version, grader_prompt_id, grader_model, passed, evidence_seq, idempotency_key,
         created_at)
    VALUES
        (:id, :user_id, :question_id, :concept_id, :kind, :selected_index, :answer_text,
         CAST(:grade AS jsonb), :rubric_version, :grader_prompt_id, :grader_model, :passed,
         :evidence_seq, :key, :now)
    ON CONFLICT (user_id, idempotency_key) DO NOTHING RETURNING id
    """
)
_ANSWER_BY_KEY: Final = text(
    "SELECT id, passed, rubric_version FROM check_answers"
    " WHERE user_id = :user_id AND idempotency_key = :key"
)
_ANSWER: Final = text(
    "SELECT id, kind, passed, rubric_version, grade FROM check_answers"
    " WHERE id = :id AND user_id = :user_id"
)
_INSERT_PENDING: Final = text(
    """
    INSERT INTO pending_grades
        (id, user_id, question_id, concept_id, answer_text, idempotency_key, status, attempts,
         next_attempt_at, error_code, traceparent, request_id, created_at)
    VALUES
        (:id, :user_id, :question_id, :concept_id, :answer_text, :key, 'pending', 0,
         :next_attempt_at, :error_code, :traceparent, :request_id, :now)
    ON CONFLICT (user_id, idempotency_key) DO NOTHING RETURNING id
    """
)
_PENDING_BY_KEY: Final = text(
    "SELECT id, status FROM pending_grades WHERE user_id = :user_id AND idempotency_key = :key"
)
_PENDING: Final = text(
    """
    SELECT id, question_id, concept_id, answer_text, idempotency_key, attempts, status,
        created_at
    FROM pending_grades WHERE id = :id AND user_id = :user_id
    """
)
_PENDING_LOCK: Final = text(
    "SELECT id FROM pending_grades WHERE id = :id AND user_id = :user_id AND status = 'pending'"
    " AND next_attempt_at <= :now FOR UPDATE SKIP LOCKED"
)
_RETRY_LATER: Final = text(
    """
    UPDATE pending_grades SET attempts = attempts + 1, next_attempt_at = :next_attempt_at,
        error_code = :error_code
    WHERE id = :id AND user_id = :user_id AND status = 'pending'
    """
)
_SETTLE_PENDING: Final = text(
    """
    UPDATE pending_grades SET status = :status, error_code = :error_code, ended_at = :now,
        attempts = attempts + 1
    WHERE id = :id AND user_id = :user_id AND status = 'pending'
    """
)
_DUE: Final = text(
    "SELECT id, user_id FROM due_pending_grades WHERE next_attempt_at <= :now"
    " ORDER BY next_attempt_at LIMIT :limit"
)
# The grade of a free-text answer, never its words. Newest first and capped, so a long history
# costs one bounded read.
_GRADED_POINTS: Final = text(
    """
    SELECT concept_id, question_id, grade FROM check_answers
    WHERE user_id = :user_id AND concept_id = ANY(:ids) AND kind = 'free_text'
        AND grade IS NOT NULL
    ORDER BY created_at DESC, id DESC LIMIT :limit
    """
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))


@dataclass(frozen=True, slots=True)
class QuestionForGrading:
    id: UUID
    concept_id: UUID
    kind: Kind
    stem: str
    options: tuple[str, ...]
    answer_index: int | None
    rubric: tuple[dict[str, str], ...]


@dataclass(frozen=True, slots=True)
class Pending:
    id: UUID
    question_id: UUID
    concept_id: UUID
    answer_text: str
    idempotency_key: str
    attempts: int
    status: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class StoredAnswer:
    id: UUID
    kind: Kind
    passed: bool
    rubric_version: str | None
    grade: list[dict[str, Any]] | None


async def question(session: AsyncSession, question_id: UUID) -> QuestionForGrading | None:
    row = (await session.execute(_QUESTION, {"id": question_id})).first()
    if row is None:
        return None
    return QuestionForGrading(
        row.id,
        row.concept_id,
        row.kind,
        row.stem,
        tuple(row.options or ()),
        row.answer_index,
        tuple(row.rubric or ()),
    )


async def insert_answer(
    session: AsyncSession,
    *,
    answer_id: UUID,
    user_id: UUID,
    question_id: UUID,
    concept_id: UUID,
    kind: Kind,
    selected_index: int | None,
    answer_text: str | None,
    grade: Sequence[dict[str, Any]] | None,
    rubric_version: str | None,
    grader_prompt_id: str | None,
    grader_model: str | None,
    passed: bool,
    evidence_seq: int | None,
    key: str,
    now: datetime,
) -> bool:
    """True when the row was written; false when the key was used before."""
    row = await session.scalar(
        _INSERT_ANSWER,
        {
            "id": answer_id,
            "user_id": user_id,
            "question_id": question_id,
            "concept_id": concept_id,
            "kind": kind,
            "selected_index": selected_index,
            "answer_text": answer_text,
            "grade": None if grade is None else json.dumps(list(grade)),
            "rubric_version": rubric_version,
            "grader_prompt_id": grader_prompt_id,
            "grader_model": grader_model,
            "passed": passed,
            "evidence_seq": evidence_seq,
            "key": key,
            "now": now,
        },
    )
    return row is not None


async def answer_by_key(
    session: AsyncSession, user_id: UUID, key: str
) -> tuple[UUID, bool, str | None] | None:
    row = (await session.execute(_ANSWER_BY_KEY, {"user_id": user_id, "key": key})).first()
    return None if row is None else (row.id, row.passed, row.rubric_version)


async def answer(session: AsyncSession, user_id: UUID, answer_id: UUID) -> StoredAnswer | None:
    row = (await session.execute(_ANSWER, {"id": answer_id, "user_id": user_id})).first()
    if row is None:
        return None
    return StoredAnswer(row.id, row.kind, row.passed, row.rubric_version, row.grade)


async def insert_pending(
    session: AsyncSession,
    *,
    pending_id: UUID,
    user_id: UUID,
    question_id: UUID,
    concept_id: UUID,
    answer_text: str,
    key: str,
    next_attempt_at: datetime,
    error_code: str,
    traceparent: str | None,
    request_id: str | None,
    now: datetime,
) -> bool:
    row = await session.scalar(
        _INSERT_PENDING,
        {
            "id": pending_id,
            "user_id": user_id,
            "question_id": question_id,
            "concept_id": concept_id,
            "answer_text": answer_text,
            "key": key,
            "next_attempt_at": next_attempt_at,
            "error_code": error_code,
            "traceparent": traceparent,
            "request_id": request_id,
            "now": now,
        },
    )
    return row is not None


async def pending_by_key(session: AsyncSession, user_id: UUID, key: str) -> tuple[UUID, str] | None:
    row = (await session.execute(_PENDING_BY_KEY, {"user_id": user_id, "key": key})).first()
    return None if row is None else (row.id, row.status)


async def pending(session: AsyncSession, user_id: UUID, pending_id: UUID) -> Pending | None:
    row = (await session.execute(_PENDING, {"id": pending_id, "user_id": user_id})).first()
    if row is None:
        return None
    return Pending(
        row.id,
        row.question_id,
        row.concept_id,
        row.answer_text,
        row.idempotency_key,
        row.attempts,
        row.status,
        row.created_at,
    )


async def lock_due(session: AsyncSession, user_id: UUID, pending_id: UUID, now: datetime) -> bool:
    """Lock a pending row that is due; false when it is not, or another sweeper has it."""
    row = await session.scalar(_PENDING_LOCK, {"id": pending_id, "user_id": user_id, "now": now})
    return row is not None


async def retry_later(
    session: AsyncSession,
    user_id: UUID,
    pending_id: UUID,
    *,
    next_attempt_at: datetime,
    error_code: str,
) -> None:
    await session.execute(
        _RETRY_LATER,
        {
            "id": pending_id,
            "user_id": user_id,
            "next_attempt_at": next_attempt_at,
            "error_code": error_code,
        },
    )


async def settle_pending(
    session: AsyncSession,
    user_id: UUID,
    pending_id: UUID,
    *,
    status: str,
    error_code: str | None,
    now: datetime,
) -> None:
    await session.execute(
        _SETTLE_PENDING,
        {
            "id": pending_id,
            "user_id": user_id,
            "status": status,
            "error_code": error_code,
            "now": now,
        },
    )


async def due_ids(session: AsyncSession, now: datetime, limit: int) -> list[tuple[UUID, UUID]]:
    """(pending id, user id) pairs, read from the id-only view with the scheduler role."""
    return [
        (row.id, row.user_id) for row in await session.execute(_DUE, {"now": now, "limit": limit})
    ]


async def graded_points(
    session: AsyncSession, user_id: UUID, concept_ids: Sequence[UUID], limit: int
) -> list[tuple[UUID, UUID, list[dict[str, Any]]]]:
    """(concept, question, per-key-point grade) of the user's newest free-text answers on those
    concepts, oldest first. Only grades: the answer text is not selected."""
    result = await session.execute(
        _GRADED_POINTS, {"user_id": user_id, "ids": list(concept_ids), "limit": limit}
    )
    return [(row.concept_id, row.question_id, row.grade) for row in reversed(result.all())]
