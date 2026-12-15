"""Service functions of the budget module. The caller owns the transaction.

A call's money moves in three short transactions, none open while the provider answers:
`reserve` (locks the account row, refuses when the estimate does not fit), then `settle` with
the actual cost or `release` when the call cost nothing. `Budgeter` opens those transactions for
the LLM gateway. Reservations nobody closed are released by `sweep`.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from typing import Final
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.audit.service import Actor, EventType, Result
from synapse.audit.service import record as record_audit
from synapse.budget import repository
from synapse.budget.config import INSTANCE_PLAN, USER_PLAN, load_budget_config
from synapse.budget.config import BudgetConfig as BudgetConfig  # re-exported for other modules
from synapse.budget.core import rules
from synapse.budget.core.rules import Balance
from synapse.budget.errors import BreakerOpenError as BreakerOpenError  # re-exported
from synapse.budget.errors import BudgetExceededError as BudgetExceededError  # re-exported
from synapse.budget.errors import MapAllowanceExceededError
from synapse.platform.db import Database, SystemUnitOfWork, UnitOfWork
from synapse.platform.ids import new_id
from synapse.platform.llm.budget import INSTANCE_ACCOUNT, CallEstimate, Reservation
from synapse.platform.telemetry import metrics

SWEEP_BATCH: Final = 100

log = structlog.get_logger("synapse.budget")
tracer = trace.get_tracer("synapse.budget")


@dataclass(frozen=True)
class Usage:
    used_micro_usd: int
    limit_micro_usd: int
    resets_on: date
    reduced: bool  # past the plan's soft cap: `large` calls run in reduced mode


@dataclass(frozen=True)
class BreakerStatus:
    is_open: bool
    resets_at: datetime  # the next UTC midnight: when a new day starts at zero


@lru_cache(maxsize=1)
def default_config() -> BudgetConfig:
    """The budget config from `config/budgets.yaml`, read once per process."""
    return load_budget_config()


async def _day_limit(uow: UnitOfWork, config: BudgetConfig) -> int:
    """Today's limit: the one an operator set, else the config value."""
    override = await repository.read_limit(uow.session)
    return config.breaker_daily_micro_usd if override is None else override


def _kind(user_id: UUID) -> tuple[str, str]:
    return ("instance", INSTANCE_PLAN) if user_id == INSTANCE_ACCOUNT else ("user", USER_PLAN)


async def reserve(
    uow: UnitOfWork, *, estimate: CallEstimate, now: datetime, config: BudgetConfig
) -> Reservation:
    """Hold the estimated cost. Raises `BudgetExceededError` (nothing is written) when it does
    not fit in what is left this month."""
    with tracer.start_as_current_span("budget.reserve"):
        return await _reserve(uow, estimate, now, config)


async def hold(
    uow: UnitOfWork, *, amount_musd: int, now: datetime, config: BudgetConfig
) -> Reservation:
    """Hold a given amount (a run's worst case, sized by the caller). Raises `BudgetExceededError`
    when it does not fit in what is left this month, and `BreakerOpenError` when the instance's
    daily limit is reached. Nothing is written when either is raised."""
    if amount_musd <= 0:
        raise ValueError("a hold must be above zero")
    with tracer.start_as_current_span("budget.hold"):
        return await _hold(uow, amount_musd, now, config)


async def _reserve(
    uow: UnitOfWork, estimate: CallEstimate, now: datetime, config: BudgetConfig
) -> Reservation:
    amount = rules.estimate(
        input_chars=estimate.input_chars,
        expected_output_tokens=estimate.expected_output_tokens,
        input_per_mtok=estimate.input_per_mtok,
        output_per_mtok=estimate.output_per_mtok,
        knobs=config.knobs,
    )
    return await _hold(uow, amount, now, config)


async def _hold(uow: UnitOfWork, amount: int, now: datetime, config: BudgetConfig) -> Reservation:
    user_id = uow.scope.user_id
    session = uow.session
    kind, plan = _kind(user_id)
    period = rules.month_start(now)
    await repository.ensure_account(
        session, id=new_id(), user_id=user_id, kind=kind, plan=plan, period=period, now=now
    )
    account = await repository.lock_account(session, user_id)
    if account is None:  # the insert above just made it, or it already existed
        raise RuntimeError("budget account missing")
    # Lock order: the account row, then the day row (every writer does the same).
    today = rules.day_start(now)
    await repository.ensure_day(session, today, now)
    day_settled, day_reserved = await repository.lock_day(session, today)
    limit_today = await _day_limit(uow, config)
    if rules.breaker_open(settled=day_settled, reserved=day_reserved, limit=limit_today):
        metrics.set_breaker_state(True)
        log.warning("breaker_refused", kind=kind)
        raise BreakerOpenError(rules.next_day(today))
    balance = rules.roll(Balance(account.period, account.settled, account.reserved), period)
    if not rules.decide(balance, config.limit(account.plan), amount).allowed:
        log.info("budget_refused", kind=kind, amount_musd=amount)
        raise BudgetExceededError(rules.next_reset(balance.period))
    balance = rules.after_reserve(balance, amount)
    reservation_id = new_id()
    await repository.save_account(
        session,
        id=account.id,
        period=balance.period,
        settled=balance.settled,
        reserved=balance.reserved,
        now=now,
    )
    await repository.add_ledger(
        session,
        id=reservation_id,
        account_id=account.id,
        user_id=user_id,
        kind="reserve",
        amount=amount,
        now=now,
        expires_at=rules.expires_at(now, config.knobs),
    )
    await repository.add_to_day(session, today, settled=0, reserved=amount, now=now)
    metrics.set_breaker_state(
        rules.breaker_open(settled=day_settled, reserved=day_reserved + amount, limit=limit_today)
    )
    log.info("budget_reserved", kind=kind, amount_musd=amount)
    return Reservation(id=reservation_id, account_user_id=user_id)


