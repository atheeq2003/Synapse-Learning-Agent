"""SQL for `explain_backs`, and the read of a concept's rubrics for explain-back grading.

Everything runs under the caller's `user_tx` (row-level security) and also filters by user. The
rubric is read here for grading only; it is never sent to the learner.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_RUBRICS: Final = text(
    """
    SELECT rubric FROM questions
    WHERE concept_id = :concept AND status = 'checked' AND kind = 'free_text'
    ORDER BY created_at, id
    """
)
_INSERT: Final = text(
    """
    INSERT INTO explain_backs
        (id, user_id, concept_id, idempotency_key, answer_text, grade, passed, grader_prompt_id,
         grader_model, evidence_seq, created_at)
    VALUES
        (:id, :user_id, :concept_id, :key, :answer_text, CAST(:grade AS jsonb), :passed,
         :grader_prompt_id, :grader_model, :evidence_seq, :now)
    ON CONFLICT (user_id, idempotency_key) DO NOTHING RETURNING id
    """
)
_BY_KEY: Final = text(
    """
    SELECT id, concept_id, grade, passed FROM explain_backs
    WHERE user_id = :user_id AND idempotency_key = :key
    """
)


@dataclass(frozen=True, slots=True)
class Stored:
    id: UUID
    concept_id: UUID
    grade: list[dict[str, object]]
    passed: bool


async def rubrics(session: AsyncSession, concept_id: UUID) -> list[list[dict[str, str]]]:
    """Every rubric of the concept's checked free-text questions that the caller may see."""
    result = await session.execute(_RUBRICS, {"concept": concept_id})
    return [list(row.rubric or ()) for row in result]


async def insert(
    session: AsyncSession,
    *,
    explain_id: UUID,
    user_id: UUID,
    concept_id: UUID,
    key: str,
    answer_text: str,
    grade: Sequence[dict[str, object]],
    passed: bool,
    grader_prompt_id: str,
    grader_model: str,
    evidence_seq: int,
    now: datetime,
) -> bool:
    """Store one graded explanation. False when the key was used first (nothing is written)."""
    stored = await session.scalar(
        _INSERT,
        {
            "id": explain_id,
            "user_id": user_id,
            "concept_id": concept_id,
            "key": key,
            "answer_text": answer_text,
            "grade": json.dumps(list(grade)),
            "passed": passed,
            "grader_prompt_id": grader_prompt_id,
            "grader_model": grader_model,
            "evidence_seq": evidence_seq,
            "now": now,
        },
    )
    return stored is not None


async def by_key(session: AsyncSession, user_id: UUID, key: str) -> Stored | None:
    row = (await session.execute(_BY_KEY, {"user_id": user_id, "key": key})).first()
    if row is None:
        return None
    return Stored(row.id, row.concept_id, list(row.grade), row.passed)
