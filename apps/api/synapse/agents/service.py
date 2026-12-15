"""The public functions of the agents module: starting, reading and cancelling runs, and the calls
the run job makes to move a run through its states.

Each function takes the unit of work first and never commits (AGENTS.md). Every run row is read
and written under the caller's user scope, so a run that is not the caller's looks missing (404).
The budget hold of a run is made, settled and released here, through the budget module's service.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.agents import plan_repository, repository
from synapse.agents.core import plan as plan_rules
from synapse.agents.core import run as rules
from synapse.agents.core.limits import AgentLimits
from synapse.agents.core.stops import StopReason
from synapse.agents.errors import AgentDailyLimitError, DemoRefusedError, PlanDeadlineError
from synapse.budget import service as budget
from synapse.budget.service import BudgetConfig, BudgetExceededError
from synapse.errors import NotFoundError
from synapse.graph import service as graph
from synapse.identity import service as identity
from synapse.platform.db import UnitOfWork
from synapse.platform.ids import new_id

log = structlog.get_logger("synapse.agents")
tracer = trace.get_tracer("synapse.agents")

# The status a run has when it is waiting for a worker, running, or ended.
QUEUED: Final = "queued"
RUNNING: Final = "running"
FINISHED: Final = "finished"


@dataclass(frozen=True)
class Started:
    """`created` is False when the key had already made a run: that run is returned instead."""

    run_id: UUID
    status: str
    created: bool


RunRow = repository.RunRow
Claim = repository.Claim
Finished = repository.Finished
RunPlanInput = repository.PlanInput


def _next_midnight(now: datetime) -> datetime:
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return day + timedelta(days=1)


async def start(
    uow: UnitOfWork,
    *,
    key: str,
    now: datetime,
    limits: AgentLimits,
    budget_config: BudgetConfig | None,
    concept_id: UUID | None = None,
    plan: RunPlanInput | None = None,
) -> Started:
    """Start a run for the caller. The same key returns the run it made, with nothing new held.
    `concept_id` names the concept the run is about (the tutor needs one); it is checked to exist
    (NotFoundError otherwise) and stored as the concept's surviving id.

    Refused (nothing written): the demo account, an account being deleted, a learner who has used
    today's runs, a month's budget that is used up, and an instance whose daily limit is reached
    (`breaker_open`, raised by the budget hold). When budgets run, the run holds its worst case,
    never more than what the learner has left. Without budgets (self-host) no hold is made and the
    run is still capped at `max_cost_musd`.
    """
    with tracer.start_as_current_span("agents.start"):
        await identity.require_active(uow)
        if await identity.is_demo(uow):
            raise DemoRefusedError
        session = uow.session
        user_id = uow.scope.user_id
        await repository.lock_starts(session, user_id)
        existing = await repository.by_key(session, user_id, key)
        if existing is not None:
            return Started(existing[0], existing[1], created=False)
        if plan is not None and plan.due_on < now.astimezone(UTC).date():
            raise PlanDeadlineError
        if concept_id is not None:
            concept_id = await graph.resolve_existing_concept(session, concept_id)
        day_start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        started_today = await repository.count_since(session, user_id, day_start)
        if not rules.runs_allowed(started_today, limits.run.max_runs_per_day):
            resets = _next_midnight(now)
            retry = max(1, int((resets - now).total_seconds()))
            raise AgentDailyLimitError(retry, resets)
        reservation = None
        reserved = limits.run.max_cost_musd
        if budget_config is not None:
            used = await budget.usage(uow, now=now, config=budget_config)
            remaining = used.limit_micro_usd - used.used_micro_usd
            if remaining <= 0:
                raise BudgetExceededError(used.resets_on)
            reserved = rules.hold_amount(
                remaining_musd=remaining, max_cost_musd=limits.run.max_cost_musd
            )
            reservation = await budget.hold(
                uow, amount_musd=reserved, now=now, config=budget_config
            )
        run_id = new_id()
        inserted = await repository.insert(
            session,
            id=run_id,
            user_id=user_id,
            key=key,
            reservation_id=reservation.id if reservation is not None else None,
            reserved=reserved,
            lease_until=rules.lease_until(now),
            concept_id=concept_id,
            plan=plan,
            now=now,
        )
        if not inserted:  # the same key arrived in the same moment: give the hold back
            if reservation is not None and budget_config is not None:
                await budget.release(
                    uow, reservation_id=reservation.id, now=now, config=budget_config
                )
            found = await repository.by_key(session, user_id, key)
            if found is None:
                raise NotFoundError
            return Started(found[0], found[1], created=False)
        log.info("agent_run_queued", budgeted=reservation is not None)
        return Started(run_id, QUEUED, created=True)


async def state(uow: UnitOfWork, run_id: UUID) -> RunRow:
    """The caller's run. `NotFoundError` for a run that is not theirs or does not exist."""
    row = await repository.get(uow.session, run_id)
    if row is None:
        raise NotFoundError
    return row


