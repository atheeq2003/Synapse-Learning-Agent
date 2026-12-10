"""Retract a checked question: its key was wrong after use (`synapse questions retract`).

The question is set `rejected` (a review item: it is never served again) by the content role, which
owns shared questions. Then, for each learner with evidence on it, the maintenance role writes a
`question_retracted` event through `record_evidence`; the learner's standings and flags are rebuilt
from the log, and the answers to that question add nothing. The operator's audit row is written by
the command (`cli.main`), not here.

Each step is its own transaction. A retry after a failure finds the question already rejected and
carries on with the learners still to do: the retraction event has a fixed idempotency key, so a
learner done twice gets one event.
"""

from datetime import datetime
from typing import Final
from uuid import UUID

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.errors import NotFoundError
from synapse.learning import repository, service
from synapse.platform.db import ContentDatabase, MaintDatabase

log = structlog.get_logger("synapse.learning")

# Shared questions only (`owner_user_id IS NULL`). Reads the concept, then sets the status.
_SHARED_CONCEPT: Final = text(
    "SELECT concept_id FROM questions WHERE id = :id AND owner_user_id IS NULL"
)
_REJECT: Final = text(
    "UPDATE questions SET status = 'rejected' WHERE id = :id AND owner_user_id IS NULL"
)


async def _reject(session: AsyncSession, question_id: UUID) -> UUID:
    """Set the question `rejected` and return its concept. 404 for a question that is not shared
    or does not exist."""
    concept_id = await session.scalar(_SHARED_CONCEPT, {"id": question_id})
    if concept_id is None:
        raise NotFoundError
    await session.execute(_REJECT, {"id": question_id})
    return UUID(str(concept_id))


async def retract(
    content_db: ContentDatabase,
    maint_db: MaintDatabase,
    question_id: UUID,
    *,
    now: datetime,
) -> int:
    """Reject the question and replay each learner with evidence on it. Returns how many learners
    were replayed. Raises `NotFoundError` for an id that is not a shared question."""
    async with content_db.content_tx() as content:
        concept_id = await _reject(content.session, question_id)
    async with maint_db.system_tx() as system:
        learners = await repository.question_users(system.session, question_id)
    for user_id in learners:
        async with maint_db.maint_tx(user_id) as uow:
            await service.record_evidence(
                uow,
                service.QuestionRetracted(
                    concept_id=concept_id,
                    question_id=question_id,
                    idempotency_key=f"retract:{question_id}",
                    occurred_at=now,
                ),
                now=now,
            )
    log.info("question_retracted", learners=len(learners))
    return len(learners)
