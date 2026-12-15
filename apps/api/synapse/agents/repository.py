"""SQL for `agent_runs` and `agent_steps`. Every statement runs under the caller's user scope (row
level security limits it to that learner), except the sweeper's lookup, which reads the id-only
view `expired_agent_runs` as the scheduler role ."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.agents.core.stops import StopReason
from synapse.platform.ids import new_id

_INSERT_RUN: Final = text(
    """
    INSERT INTO agent_runs
        (id, user_id, route, status, idempotency_key, reservation_id, reserved_musd,
         lease_until, concept_id, plan_due_on, plan_daily_minutes, created_at, updated_at)
    VALUES (:id, :user_id, 'pending', 'queued', :key, :reservation, :reserved, :lease, :concept,
            :due_on, :daily_minutes, :now, :now)
    ON CONFLICT (user_id, idempotency_key) DO NOTHING
    RETURNING id
    """
)
_LOCK_STARTS: Final = text(
    "SELECT pg_advisory_xact_lock(hashtextextended('agents:start:' || :user_id, 0))"
)
_BY_KEY: Final = text(
    "SELECT id, status FROM agent_runs WHERE user_id = :user_id AND idempotency_key = :key"
)
_COUNT_SINCE: Final = text(
    "SELECT count(*) FROM agent_runs WHERE user_id = :user_id AND created_at >= :since"
)
_GET: Final = text(
    """
    SELECT id, user_id, route, status, stop_reason, cancelled, cancel_requested, answer,
           answer_specialist, steps, cost_micro_usd, reserved_musd, reservation_id, ended_at,
           lease_until,
           (SELECT p.id FROM study_plans p WHERE p.run_id = agent_runs.id) AS plan_id
    FROM agent_runs WHERE id = :id
    """
)
_CLAIM: Final = text(
    """
    UPDATE agent_runs SET status = 'running', lease_until = :lease, updated_at = :now
    WHERE id = :id AND status = 'queued'
    RETURNING reservation_id, reserved_musd, cancel_requested, concept_id, plan_due_on,
              plan_daily_minutes, created_at
    """
)
_RENEW: Final = text(
    """
    UPDATE agent_runs SET lease_until = :lease, updated_at = :now
    WHERE id = :id AND status = 'running' RETURNING id
    """
)
_SET_ROUTE: Final = text(
    "UPDATE agent_runs SET route = :route, updated_at = :now WHERE id = :id AND status = 'running'"
)
_REQUEST_CANCEL: Final = text(
    """
    UPDATE agent_runs SET cancel_requested = true, updated_at = :now
    WHERE id = :id AND status = 'running'
    """
)
_FINISH: Final = text(
    """
    UPDATE agent_runs
    SET status = 'finished', stop_reason = :stop, cancelled = :cancelled, answer = :answer,
        answer_specialist = :answer_specialist,
        ended_at = :now, lease_until = NULL, updated_at = :now
    WHERE id = :id AND status IN ('queued', 'running')
      AND (NOT :only_expired OR lease_until < :now)
    RETURNING reservation_id, reserved_musd, cost_micro_usd, steps, user_id
    """
)
_ADD_STEP_ROW: Final = text(
    """
    INSERT INTO agent_steps
        (id, run_id, user_id, step_no, specialist, tool_name, argument_digest, result_digest,
         result_chars, input_tokens, output_tokens, cost_micro_usd, created_at)
    VALUES (:id, :run_id, :user_id, :step_no, :specialist, :tool, :arg_digest, :result_digest,
            :result_chars, :input_tokens, :output_tokens, :cost, :now)
    """
)
_COUNT_STEP: Final = text(
    """
    UPDATE agent_runs
    SET steps = steps + 1, cost_micro_usd = cost_micro_usd + :cost, updated_at = :now
    WHERE id = :id AND status = 'running' RETURNING id
    """
)
_EXPIRED: Final = text(
    "SELECT id, user_id FROM expired_agent_runs WHERE lease_until < :now"
    " ORDER BY lease_until LIMIT :limit"
)


@dataclass(frozen=True, slots=True)
class RunRow:
    id: UUID
    user_id: UUID
    route: str
    status: str
    stop_reason: str | None
    cancelled: bool
    cancel_requested: bool
    answer: str | None
    steps: int
    cost_musd: int
    reserved_musd: int
    reservation_id: UUID | None
    ended_at: datetime | None
    lease_until: datetime | None
    plan_id: UUID | None = None  # the study plan the run stored, None when it stored none
    answer_specialist: str | None = None  # the specialist that gave the answer


@dataclass(frozen=True, slots=True)
class PlanInput:
    """A planning run's deadline and daily time, as the learner gave them at the start."""

    due_on: date
    daily_minutes: int


@dataclass(frozen=True, slots=True)
class Claim:
    reservation_id: UUID | None
    reserved_musd: int
    cancel_requested: bool
    concept_id: UUID | None  # the concept the run is for, None when it is not about one
    plan: PlanInput | None = None  # set for a planning run
    created_at: datetime | None = None  # when the run was queued: the start of its SLO clocks


@dataclass(frozen=True, slots=True)
class Finished:
    reservation_id: UUID | None
    reserved_musd: int
    cost_musd: int
    steps: int
    user_id: UUID