async def settle(
    uow: UnitOfWork, *, reservation_id: UUID, actual: int, now: datetime, config: BudgetConfig
) -> None:
    """Record the actual cost and free the hold. A second call changes nothing. If the sweeper
    released the hold first, the spend is still added: it happened."""
    await _close(uow, reservation_id, "settle", actual, now, config)


async def release(
    uow: UnitOfWork, *, reservation_id: UUID, now: datetime, config: BudgetConfig
) -> bool:
    """Free the hold without spending. Returns whether this call released it (false when the
    reservation was already settled or released)."""
    return await _close(uow, reservation_id, "release", 0, now, config)


async def _close(
    uow: UnitOfWork,
    reservation_id: UUID,
    kind: str,
    actual: int,
    now: datetime,
    config: BudgetConfig,
) -> bool:
    with tracer.start_as_current_span(f"budget.{kind}"):
        closed = await _close_hold(uow, reservation_id, kind, actual, now, config)
    log.info("budget_closed", close=kind, changed=closed)
    return closed


async def _close_hold(
    uow: UnitOfWork,
    reservation_id: UUID,
    kind: str,
    actual: int,
    now: datetime,
    config: BudgetConfig,
) -> bool:
    session = uow.session
    held = await repository.get_reservation(session, reservation_id)
    if held is None:
        return False
    account = await repository.lock_account(session, uow.scope.user_id)
    if account is None:
        return False
    done = await repository.closers(session, reservation_id)  # read after the lock: no race
    if "settle" in done or (kind == "release" and done):
        return False
    balance = rules.roll(
        Balance(account.period, account.settled, account.reserved), rules.month_start(now)
    )
    if kind == "settle":
        balance = rules.after_settle(
            balance, reserved=held.amount, actual=actual, still_held="release" not in done
        )
        amount = actual
    else:
        balance = rules.after_release(balance, reserved=held.amount)
        amount = held.amount
    await _update_days(
        uow, held, kind, actual, still_held="release" not in done, now=now, config=config
    )
    await repository.save_account(
        session,
        id=account.id,
        period=balance.period,
        settled=balance.settled,
        reserved=balance.reserved,
        now=now,
    )
    await repository.add_ledger(
        session,
        id=new_id(),
        account_id=account.id,
        user_id=uow.scope.user_id,
        kind=kind,
        amount=amount,
        now=now,
        reservation_id=reservation_id,
    )
    return True


async def _update_days(
    uow: UnitOfWork,
    held: repository.ReservationRow,
    kind: str,
    actual: int,
    *,
    still_held: bool,
    now: datetime,
    config: BudgetConfig,
) -> None:
    """Move the hold out of the day it was made on and add settled spend to today."""
    session = uow.session
    held_day = rules.day_start(held.created_at)
    today = rules.day_start(now)
    for day in sorted({held_day, today}):  # one order everywhere: no deadlock
        await repository.ensure_day(session, day, now)
        await repository.lock_day(session, day)
    if still_held:
        await repository.add_to_day(session, held_day, settled=0, reserved=-held.amount, now=now)
    if kind == "settle":
        await repository.add_to_day(session, today, settled=actual, reserved=0, now=now)
        metrics.add_spend(actual)
    settled, reserved = await repository.read_day(session, today)
    metrics.set_breaker_state(
        rules.breaker_open(settled=settled, reserved=reserved, limit=await _day_limit(uow, config))
    )


async def usage(uow: UnitOfWork, *, now: datetime, config: BudgetConfig) -> Usage:
    """What the caller has used this month (settled plus held) of their plan's limit."""
    period = rules.month_start(now)
    account = await repository.read_account(uow.session, uow.scope.user_id)
    _, plan = _kind(uow.scope.user_id)
    if account is None:
        balance = Balance(period, 0, 0)
    else:
        balance = rules.roll(Balance(account.period, account.settled, account.reserved), period)
        plan = account.plan
    soft_cap = config.soft_cap(plan)
    return Usage(
        used_micro_usd=balance.used,
        limit_micro_usd=config.limit(plan),
        resets_on=rules.next_reset(balance.period),
        reduced=rules.past_soft_cap(used=balance.used, soft_cap=soft_cap),
    )


