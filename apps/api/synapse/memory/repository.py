"""SQL for account deletion. Everything runs under `maint_tx(user_id)`: row-level security limits
each statement to that one user, and every statement also filters by the id.

The table and column names come only from the registry (checked to be plain identifiers), never
from input.
"""

import json
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.memory.core.registry import IDENTIFIER, Entry

_USER_STATE: Final = text("SELECT status, deletion_requested_at FROM users WHERE id = :id")
_NEWEST_STREAMING: Final = text(
    "SELECT max(updated_at) FROM messages WHERE user_id = :id AND status = 'streaming'"
)
_NEWEST_AGENT_LEASE: Final = text(
    "SELECT max(lease_until) FROM agent_runs WHERE user_id = :id AND status = 'running'"
)
# Deletion asks a running run to stop at its next step and lets its worker finish; a queued run has
# no worker, so it ends here and its queued job does nothing (the claim finds it finished).
_ASK_RUNNING_AGENT_RUNS_TO_STOP: Final = text(
    """
    UPDATE agent_runs SET cancel_requested = true, updated_at = :now
    WHERE user_id = :id AND status = 'running'
    """
)
_END_QUEUED_AGENT_RUNS: Final = text(
    """
    UPDATE agent_runs
    SET status = 'finished', stop_reason = 'done', cancelled = true, ended_at = :now,
        lease_until = NULL, updated_at = :now
    WHERE user_id = :id AND status = 'queued'
    """
)
_AGENT_RUN_IDS: Final = text("SELECT id FROM agent_runs WHERE user_id = :id ORDER BY id")
_ANONYMISE_AUDIT: Final = text(
    """
    UPDATE audit_events SET actor_user_id = NULL, actor_kind = 'anonymous', ip_hash = NULL
    WHERE actor_user_id = :id
    """
)
_INSERT_TOMBSTONE: Final = text(
    """
    INSERT INTO deletion_tombstones (user_ref, requested_at, deleted_at)
    VALUES (:user_ref, :requested_at, :now)
    ON CONFLICT (user_ref) DO NOTHING
    """
)
_HAS_TOMBSTONE: Final = text("SELECT 1 FROM deletion_tombstones WHERE user_ref = :user_ref")
# Read by the restore step under the migrate role (no row-level security): the tombstones the
# restored database holds.
_RECORDED_TOMBSTONES: Final = text("SELECT user_ref FROM deletion_tombstones")
_PENDING: Final = text(
    """
    SELECT user_id FROM pending_deletions WHERE deletion_requested_at < :cutoff
    ORDER BY deletion_requested_at LIMIT :limit
    """
)
_ARCHIVE_KEYS: Final = text(
    "SELECT storage_key FROM exports WHERE user_id = :id AND storage_key IS NOT NULL"
    " ORDER BY storage_key"
)
_INSERT_RATING: Final = text(
    """
    INSERT INTO episodic_entries
        (id, user_id, kind, concept_id, thread_id, message_id, payload, idempotency_key, created_at)
    VALUES (:id, :user_id, 'rating', :concept_id, :thread_id, :message_id,
            CAST(:payload AS jsonb), :key, :now)
    ON CONFLICT (user_id, idempotency_key) DO NOTHING
    """
)
_RATING_BY_KEY: Final = text(
    """
    SELECT message_id, payload, created_at FROM episodic_entries
    WHERE user_id = :user_id AND idempotency_key = :key AND kind = 'rating'
    """
)
_DISMISSED_ANCHORS: Final = text(
    """
    SELECT payload FROM episodic_entries
    WHERE user_id = :user_id AND concept_id = :concept_id AND kind = 'rating'
        AND payload->>'anchor_concept_id' IS NOT NULL AND payload->>'rating' = 'not_helpful'
    """
)
_RATINGS_OF_THREAD: Final = text(
    """
    SELECT message_id, payload, created_at FROM episodic_entries
    WHERE user_id = :user_id AND thread_id = :thread_id AND kind = 'rating'
    ORDER BY created_at, id
    """
)
_ADVISORY_LOCK: Final = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")


@dataclass(frozen=True, slots=True)
class UserState:
    status: str
    requested_at: datetime | None


