"""SQL for `evidence_events` and `knowledge_states`. Everything runs under the caller's `user_tx`
(row-level security) and also filters by user. The app role can insert events, never change one."""

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Integer, Row, bindparam, text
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
        (id, user_id, seq, concept_id, kind, passed, difficulty, idempotency_key, config_version,
         graph_version, occurred_at, created_at)
    SELECT :id, :user_id,
           (SELECT coalesce(max(seq), 0) + 1 FROM evidence_events WHERE user_id = :user_id),
           :concept_id, :kind, :passed, :difficulty, :key, :config_version, :graph_version,
           :occurred_at, :now
    ON CONFLICT (user_id, idempotency_key) DO NOTHING RETURNING seq
    """
)
_EVENT_BY_KEY: Final = text(
    "SELECT seq FROM evidence_events WHERE user_id = :user_id AND idempotency_key = :key"
)
_EVENTS: Final = text(
    "SELECT seq, concept_id, kind, passed, difficulty, graph_version FROM evidence_events"
    " WHERE user_id = :user_id ORDER BY seq"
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
    difficulty: str = "medium"
    graph_version: int = 1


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
    difficulty: str,
    key: str,
    config_version: str,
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
            "difficulty": difficulty,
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
    return [
        EventRow(r.seq, r.concept_id, r.kind, r.passed, r.difficulty, r.graph_version)
        for r in result
    ]


async def mark_known(
    session: AsyncSession,
    user_id: UUID,
    concept_ids: Collection[UUID],
    *,
    config_version: str,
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
    config_version: str,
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


_UPSERT_MASTERY: Final = text(
    """
    INSERT INTO knowledge_states
        (user_id, concept_id, state, mastery, config_version, updated_seq, updated_at)
    SELECT :user_id, c.id, 'unknown', c.score, :config_version, :seq, :now
    FROM unnest(:ids, :scores) AS c(id, score)
    ON CONFLICT (user_id, concept_id) DO UPDATE
        SET mastery = EXCLUDED.mastery, config_version = EXCLUDED.config_version
    """
).bindparams(
    bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))),
    bindparam("scores", type_=ARRAY(Integer)),
)
_STORED_MASTERY: Final = text(
    "SELECT concept_id, mastery FROM knowledge_states"
    " WHERE user_id = :user_id AND concept_id = ANY(:ids)"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_ALL_STORED_MASTERY: Final = text(
    "SELECT concept_id, mastery FROM knowledge_states WHERE user_id = :user_id"
)


async def stored_mastery(
    session: AsyncSession, user_id: UUID, concept_ids: Collection[UUID] | None = None
) -> dict[UUID, int]:
    """The stored score of each concept with a row (all of the user's rows when `concept_ids` is
    None)."""
    if concept_ids is None:
        result = await session.execute(_ALL_STORED_MASTERY, {"user_id": user_id})
    else:
        if not concept_ids:
            return {}
        result = await session.execute(
            _STORED_MASTERY, {"user_id": user_id, "ids": list(concept_ids)}
        )
    return {r.concept_id: r.mastery for r in result}


async def upsert_mastery(
    session: AsyncSession,
    user_id: UUID,
    scores: Mapping[UUID, int],
    *,
    config_version: str,
    seq: int,
    now: datetime,
) -> None:
    """Store scores for the concepts given. A concept with no row gets one (Unknown: the Known
    rule decides that state, not the score); a row keeps its state and ordering."""
    if not scores:
        return
    await session.execute(
        _UPSERT_MASTERY,
        {
            "user_id": user_id,
            "ids": list(scores),
            "scores": list(scores.values()),
            "config_version": config_version,
            "seq": seq,
            "now": now,
        },
    )


_SNAPSHOT: Final = text("SELECT edges FROM graph_snapshots WHERE graph_version = :version")
_STORE_SNAPSHOT: Final = text(
    """
    INSERT INTO graph_snapshots (graph_version, edges, created_at)
    VALUES (:version, CAST(:edges AS jsonb), :now)
    ON CONFLICT (graph_version) DO NOTHING
    """
)


async def snapshot(session: AsyncSession, graph_version: int) -> list[tuple[UUID, UUID]] | None:
    """The prerequisite edges stored for `graph_version`, or None when none were stored."""
    edges = await session.scalar(_SNAPSHOT, {"version": graph_version})
    if edges is None:
        return None
    return [(UUID(src), UUID(dst)) for src, dst in edges]


async def store_snapshot(
    session: AsyncSession,
    graph_version: int,
    edges: Collection[tuple[UUID, UUID]],
    *,
    now: datetime,
) -> None:
    """Keep the edges under `graph_version`. A version already stored is left as it is."""
    payload = json.dumps(sorted([str(src), str(dst)] for src, dst in edges))
    await session.execute(_STORE_SNAPSHOT, {"version": graph_version, "edges": payload, "now": now})


@dataclass(frozen=True, slots=True)
class RescoreRow:
    id: UUID
    config_version: str
    concept_ids: tuple[UUID, ...] | None
    status: str


_INSERT_RESCORE: Final = text(
    """
    INSERT INTO rescores (id, config_version, scope_key, concept_ids, status, created_at)
    VALUES (:id, :config_version, :scope_key, :concept_ids, 'queued', :now)
    ON CONFLICT (config_version, scope_key) DO NOTHING
    RETURNING id
    """
).bindparams(bindparam("concept_ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_RESCORE_BY_KEY: Final = text(
    "SELECT id, config_version, concept_ids, status FROM rescores"
    " WHERE config_version = :config_version AND scope_key = :scope_key"
)
_RESCORE_BY_ID: Final = text(
    "SELECT id, config_version, concept_ids, status FROM rescores WHERE id = :id"
)
_SET_RESCORE: Final = text(
    """
    UPDATE rescores
    SET status = :status, users_done = :users_done, error_code = :error_code,
        ended_at = :ended_at
    WHERE id = :id
    """
)
_EVIDENCE_USERS: Final = text(
    "SELECT DISTINCT user_id FROM learning_evidence_index ORDER BY user_id"
)
_EVIDENCE_USERS_ON: Final = text(
    "SELECT DISTINCT user_id FROM learning_evidence_index WHERE concept_id = ANY(:ids)"
    " ORDER BY user_id"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))


def _row(row: Row[Any]) -> RescoreRow:
    concept_ids = row.concept_ids
    return RescoreRow(
        id=row.id,
        config_version=row.config_version,
        concept_ids=None if concept_ids is None else tuple(concept_ids),
        status=row.status,
    )


async def insert_rescore(
    session: AsyncSession,
    *,
    rescore_id: UUID,
    config_version: str,
    scope_key: str,
    concept_ids: Collection[UUID] | None,
    now: datetime,
) -> bool:
    """Queue a rescore. False when the same version and scope already has a row."""
    created = await session.scalar(
        _INSERT_RESCORE,
        {
            "id": rescore_id,
            "config_version": config_version,
            "scope_key": scope_key,
            "concept_ids": None if concept_ids is None else sorted(concept_ids, key=str),
            "now": now,
        },
    )
    return created is not None


async def rescore_by_key(
    session: AsyncSession, config_version: str, scope_key: str
) -> RescoreRow | None:
    result = await session.execute(
        _RESCORE_BY_KEY, {"config_version": config_version, "scope_key": scope_key}
    )
    row = result.first()
    return None if row is None else _row(row)


async def rescore_by_id(session: AsyncSession, rescore_id: UUID) -> RescoreRow | None:
    result = await session.execute(_RESCORE_BY_ID, {"id": rescore_id})
    row = result.first()
    return None if row is None else _row(row)


async def set_rescore(
    session: AsyncSession,
    rescore_id: UUID,
    *,
    status: str,
    users_done: int,
    error_code: str | None,
    ended_at: datetime | None,
) -> None:
    await session.execute(
        _SET_RESCORE,
        {
            "id": rescore_id,
            "status": status,
            "users_done": users_done,
            "error_code": error_code,
            "ended_at": ended_at,
        },
    )


async def evidence_users(session: AsyncSession, concept_ids: Collection[UUID] | None) -> list[UUID]:
    """Learners with evidence (on any of `concept_ids` when given), from the id-only index."""
    if concept_ids is None:
        result = await session.execute(_EVIDENCE_USERS)
    else:
        if not concept_ids:
            return []
        result = await session.execute(_EVIDENCE_USERS_ON, {"ids": list(concept_ids)})
    return [r.user_id for r in result]