async def sweep(database: Database, *, now: datetime, config: BudgetConfig) -> int:
    """Release every reservation past its expiry. Returns how many this run released."""
    with tracer.start_as_current_span("budget.sweep"):
        due = await repository.expired_reservations(database, due=now, limit=SWEEP_BATCH)
        released = 0
        failed = 0
        for user_id, reservation_id in due:
            try:
                async with database.user_tx(user_id) as uow:
                    if await release(uow, reservation_id=reservation_id, now=now, config=config):
                        released += 1
            except Exception as error:  # one bad hold must not stop the rest
                failed += 1
                log.error(
                    "budget_sweep_item_failed",
                    reservation_id=str(reservation_id),
                    error_type=type(error).__name__,
                )
        log.info("budget_swept", released=released, failed=failed)
        return released


async def breaker_status(uow: UnitOfWork, *, now: datetime, config: BudgetConfig) -> BreakerStatus:
    """Whether the instance's daily spend limit is reached right now (no lock, no write)."""
    today = rules.day_start(now)
    settled, reserved = await repository.read_day(uow.session, today)
    limit = await _day_limit(uow, config)
    return BreakerStatus(
        is_open=rules.breaker_open(settled=settled, reserved=reserved, limit=limit),
        resets_at=rules.next_day(today),
    )


@dataclass(frozen=True)
class LlmCapacity:
    """Whether a model call on the instance key can run now, and when it can next, if not."""

    available: bool
    resets_on: date | None


async def llm_capacity(uow: UnitOfWork, *, now: datetime, config: BudgetConfig) -> LlmCapacity:
    """Not available while the instance breaker is open or the learner's monthly limit is used up.
    `resets_on` is the day that clears the refusal (UTC for the breaker)."""
    breaker = await breaker_status(uow, now=now, config=config)
    if breaker.is_open:
        return LlmCapacity(False, breaker.resets_at.date())
    used = await usage(uow, now=now, config=config)
    if used.used_micro_usd >= used.limit_micro_usd:
        return LlmCapacity(False, used.resets_on)
    return LlmCapacity(True, None)


async def claim_new_map(uow: UnitOfWork, *, now: datetime, config: BudgetConfig) -> None:
    """Count one new uncached map against the caller's allowance for today (UTC). Raises
    `MapAllowanceExceededError` with the reset time when the allowance is used up. Cached maps
    never call this. The caller's transaction decides whether the claim is kept: roll it back
    when the map is not started."""
    today = rules.day_start(now)
    with tracer.start_as_current_span("budget.claim_new_map"):
        allowed = config.new_maps_per_day > 0 and await repository.claim_map(
            uow.session,
            user_id=uow.scope.user_id,
            day=today,
            per_day=config.new_maps_per_day,
        )
    if not allowed:
        log.info("map_allowance_refused")
        raise MapAllowanceExceededError(rules.next_day(today))
    log.info("map_allowance_claimed")


async def set_limit(uow: UnitOfWork | SystemUnitOfWork, *, micro_usd: int, now: datetime) -> None:
    """Set the instance's daily spend limit and record it as an operator action. Runs in the
    maintenance role's transaction (the app role cannot write `instance_settings`)."""
    if micro_usd <= 0:
        raise ValueError("the daily limit must be above zero")
    with tracer.start_as_current_span("budget.set_limit"):
        await repository.set_limit(uow.session, micro_usd, now)
        await record_audit(
            uow, EventType.BREAKER_LIMIT_SET, Actor.operator(), Result.SUCCESS, None, now=now
        )
    log.info("breaker_limit_set", limit_musd=micro_usd)


class Budgeter:
    """The gateway's budget port, over the database: one short transaction per step."""

    def __init__(
        self, database: Database, config: BudgetConfig, clock: Callable[[], datetime]
    ) -> None:
        self._database = database
        self._config = config
        self._clock = clock

    async def reserve(self, account_user_id: UUID, estimate: CallEstimate) -> Reservation:
        async with self._database.user_tx(account_user_id) as uow:
            return await reserve(uow, estimate=estimate, now=self._clock(), config=self._config)

    async def reduced(self, account_user_id: UUID) -> bool:
        async with self._database.user_tx(account_user_id) as uow:
            return (await usage(uow, now=self._clock(), config=self._config)).reduced

    async def settle(self, reservation: Reservation, cost_micro_usd: int) -> None:
        async with self._database.user_tx(reservation.account_user_id) as uow:
            await settle(
                uow,
                reservation_id=reservation.id,
                actual=cost_micro_usd,
                now=self._clock(),
                config=self._config,
            )

    async def release(self, reservation: Reservation) -> None:
        async with self._database.user_tx(reservation.account_user_id) as uow:
            await release(
                uow, reservation_id=reservation.id, now=self._clock(), config=self._config
            )