async def lock_user(session: AsyncSession, user_id: UUID) -> None:
    """Two runs for one user take turns (released when the transaction ends)."""
    await session.execute(_ADVISORY_LOCK, {"key": f"account-deletion:{user_id}"})


async def user_state(session: AsyncSession, user_id: UUID) -> UserState | None:
    row = (await session.execute(_USER_STATE, {"id": user_id})).one_or_none()
    return (
        None
        if row is None
        else UserState(status=row.status, requested_at=row.deletion_requested_at)
    )


async def newest_streaming_update(session: AsyncSession, user_id: UUID) -> datetime | None:
    value: datetime | None = await session.scalar(_NEWEST_STREAMING, {"id": user_id})
    return value


async def newest_agent_lease(session: AsyncSession, user_id: UUID) -> datetime | None:
    """The latest lease of the user's running agent runs (None when none is running)."""
    value: datetime | None = await session.scalar(_NEWEST_AGENT_LEASE, {"id": user_id})
    return value


async def stop_agent_runs(session: AsyncSession, user_id: UUID, *, now: datetime) -> None:
    """Ask the user's running runs to stop and end the queued ones (deletion)."""
    await session.execute(_ASK_RUNNING_AGENT_RUNS_TO_STOP, {"id": user_id, "now": now})
    await session.execute(_END_QUEUED_AGENT_RUNS, {"id": user_id, "now": now})


async def agent_run_ids(session: AsyncSession, user_id: UUID) -> list[UUID]:
    return list(await session.scalars(_AGENT_RUN_IDS, {"id": user_id}))


async def delete_rows(session: AsyncSession, entry: Entry, user_id: UUID) -> int:
    # Identifiers are checked in `Entry`; the id is a bound parameter.
    sql = f"DELETE FROM {entry.table} WHERE {entry.owner_column} = :id"  # noqa: S608
    result = await session.execute(text(sql), {"id": user_id})
    return int(result.rowcount)  # type: ignore[attr-defined]


async def count_rows(session: AsyncSession, entry: Entry, user_id: UUID) -> int:
    sql = f"SELECT count(*) FROM {entry.table} WHERE {entry.owner_column} = :id"  # noqa: S608
    return int(await session.scalar(text(sql), {"id": user_id}) or 0)


_CANCEL_AGENT_RUNS: Final = text(
    """
    UPDATE agent_runs
    SET status = 'finished', stop_reason = 'done', cancelled = true, ended_at = :now,
        lease_until = NULL, updated_at = :now
    WHERE user_id = :id AND status IN ('queued', 'running')
    """
)
_CLEAR_AGENT_ANSWERS: Final = text(
    "UPDATE agent_runs SET answer = NULL, updated_at = :now WHERE user_id = :id"
    " AND answer IS NOT NULL"
)


async def cancel_agent_runs(session: AsyncSession, user_id: UUID, now: datetime) -> int:
    """End the learner's queued and running agent runs as cancelled (a reset does not keep a run
    going). A run's job writes only while its row is running, so it writes nothing afterwards. The
    budget hold of each run is released when the budget sweeper finds it expired. The answers the
    learner read are cleared; the rows stay, so a reset cannot restore the daily run cap."""
    await session.execute(_CLEAR_AGENT_ANSWERS, {"id": user_id, "now": now})
    result = await session.execute(_CANCEL_AGENT_RUNS, {"id": user_id, "now": now})
    return int(result.rowcount)  # type: ignore[attr-defined]


async def cancel_pending(session: AsyncSession, table: str, user_id: UUID, now: datetime) -> int:
    """End the user's `pending` rows of one job table as `skipped`. A job that holds one (and
    settles only a pending row) then writes nothing. A row another transaction holds is waited
    for, so a job that is finishing ends first."""
    if not set(table) <= IDENTIFIER:
        raise ValueError("a job table is a lower-case identifier")
    sql = (
        f"UPDATE {table} SET status = 'skipped', ended_at = :now"  # noqa: S608
        " WHERE user_id = :id AND status = 'pending'"
    )
    result = await session.execute(text(sql), {"id": user_id, "now": now})
    return int(result.rowcount)  # type: ignore[attr-defined]


async def archive_keys(session: AsyncSession, user_id: UUID) -> list[str]:
    """The storage keys of the learner's archives still in storage."""
    result = await session.execute(_ARCHIVE_KEYS, {"id": user_id})
    return [row.storage_key for row in result]