async def cancel(
    uow: UnitOfWork, run_id: UUID, *, now: datetime, budget_config: BudgetConfig | None
) -> RunRow:
    """Ask for a run to stop. A queued run ends now (cancelled, nothing spent). A running run is
    flagged and stops at its next step, as `done` and cancelled. An ended run is returned as it is.
    """
    row = await state(uow, run_id)
    if row.status == QUEUED:
        finished = await repository.finish(
            uow.session, run_id, stop=StopReason.DONE, cancelled=True, answer=None, now=now
        )
        if finished is not None:
            await _settle(uow, finished, now=now, budget_config=budget_config)
    elif row.status == RUNNING:
        await repository.request_cancel(uow.session, run_id, now)
    return await state(uow, run_id)


async def claim(
    uow: UnitOfWork, run_id: UUID, *, now: datetime, lease_until: datetime
) -> Claim | None:
    """The job takes a queued run: it becomes running and holds the lease. None when it is not
    queued (already taken, cancelled, ended, or not the owner's): the job does nothing then."""
    return await repository.claim(uow.session, run_id, lease_until=lease_until, now=now)


async def renew(uow: UnitOfWork, run_id: UUID, *, now: datetime, lease_until: datetime) -> bool:
    return await repository.renew(uow.session, run_id, lease_until=lease_until, now=now)


async def set_route(uow: UnitOfWork, run_id: UUID, route: tuple[str, ...], now: datetime) -> None:
    await repository.set_route(uow.session, run_id, rules.route_text(route), now)


async def stop_requested(uow: UnitOfWork, run_id: UUID) -> bool:
    """Whether a running run must stop at its next step: a cancel was asked, or the run is no
    longer running (a reset or the sweeper ended it)."""
    row = await repository.get(uow.session, run_id)
    return row is None or row.cancel_requested or row.status != RUNNING