async def insert(
    session: AsyncSession,
    *,
    id: UUID,
    user_id: UUID,
    key: str,
    reservation_id: UUID | None,
    reserved: int,
    lease_until: datetime,
    concept_id: UUID | None = None,
    plan: PlanInput | None = None,
    now: datetime,
) -> bool:
    """Insert a queued run. False when the same learner's key already made one (nothing written)."""
    params = {
        "id": id,
        "user_id": user_id,
        "key": key,
        "reservation": reservation_id,
        "reserved": reserved,
        "lease": lease_until,
        "concept": concept_id,
        "due_on": None if plan is None else plan.due_on,
        "daily_minutes": None if plan is None else plan.daily_minutes,
        "now": now,
    }
    return (await session.execute(_INSERT_RUN, params)).first() is not None


async def lock_starts(session: AsyncSession, user_id: UUID) -> None:
    """Serialise one learner's starts until the transaction ends, so the daily count and the
    insert cannot interleave with another start of the same learner."""
    await session.execute(_LOCK_STARTS, {"user_id": str(user_id)})


async def by_key(session: AsyncSession, user_id: UUID, key: str) -> tuple[UUID, str] | None:
    row = (await session.execute(_BY_KEY, {"user_id": user_id, "key": key})).first()
    return None if row is None else (row.id, row.status)


async def count_since(session: AsyncSession, user_id: UUID, since: datetime) -> int:
    return int(await session.scalar(_COUNT_SINCE, {"user_id": user_id, "since": since}) or 0)


async def get(session: AsyncSession, run_id: UUID) -> RunRow | None:
    row = (await session.execute(_GET, {"id": run_id})).first()
    if row is None:
        return None
    return RunRow(
        id=row.id,
        user_id=row.user_id,
        route=row.route,
        status=row.status,
        stop_reason=row.stop_reason,
        cancelled=row.cancelled,
        cancel_requested=row.cancel_requested,
        answer=row.answer,
        answer_specialist=row.answer_specialist,
        steps=row.steps,
        cost_musd=row.cost_micro_usd,
        reserved_musd=row.reserved_musd,
        reservation_id=row.reservation_id,
        ended_at=row.ended_at,
        lease_until=row.lease_until,
        plan_id=row.plan_id,
    )


async def claim(
    session: AsyncSession, run_id: UUID, *, lease_until: datetime, now: datetime
) -> Claim | None:
    """Move a queued run to running and take its lease. None when it is not queued (already
    taken, cancelled, ended, or never existed for this learner)."""
    row = (await session.execute(_CLAIM, {"id": run_id, "lease": lease_until, "now": now})).first()
    if row is None:
        return None
    plan = None
    if row.plan_due_on is not None and row.plan_daily_minutes is not None:
        plan = PlanInput(row.plan_due_on, row.plan_daily_minutes)
    return Claim(
        row.reservation_id,
        row.reserved_musd,
        row.cancel_requested,
        row.concept_id,
        plan,
        row.created_at,
    )


async def renew(
    session: AsyncSession, run_id: UUID, *, lease_until: datetime, now: datetime
) -> bool:
    """Extend a running run's lease. False when the run is no longer running."""
    params = {"id": run_id, "lease": lease_until, "now": now}
    return (await session.execute(_RENEW, params)).first() is not None


async def set_route(session: AsyncSession, run_id: UUID, route: str, now: datetime) -> None:
    await session.execute(_SET_ROUTE, {"id": run_id, "route": route, "now": now})


async def request_cancel(session: AsyncSession, run_id: UUID, now: datetime) -> None:
    await session.execute(_REQUEST_CANCEL, {"id": run_id, "now": now})


async def finish(
    session: AsyncSession,
    run_id: UUID,
    *,
    stop: StopReason,
    cancelled: bool,
    answer: str | None,
    now: datetime,
    only_expired: bool = False,
    answer_specialist: str | None = None,
) -> Finished | None:
    """End a queued or running run. None when it had already ended (the sweeper or a reset got
    there first), so the caller settles and says nothing. `only_expired` ends it only when its
    lease has run out (the sweeper's case)."""
    params = {
        "id": run_id,
        "stop": stop.value,
        "cancelled": cancelled,
        "answer": answer,
        "answer_specialist": answer_specialist,
        "now": now,
        "only_expired": only_expired,
    }
    row = (await session.execute(_FINISH, params)).first()
    if row is None:
        return None
    return Finished(
        reservation_id=row.reservation_id,
        reserved_musd=row.reserved_musd,
        cost_musd=row.cost_micro_usd,
        steps=row.steps,
        user_id=row.user_id,
    )


async def add_step(
    session: AsyncSession,
    *,
    run_id: UUID,
    user_id: UUID,
    step_no: int,
    specialist: str,
    tool: str | None,
    argument_digest: str | None,
    result_digest: str | None,
    result_chars: int,
    input_tokens: int,
    output_tokens: int,
    cost_musd: int,
    now: datetime,
) -> bool:
    """Record one model call of a running run and add its cost. False when the run is no longer
    running (nothing is written then, so a late step cannot change a settled run)."""
    counted = (
        await session.execute(_COUNT_STEP, {"id": run_id, "cost": cost_musd, "now": now})
    ).first()
    if counted is None:
        return False
    await session.execute(
        _ADD_STEP_ROW,
        {
            "id": new_id(),
            "run_id": run_id,
            "user_id": user_id,
            "step_no": step_no,
            "specialist": specialist,
            "tool": tool,
            "arg_digest": argument_digest,
            "result_digest": result_digest,
            "result_chars": result_chars,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost": cost_musd,
            "now": now,
        },
    )
    return True


async def expired(session: AsyncSession, *, now: datetime, limit: int) -> list[tuple[UUID, UUID]]:
    """(run id, owner id) of runs whose lease ran out. Reads the scheduler's view only."""
    result = await session.execute(_EXPIRED, {"now": now, "limit": limit})
    return [(row.id, row.user_id) for row in result]
