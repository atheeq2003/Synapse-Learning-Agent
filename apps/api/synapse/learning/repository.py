"""SQL for `evidence_events` and `knowledge_states`. Everything runs under the caller's `user_tx`
(row-level security) and also filters by user. The app role can insert events, never change one."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

# One lock per user, shared by every writer of that user's knowledge (AD-3). It is taken by key
# text, not by user id bits, so it cannot clash with the graph-write lock.
_LOCK_USER: Final = text(
    "SELECT pg_advisory_xact_lock(hashtextextended('learning:' || :user_id, 0))"
)
# The key's event is written once. A clash on (user_id, idempotency_key) writes nothing.
_INSERT_EVENT: Final = text(
    """
    INSERT INTO evidence_events
        (id, user_id, seq, concept_id, kind, passed, idempotency_key, config_version,
         graph_version, occurred_at, created_at)
    SELECT :id, :user_id,
           (SELECT coalesce(max(seq), 0) + 1 FROM evidence_events WHERE user_id = :user_id),
           :concept_id, :kind, :passed, :key, :config_version, :graph_version, :occurred_at, :now
    ON CONFLICT (user_id, idempotency_key) DO NOTHING RETURNING seq
    """
)
_EVENT_BY_KEY: Final = text(
    "SELECT seq FROM evidence_events WHERE user_id = :user_id AND idempotency_key = :key"
)
_EVENTS: Final = text(
    "SELECT seq, concept_id, kind, passed FROM evidence_events WHERE user_id = :user_id"
    " ORDER BY seq"
)
_MARK_KNOWN: Final = text(
    """
    INSERT INTO knowledge_states
        (user_id, concept_id, state, config_version, updated_seq, updated_at)
    SELECT :user_id, c, 'known', :config_version, :seq, :now FROM unnest(:ids) AS c
    ON CONFLICT (user_id, concept_id) DO UPDATE
        SET state = 'known', config_version = EXCLUDED.config_version,
            updated_seq = EXCLUDED.updated_seq, updated_at = EXCLUDED.updated_at
        WHERE knowledge_states.state <> 'known'
    RETURNING concept_id
    """
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_MARK_UNKNOWN: Final = text(
    """
    UPDATE knowledge_states
    SET state = 'unknown', config_version = :config_version, updated_seq = :seq, updated_at = :now
    WHERE user_id = :user_id AND concept_id = ANY(:ids) AND state = 'known'
    RETURNING concept_id
    """
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_STATES: Final = text(
    "SELECT concept_id, state, updated_seq FROM knowledge_states"
    " WHERE user_id = :user_id AND concept_id = ANY(:ids)"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_KNOWN: Final = text(
    "SELECT concept_id FROM knowledge_states WHERE user_id = :user_id AND state = 'known'"
)


@dataclass(frozen=True, slots=True)
class EventRow:
    seq: int
    concept_id: UUID
    kind: str
    passed: bool


async def lock_user(session: AsyncSession, user_id: UUID) -> None:
    await session.execute(_LOCK_USER, {"user_id": str(user_id)})


async def insert_event(
    session: AsyncSession,
    *,
    event_id: UUID,
    user_id: UUID,
    concept_id: UUID,
    kind: str,
    passed: bool,
    key: str,
    config_version: int,
    graph_version: int,
    occurred_at: datetime,
    now: datetime,
) -> int | None:
    """The new event's `seq`, or None when the key was already used."""
    seq = await session.scalar(
        _INSERT_EVENT,
        {
            "id": event_id,
            "user_id": user_id,
            "concept_id": concept_id,
            "kind": kind,
            "passed": passed,
            "key": key,
            "config_version": config_version,
            "graph_version": graph_version,
            "occurred_at": occurred_at,
            "now": now,
        },
    )
    return None if seq is None else int(seq)


async def seq_for_key(session: AsyncSession, user_id: UUID, key: str) -> int | None:
    seq = await session.scalar(_EVENT_BY_KEY, {"user_id": user_id, "key": key})
    return None if seq is None else int(seq)


async def events(session: AsyncSession, user_id: UUID) -> list[EventRow]:
    result = await session.execute(_EVENTS, {"user_id": user_id})
    return [EventRow(r.seq, r.concept_id, r.kind, r.passed) for r in result]


async def mark_known(
    session: AsyncSession,
    user_id: UUID,
    concept_ids: Collection[UUID],
    *,
    config_version: int,
    seq: int,
    now: datetime,
) -> set[UUID]:
    """Set the concepts Known; the ones that were not already Known."""
    if not concept_ids:
        return set()
    result = await session.execute(
        _MARK_KNOWN,
        {
            "user_id": user_id,
            "ids": list(concept_ids),
            "config_version": config_version,
            "seq": seq,
            "now": now,
        },
    )
    return {r.concept_id for r in result}


async def mark_unknown(
    session: AsyncSession,
    user_id: UUID,
    concept_ids: Collection[UUID],
    *,
    config_version: int,
    seq: int,
    now: datetime,
) -> set[UUID]:
    """Set the concepts Unknown; the ones that were Known."""
    result = await session.execute(
        _MARK_UNKNOWN,
        {
            "user_id": user_id,
            "ids": list(concept_ids),
            "config_version": config_version,
            "seq": seq,
            "now": now,
        },
    )
    return {r.concept_id for r in result}


async def stored_states(
    session: AsyncSession, user_id: UUID, concept_ids: Collection[UUID]
) -> dict[UUID, tuple[str, int]]:
    """`(state, updated_seq)` of each stored row; a concept with no row is left out."""
    result = await session.execute(_STATES, {"user_id": user_id, "ids": list(concept_ids)})
    return {r.concept_id: (r.state, r.updated_seq) for r in result}


async def known_ids(session: AsyncSession, user_id: UUID) -> set[UUID]:
    result = await session.execute(_KNOWN, {"user_id": user_id})
    return {r.concept_id for r in result}


_ACTIVITY: Final = text(
    """
    SELECT concept_id, max(created_at) AS last_at FROM evidence_events
    WHERE user_id = :user_id GROUP BY concept_id
    """
)


async def activity(session: AsyncSession, user_id: UUID) -> dict[UUID, datetime]:
    """When each concept the user has evidence on last got an event (stored ids, not resolved)."""
    result = await session.execute(_ACTIVITY, {"user_id": user_id})
    return {r.concept_id: r.last_at for r in result}