async def record_step(
    uow: UnitOfWork,
    run_id: UUID,
    *,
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
    """Record one model call of a running run (counts and digests only) and add its cost to the
    run. False when the run is no longer running."""
    return await repository.add_step(
        uow.session,
        run_id=run_id,
        user_id=uow.scope.user_id,
        step_no=step_no,
        specialist=specialist,
        tool=tool,
        argument_digest=argument_digest,
        result_digest=result_digest,
        result_chars=result_chars,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_musd=cost_musd,
        now=now,
    )


async def finish_run(
    uow: UnitOfWork,
    run_id: UUID,
    *,
    stop: StopReason,
    cancelled: bool,
    answer: str | None,
    now: datetime,
    budget_config: BudgetConfig | None,
    only_expired: bool = False,
    answer_specialist: str | None = None,
) -> Finished | None:
    """End a run and settle its budget: what it spent is recorded and the rest of its hold is
    released. None when it had already ended, or (with `only_expired`) when its lease is still
    live: the caller then does nothing."""
    finished = await repository.finish(
        uow.session,
        run_id,
        stop=stop,
        cancelled=cancelled,
        answer=answer,
        answer_specialist=answer_specialist,
        now=now,
        only_expired=only_expired,
    )
    if finished is not None:
        await _settle(uow, finished, now=now, budget_config=budget_config)
        log.info("agent_run_finished", stop_reason=stop.value, cancelled=cancelled)
    return finished


async def _settle(
    uow: UnitOfWork, finished: Finished, *, now: datetime, budget_config: BudgetConfig | None
) -> None:
    if finished.reservation_id is None or budget_config is None:
        return
    actual = rules.settled_cost(finished.cost_musd, finished.reserved_musd)
    await budget.settle(
        uow,
        reservation_id=finished.reservation_id,
        actual=actual,
        now=now,
        config=budget_config,
    )


__all__ = [
    "FINISHED",
    "QUEUED",
    "RUNNING",
    "Claim",
    "Finished",
    "RunRow",
    "Started",
    "cancel",
    "claim",
    "finish_run",
    "record_step",
    "renew",
    "set_route",
    "start",
    "state",
    "stop_requested",
]


@dataclass(frozen=True, slots=True)
class PlanItemView:
    concept_id: UUID
    name: str
    kind: str
    minutes: int


@dataclass(frozen=True, slots=True)
class PlanDayView:
    day: int
    on: date | None
    items: tuple[PlanItemView, ...]


@dataclass(frozen=True, slots=True)
class PlanView:
    id: UUID
    run_id: UUID | None
    status: str
    goal: str
    due_on: date | None
    daily_minutes: int | None
    start_on: date | None
    accepted_at: datetime | None
    days: tuple[PlanDayView, ...]


@dataclass(frozen=True, slots=True)
class CurrentPlan:
    """The learner's latest accepted plan, with the day to show now (None when it has none)."""

    plan: PlanView
    next_day: PlanDayView | None


async def store_plan(
    uow: UnitOfWork,
    *,
    run_id: UUID,
    goal: str,
    plan: RunPlanInput,
    start_on: date,
    proposal: plan_rules.PlanProposal,
    now: datetime,
) -> UUID:
    """Store a checked plan as `proposed` for the run's learner. Only the planner calls this, after
    the plan's checks passed; the content is written once and never edited."""
    plan_id = new_id()
    await plan_repository.insert(
        uow.session,
        id=plan_id,
        user_id=uow.scope.user_id,
        run_id=run_id,
        goal=goal[: plan_rules.GOAL_CHARS],
        due_on=plan.due_on,
        daily_minutes=plan.daily_minutes,
        start_on=start_on,
        plan=proposal.model_dump_json(),
        now=now,
    )
    return plan_id


async def _plan_view(uow: UnitOfWork, row: plan_repository.PlanRow) -> PlanView:
    proposal = plan_rules.PlanProposal.model_validate(row.plan)
    ids = [item.concept_id for day in proposal.days for item in day.items]
    names = await graph.concept_names(uow.session, ids)
    days = tuple(
        PlanDayView(
            day=day.day,
            on=None if row.start_on is None else row.start_on + timedelta(days=day.day - 1),
            items=tuple(
                PlanItemView(
                    item.concept_id, names.get(item.concept_id, ""), item.kind, item.minutes
                )
                for item in day.items
            ),
        )
        for day in proposal.days
    )
    return PlanView(
        id=row.id,
        run_id=row.run_id,
        status=row.status,
        goal=row.goal,
        due_on=row.due_on,
        daily_minutes=row.daily_minutes,
        start_on=row.start_on,
        accepted_at=row.accepted_at,
        days=days,
    )


async def _plan_row(uow: UnitOfWork, plan_id: UUID) -> plan_repository.PlanRow:
    row = await plan_repository.get(uow.session, plan_id)
    if row is None:  # another learner's plan is invisible under their row level security
        raise NotFoundError
    return row


async def get_plan(uow: UnitOfWork, plan_id: UUID) -> PlanView:
    """One of the caller's plans. NotFoundError for a plan that is not theirs."""
    return await _plan_view(uow, await _plan_row(uow, plan_id))


async def accept_plan(uow: UnitOfWork, plan_id: UUID, *, now: datetime) -> PlanView:
    """Accept a proposed plan. It changes only the plan's status: no concept state and no review
    date is touched. Accepting an accepted plan returns it as it is."""
    row = await _plan_row(uow, plan_id)
    if row.status == "proposed" and await plan_repository.accept(uow.session, plan_id, now=now):
        row = await _plan_row(uow, plan_id)
        log.info("agent_plan_accepted")
    return await _plan_view(uow, row)


async def discard_plan(uow: UnitOfWork, plan_id: UUID) -> PlanView:
    """Discard a proposed plan. It changes only the plan's status; the plan is kept and never
    offered again. A plan that is not proposed (accepted or already discarded) is returned as it is.
    No concept state and no review date is touched."""
    row = await _plan_row(uow, plan_id)
    if row.status == "proposed" and await plan_repository.discard(uow.session, plan_id):
        log.info("agent_plan_discarded")
    # Read again either way: a concurrent accept may have won; the answer shows the stored status.
    return await _plan_view(uow, await _plan_row(uow, plan_id))


@dataclass(frozen=True, slots=True)
class Allowance:
    """What the learner may still start today. `available` is False for a demo account or an
    instance with agents off; the other numbers are then still true but nothing may start."""

    available: bool
    runs_left: int
    max_runs: int
    resets_at: datetime


async def allowance(
    uow: UnitOfWork, *, now: datetime, limits: AgentLimits, agents_on: bool
) -> Allowance:
    """The caller's daily run allowance. Reads only."""
    day_start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    started_today = await repository.count_since(uow.session, uow.scope.user_id, day_start)
    available = agents_on and not await identity.is_demo(uow)
    return Allowance(
        available=available,
        runs_left=max(0, limits.run.max_runs_per_day - started_today),
        max_runs=limits.run.max_runs_per_day,
        resets_at=_next_midnight(now),
    )


async def current_plan(uow: UnitOfWork, *, now: datetime) -> CurrentPlan | None:
    """The learner's latest accepted plan and its next day: the earliest day dated today or later.
    Reads only."""
    row = await plan_repository.current(uow.session)
    if row is None:
        return None
    view = await _plan_view(uow, row)
    today = now.astimezone(UTC).date()
    dated = [(day.day, day.on) for day in view.days if day.on is not None]
    number = plan_rules.next_day(dated, today)
    next_day = next((day for day in view.days if day.day == number), None)
    return CurrentPlan(plan=view, next_day=next_day)