async def anonymise_audit(session: AsyncSession, user_id: UUID) -> int:
    result = await session.execute(_ANONYMISE_AUDIT, {"id": user_id})
    return int(result.rowcount)  # type: ignore[attr-defined]


async def insert_tombstone(
    session: AsyncSession, *, user_ref: str, requested_at: datetime | None, now: datetime
) -> None:
    await session.execute(
        _INSERT_TOMBSTONE, {"user_ref": user_ref, "requested_at": requested_at or now, "now": now}
    )


async def has_tombstone(session: AsyncSession, user_ref: str) -> bool:
    return await session.scalar(_HAS_TOMBSTONE, {"user_ref": user_ref}) is not None


async def recorded_tombstones(session: AsyncSession) -> set[str]:
    """Every tombstone the database holds. Only for the restore step, as above."""
    return {row[0] for row in await session.execute(_RECORDED_TOMBSTONES)}


async def pending_ids(session: AsyncSession, cutoff: datetime, limit: int) -> list[UUID]:
    """Ids of accounts `deleting` since before `cutoff` (the sweeper's id-only view)."""
    result = await session.execute(_PENDING, {"cutoff": cutoff, "limit": limit})
    return [row.user_id for row in result]


@dataclass(frozen=True, slots=True)
class RatingRow:
    message_id: UUID
    block_id: str | None
    helpful: bool
    created_at: datetime
    # Set when the rating is of a relate callout: the familiar concept it named.
    anchor_concept_id: UUID | None = None


def _rating(message_id: UUID, payload: object, created_at: datetime) -> RatingRow | None:
    """A stored rating, or None when the payload is not one (the table is general)."""
    if not isinstance(payload, dict):
        return None
    block = payload.get("block_id")
    value = payload.get("rating")
    if value not in ("helpful", "not_helpful") or not (block is None or isinstance(block, str)):
        return None
    anchor = _anchor(payload.get("anchor_concept_id"))
    return RatingRow(message_id, block, value == "helpful", created_at, anchor)


def _anchor(value: object) -> UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


async def insert_rating(
    session: AsyncSession,
    *,
    entry_id: UUID,
    user_id: UUID,
    concept_id: UUID,
    thread_id: UUID,
    message_id: UUID,
    helpful: bool,
    block_id: str | None,
    anchor_concept_id: UUID | None,
    key: str,
    now: datetime,
) -> None:
    body: dict[str, str | None] = {
        "rating": "helpful" if helpful else "not_helpful",
        "block_id": block_id,
    }
    if anchor_concept_id is not None:  # only relate callouts carry it
        body["anchor_concept_id"] = str(anchor_concept_id)
    payload = json.dumps(body)
    await session.execute(
        _INSERT_RATING,
        {
            "id": entry_id,
            "user_id": user_id,
            "concept_id": concept_id,
            "thread_id": thread_id,
            "message_id": message_id,
            "payload": payload,
            "key": key,
            "now": now,
        },
    )


async def rating_by_key(session: AsyncSession, user_id: UUID, key: str) -> RatingRow | None:
    row = (await session.execute(_RATING_BY_KEY, {"user_id": user_id, "key": key})).one_or_none()
    return None if row is None else _rating(row.message_id, row.payload, row.created_at)


async def dismissed_anchors(session: AsyncSession, user_id: UUID, concept_id: UUID) -> set[UUID]:
    """The familiar concepts the learner called not helpful on this concept's relate callouts."""
    result = await session.execute(
        _DISMISSED_ANCHORS, {"user_id": user_id, "concept_id": concept_id}
    )
    found = {_anchor((row.payload or {}).get("anchor_concept_id")) for row in result}
    return {anchor for anchor in found if anchor is not None}


async def ratings_of_thread(
    session: AsyncSession, user_id: UUID, thread_id: UUID
) -> list[RatingRow]:
    """The caller's ratings in a thread, oldest first."""
    result = await session.execute(_RATINGS_OF_THREAD, {"user_id": user_id, "thread_id": thread_id})
    rows = (_rating(r.message_id, r.payload, r.created_at) for r in result)
    return [row for row in rows if row is not None]


