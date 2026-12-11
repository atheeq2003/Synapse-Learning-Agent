"""SQL for the learner's reminder settings on `users`, `reminder_sends` and the `due_reminders` id
view.

The view is read under `system_tx` and holds ids only. Everything else runs under the owner's
`user_tx`, so row-level security applies, and each statement also filters by user.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_CANDIDATES: Final = text(
    """
    SELECT user_id FROM due_reminders
    WHERE CAST(:after AS uuid) IS NULL OR user_id > CAST(:after AS uuid)
    ORDER BY user_id LIMIT :limit
    """
)
# Locks the learner's row for the rest of the transaction, so two sweeps running at once cannot
# both pass the gap check for the same learner.
_RECIPIENT: Final = text(
    """
    SELECT email, timezone, reminder_hour, reminders_on, status, is_demo,
           email_confirmed_at IS NOT NULL AS confirmed
    FROM users WHERE id = :user_id
    FOR UPDATE
    """
)
_PREFS: Final = text("SELECT reminders_on, reminder_hour, timezone FROM users WHERE id = :user_id")
_SAVE_PREFS: Final = text(
    """
    UPDATE users
    SET reminders_on = COALESCE(CAST(:enabled AS boolean), reminders_on),
        reminder_hour = COALESCE(CAST(:hour AS smallint), reminder_hour),
        timezone = COALESCE(CAST(:zone AS text), timezone),
        updated_at = :now
    WHERE id = :user_id
    RETURNING reminders_on, reminder_hour, timezone
    """
)
_REMINDERS_OFF: Final = text(
    """
    UPDATE users SET reminders_on = false, updated_at = :now
    WHERE id = :user_id RETURNING id
    """
)
_LAST_SEND: Final = text("SELECT max(created_at) FROM reminder_sends WHERE user_id = :user_id")
_INSERT: Final = text(
    """
    INSERT INTO reminder_sends (id, user_id, local_date, status, due_count, created_at)
    VALUES (:id, :user_id, :local_date, 'queued', :due_count, :now)
    ON CONFLICT (user_id, local_date) DO NOTHING
    RETURNING id
    """
)
_SETTLE: Final = text(
    """
    UPDATE reminder_sends SET status = :status, ended_at = :now
    WHERE id = :id AND user_id = :user_id AND status = 'queued'
    RETURNING id
    """
)


@dataclass(frozen=True, slots=True)
class Recipient:
    """What a sweep reads about the learner before it decides to send."""

    email: str
    zone: str
    reminder_hour: int
    reminders_on: bool
    status: str
    is_demo: bool
    confirmed: bool


@dataclass(frozen=True, slots=True)
class Prefs:
    enabled: bool
    hour: int
    zone: str


async def candidate_ids(session: AsyncSession, limit: int, after: UUID | None) -> list[UUID]:
    """The next page of learners the hourly sweep may remind, after `after` (the view holds ids
    only). Keyset paging, so every learner is reached however many are due."""
    result = await session.execute(_CANDIDATES, {"limit": limit, "after": after})
    return [row.user_id for row in result]


async def recipient(session: AsyncSession, user_id: UUID) -> Recipient | None:
    row = (await session.execute(_RECIPIENT, {"user_id": user_id})).one_or_none()
    if row is None:
        return None
    return Recipient(
        email=row.email,
        zone=row.timezone,
        reminder_hour=row.reminder_hour,
        reminders_on=row.reminders_on,
        status=row.status,
        is_demo=row.is_demo,
        confirmed=row.confirmed,
    )


async def prefs(session: AsyncSession, user_id: UUID) -> Prefs | None:
    row = (await session.execute(_PREFS, {"user_id": user_id})).one_or_none()
    if row is None:
        return None
    return Prefs(enabled=row.reminders_on, hour=row.reminder_hour, zone=row.timezone)


async def save_prefs(
    session: AsyncSession,
    user_id: UUID,
    *,
    enabled: bool | None,
    hour: int | None,
    zone: str | None,
    now: datetime,
) -> Prefs | None:
    """Set the fields given and keep the others. None when the row is not visible to the caller."""
    row = (
        await session.execute(
            _SAVE_PREFS,
            {"user_id": user_id, "enabled": enabled, "hour": hour, "zone": zone, "now": now},
        )
    ).one_or_none()
    if row is None:
        return None
    return Prefs(enabled=row.reminders_on, hour=row.reminder_hour, zone=row.timezone)


async def turn_off(session: AsyncSession, user_id: UUID, *, now: datetime) -> bool:
    """Turn reminders off; False when the learner's row is not there."""
    result = await session.execute(_REMINDERS_OFF, {"user_id": user_id, "now": now})
    return result.first() is not None


async def last_queued_at(session: AsyncSession, user_id: UUID) -> datetime | None:
    last: datetime | None = (await session.execute(_LAST_SEND, {"user_id": user_id})).scalar_one()
    return last


async def insert_queued(
    session: AsyncSession,
    *,
    send_id: UUID,
    user_id: UUID,
    local_date: date,
    due_count: int,
    now: datetime,
) -> bool:
    """Queue the day's send. False when this learner already has a row for that local date."""
    result = await session.execute(
        _INSERT,
        {
            "id": send_id,
            "user_id": user_id,
            "local_date": local_date,
            "due_count": due_count,
            "now": now,
        },
    )
    return result.first() is not None


async def settle(
    session: AsyncSession,
    user_id: UUID,
    send_id: UUID,
    *,
    status: str,
    now: datetime,
) -> bool:
    """Mark a queued send `sent` or `failed`. A row that is no longer queued is left as it is."""
    result = await session.execute(
        _SETTLE, {"id": send_id, "user_id": user_id, "status": status, "now": now}
    )
    return result.first() is not None
