"""SQL for `study_plans`. Every statement runs under the caller's user scope (row level security
limits it to that learner). The plan's content is written once, when a run stores it; the only
update is the learner's acceptance, and the app role may change only `status` and `accepted_at`."""

import json
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_INSERT: Final = text(
    """
    INSERT INTO study_plans
        (id, user_id, run_id, goal, due_on, daily_minutes, status, start_on, plan, created_at)
    VALUES (:id, :user_id, :run_id, :goal, :due_on, :daily_minutes, 'proposed', :start_on,
            CAST(:plan AS jsonb), :now)
    """
)
_SELECT_COLUMNS: Final = """
    SELECT id, run_id, goal, due_on, daily_minutes, status, start_on, accepted_at,
           plan::text AS plan
    FROM study_plans
"""
_GET: Final = text(_SELECT_COLUMNS + " WHERE id = :id")
_ACCEPT: Final = text(
    """
    UPDATE study_plans SET status = 'accepted', accepted_at = :now
    WHERE id = :id AND status = 'proposed'
    RETURNING id
    """
)
_DISCARD: Final = text(
    """
    UPDATE study_plans SET status = 'discarded'
    WHERE id = :id AND status = 'proposed'
    RETURNING id
    """
)
_CURRENT: Final = text(
    _SELECT_COLUMNS + " WHERE status = 'accepted' ORDER BY accepted_at DESC, id LIMIT 1"
)


@dataclass(frozen=True, slots=True)
class PlanRow:
    id: UUID
    run_id: UUID | None
    goal: str
    due_on: date | None
    daily_minutes: int | None
    status: str
    start_on: date | None
    accepted_at: datetime | None
    plan: dict[str, Any]


def _row(row: Any) -> PlanRow:
    return PlanRow(
        id=row.id,
        run_id=row.run_id,
        goal=row.goal,
        due_on=row.due_on,
        daily_minutes=row.daily_minutes,
        status=row.status,
        start_on=row.start_on,
        accepted_at=row.accepted_at,
        plan=json.loads(row.plan),
    )


async def insert(
    session: AsyncSession,
    *,
    id: UUID,
    user_id: UUID,
    run_id: UUID,
    goal: str,
    due_on: date,
    daily_minutes: int,
    start_on: date,
    plan: str,
    now: datetime,
) -> None:
    """Store a proposed plan. `plan` is its JSON text, already checked."""
    params = {
        "id": id,
        "user_id": user_id,
        "run_id": run_id,
        "goal": goal,
        "due_on": due_on,
        "daily_minutes": daily_minutes,
        "start_on": start_on,
        "plan": plan,
        "now": now,
    }
    await session.execute(_INSERT, params)


async def get(session: AsyncSession, plan_id: UUID) -> PlanRow | None:
    row = (await session.execute(_GET, {"id": plan_id})).first()
    return None if row is None else _row(row)


async def accept(session: AsyncSession, plan_id: UUID, *, now: datetime) -> bool:
    """Mark a proposed plan accepted. False when it is not proposed (already accepted, or not the
    learner's: the caller reads the row to tell which)."""
    return (await session.execute(_ACCEPT, {"id": plan_id, "now": now})).first() is not None


async def discard(session: AsyncSession, plan_id: UUID) -> bool:
    """Mark a proposed plan discarded. False when it is not proposed (the caller reads the row to
    tell which)."""
    return (await session.execute(_DISCARD, {"id": plan_id})).first() is not None


async def current(session: AsyncSession) -> PlanRow | None:
    """The learner's most recently accepted plan, if any."""
    row = (await session.execute(_CURRENT)).first()
    return None if row is None else _row(row)