# The kinds of memory note a learner sees and can delete (ratings and markers are not notes).
NOTE_KINDS: Final = ("learned_where", "analogy_worked", "misconception")
# A note is live unless a marker row names it. Every read of notes uses this one condition, so a
# deleted note is left out of the Memory page and the tutor's context; a later reader of notes (an
# export) must use it too.
_LIVE: Final = (
    "NOT EXISTS (SELECT 1 FROM episodic_entries d WHERE d.deletes_entry_id = e.id"
    " AND d.user_id = e.user_id)"
)
_NOTE_ACTIVITY: Final = text(
    f"""
    SELECT e.concept_id, max(e.created_at) AS last_at, count(*) AS notes FROM episodic_entries e
    WHERE e.user_id = :user_id AND e.kind = ANY(:kinds) AND e.concept_id IS NOT NULL AND {_LIVE}
    GROUP BY e.concept_id
    """  # noqa: S608 - constant text only
)
_NOTES_OF: Final = text(
    f"""
    SELECT e.id, e.kind, e.concept_id, e.payload, e.created_at FROM episodic_entries e
    WHERE e.user_id = :user_id AND e.kind = ANY(:kinds) AND e.concept_id = ANY(:concept_ids)
        AND {_LIVE}
    ORDER BY e.created_at DESC, e.id DESC
    LIMIT :limit
    """  # noqa: S608 - constant text only
)
_NOTE: Final = text(
    f"""
    SELECT e.id, e.kind, e.concept_id, e.payload, e.created_at, NOT ({_LIVE}) AS deleted
    FROM episodic_entries e
    WHERE e.user_id = :user_id AND e.id = :id AND e.kind = ANY(:kinds)
    """  # noqa: S608 - constant text only
)
_INSERT_MARKER: Final = text(
    """
    INSERT INTO episodic_entries
        (id, user_id, kind, concept_id, deletes_entry_id, idempotency_key, created_at)
    VALUES (:id, :user_id, 'deleted', :concept_id, :entry_id, :key, :now)
    ON CONFLICT DO NOTHING
    """
)


@dataclass(frozen=True, slots=True)
class NoteRow:
    id: UUID
    kind: str
    concept_id: UUID
    text: str
    created_at: datetime
    deleted: bool = False


def _text(payload: object) -> str:
    if isinstance(payload, dict):
        value = payload.get("text")
        if isinstance(value, str):
            return value
    return ""


async def note_activity(session: AsyncSession, user_id: UUID) -> dict[UUID, tuple[datetime, int]]:
    """When each concept last got a live note, and how many it has (stored ids, not resolved)."""
    result = await session.execute(_NOTE_ACTIVITY, {"user_id": user_id, "kinds": list(NOTE_KINDS)})
    return {r.concept_id: (r.last_at, int(r.notes)) for r in result}


async def notes_of(
    session: AsyncSession, user_id: UUID, concept_ids: Collection[UUID], limit: int
) -> list[NoteRow]:
    """The live notes stored under any of `concept_ids`, newest first."""
    result = await session.execute(
        _NOTES_OF,
        {
            "user_id": user_id,
            "kinds": list(NOTE_KINDS),
            "concept_ids": list(concept_ids),
            "limit": limit,
        },
    )
    return [NoteRow(r.id, r.kind, r.concept_id, _text(r.payload), r.created_at) for r in result]


async def note(session: AsyncSession, user_id: UUID, entry_id: UUID) -> NoteRow | None:
    """One of the user's notes, live or deleted; None when it is not theirs or not a note."""
    row = (
        await session.execute(
            _NOTE, {"user_id": user_id, "id": entry_id, "kinds": list(NOTE_KINDS)}
        )
    ).one_or_none()
    if row is None:
        return None
    return NoteRow(
        row.id, row.kind, row.concept_id, _text(row.payload), row.created_at, bool(row.deleted)
    )


async def insert_marker(
    session: AsyncSession, *, marker_id: UUID, user_id: UUID, note: NoteRow, now: datetime
) -> bool:
    """Mark a note deleted; False when it already was (nothing written)."""
    result = await session.execute(
        _INSERT_MARKER,
        {
            "id": marker_id,
            "user_id": user_id,
            "concept_id": note.concept_id,
            "entry_id": note.id,
            "key": f"deleted:{note.id}",
            "now": now,
        },
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]
