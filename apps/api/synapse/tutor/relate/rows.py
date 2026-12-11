"""SQL for `relate_plans`: one row per learner, concept, graph version and config version.

The row is the job: it is queued in the request that opened the thread, claimed by the
worker with a lease, and settled once, in one statement. Every statement is run by the owner's
user-scoped transaction except `owner_of`, which reads the id-only view the scheduler may see.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_INSERT: Final = text(
    """
    INSERT INTO relate_plans (id, user_id, concept_id, graph_version, config_version, status,
                              attempts, traceparent, request_id, created_at, updated_at)
    VALUES (:id, :user_id, :concept_id, :graph_version, :config_version, 'queued',
            0, :traceparent, :request_id, :now, :now)
    ON CONFLICT (user_id, concept_id, graph_version, config_version) DO NOTHING
    RETURNING id
    """
)
_OWNER: Final = text("SELECT user_id FROM open_relate_plans WHERE id = :id")
_CLAIM: Final = text(
    """
    UPDATE relate_plans
       SET status = 'running', attempts = attempts + 1, updated_at = :now
     WHERE id = :id AND user_id = :user_id
       AND (status = 'queued' OR (status = 'running' AND updated_at < :stale_before))
    RETURNING concept_id, graph_version, config_version
    """
)
_SETTLE: Final = text(
    """
    UPDATE relate_plans
       SET status = 'done', kind = :kind, anchor_concept_id = :anchor_concept_id,
           source_message_id = :source_message_id, bridge_text = :bridge_text,
           prompt_versions = CAST(:prompt_versions AS jsonb), model = :model, reason = :reason,
           updated_at = :now
     WHERE id = :id AND user_id = :user_id AND status = 'running'
    RETURNING id
    """
)
_RELEASE: Final = text(
    """
    UPDATE relate_plans SET status = 'queued', updated_at = :now
     WHERE id = :id AND user_id = :user_id AND status = 'running'
    """
)
_LATEST: Final = text(
    """
    SELECT kind, anchor_concept_id, source_message_id, bridge_text, model, reason
      FROM relate_plans
     WHERE user_id = :user_id AND concept_id = :concept_id AND status = 'done'
     ORDER BY updated_at DESC
     LIMIT 1
    """
)


async def insert_queued(
    session: AsyncSession,
    *,
    plan_id: UUID,
    user_id: UUID,
    concept_id: UUID,
    graph_version: int,
    config_version: int,
    traceparent: str | None,
    request_id: str | None,
    now: datetime,
) -> bool:
    """Queue the plan. False when this learner already has one for the same key (no new job)."""
    found = await session.scalar(
        _INSERT,
        {
            "id": plan_id,
            "user_id": user_id,
            "concept_id": concept_id,
            "graph_version": graph_version,
            "config_version": config_version,
            "traceparent": traceparent,
            "request_id": request_id,
            "now": now,
        },
    )
    return found is not None


async def owner_of(session: AsyncSession, plan_id: UUID) -> UUID | None:
    value: UUID | None = await session.scalar(_OWNER, {"id": plan_id})
    return value


class Claimed:
    __slots__ = ("concept_id", "config_version", "graph_version")

    def __init__(self, concept_id: UUID, graph_version: int, config_version: int) -> None:
        self.concept_id = concept_id
        self.graph_version = graph_version
        self.config_version = config_version


async def claim(
    session: AsyncSession,
    user_id: UUID,
    plan_id: UUID,
    *,
    now: datetime,
    stale_before: datetime,
) -> Claimed | None:
    """Take a queued plan, or a running one whose lease has run out. None when the plan is done
    or another run holds it."""
    row = (
        await session.execute(
            _CLAIM,
            {"id": plan_id, "user_id": user_id, "now": now, "stale_before": stale_before},
        )
    ).first()
    if row is None:
        return None
    return Claimed(row.concept_id, row.graph_version, row.config_version)


@dataclass(frozen=True, slots=True)
class Settlement:
    """The result a plan row stores: a relate anchor with its bridge, or a plain reason."""

    kind: str  # relate or plain
    anchor_concept_id: UUID | None
    source_message_id: UUID | None
    bridge_text: str | None
    prompt_versions: str  # JSON object of prompt ids
    model: str | None
    reason: str | None


async def settle(
    session: AsyncSession, user_id: UUID, plan_id: UUID, result: Settlement, *, now: datetime
) -> bool:
    """Write the plan's result and mark it done. False when the row is no longer running (a
    memory reset removed it, or another run finished it first)."""
    found = await session.scalar(
        _SETTLE,
        {
            "id": plan_id,
            "user_id": user_id,
            "kind": result.kind,
            "anchor_concept_id": result.anchor_concept_id,
            "source_message_id": result.source_message_id,
            "bridge_text": result.bridge_text,
            "prompt_versions": result.prompt_versions,
            "model": result.model,
            "reason": result.reason,
            "now": now,
        },
    )
    return found is not None


async def release(session: AsyncSession, user_id: UUID, plan_id: UUID, *, now: datetime) -> None:
    """Put a running plan back in the queue after a failure, so a later delivery can take it."""
    await session.execute(_RELEASE, {"id": plan_id, "user_id": user_id, "now": now})


class Latest:
    __slots__ = ("anchor_concept_id", "bridge_text", "kind", "model", "reason", "source_message_id")

    def __init__(
        self,
        kind: str,
        anchor_concept_id: UUID | None,
        source_message_id: UUID | None,
        bridge_text: str | None,
        model: str | None,
        reason: str | None,
    ) -> None:
        self.kind = kind
        self.anchor_concept_id = anchor_concept_id
        self.source_message_id = source_message_id
        self.bridge_text = bridge_text
        self.model = model
        self.reason = reason


async def latest(session: AsyncSession, user_id: UUID, concept_id: UUID) -> Latest | None:
    row = (await session.execute(_LATEST, {"user_id": user_id, "concept_id": concept_id})).first()
    if row is None:
        return None
    return Latest(
        row.kind,
        row.anchor_concept_id,
        row.source_message_id,
        row.bridge_text,
        row.model,
        row.reason,
    )
