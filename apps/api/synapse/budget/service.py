"""Service functions of the budget module. The caller owns the transaction.

A call's money moves in three short transactions, none open while the provider answers:
`reserve` (locks the account row, refuses when the estimate does not fit), then `settle` with
the actual cost or `release` when the call cost nothing. `Budgeter` opens those transactions for
the LLM gateway. Reservations nobody closed are released by `sweep`.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.budget import repository
from synapse.budget.config import INSTANCE_PLAN, USER_PLAN, BudgetConfig
from synapse.budget.core import rules
from synapse.budget.core.rules import Balance
from synapse.budget.errors import BudgetExceededError
from synapse.platform.db import Database, UnitOfWork
from synapse.platform.ids import new_id
from synapse.platform.llm.budget import INSTANCE_ACCOUNT, CallEstimate, Reservation

SWEEP_BATCH: Final = 100

log = structlog.get_logger("synapse.budget")
tracer = trace.get_tracer("synapse.budget")


@dataclass(frozen=True)
class Usage:
    used_micro_usd: int
    limit_micro_usd: int
    resets_on: date


def _kind(user_id: UUID) -> tuple[str, str]:
    return ("instance", INSTANCE_PLAN) if user_id == INSTANCE_ACCOUNT else ("user", USER_PLAN)


async def reserve(
    uow: UnitOfWork, *, estimate: CallEstimate, now: datetime, config: BudgetConfig
) -> Reservation:
    """Hold the estimated cost. Raises `BudgetExceededError` (nothing is written) when it does
    not fit in what is left this month."""
    with tracer.start_as_current_span("budget.reserve"):
        return await _reserve(uow, estimate, now, config)


async def _reserve(
    uow: UnitOfWork, estimate: CallEstimate, now: datetime, config: BudgetConfig
) -> Reservation:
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
    amount = rules.estimate(
        input_chars=estimate.input_chars,
        expected_output_tokens=estimate.expected_output_tokens,
        input_per_mtok=estimate.input_per_mtok,
        output_per_mtok=estimate.output_per_mtok,
        knobs=config.knobs,
    )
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
    return Usage(
        used_micro_usd=balance.used,
        limit_micro_usd=config.limit(plan),
        resets_on=rules.next_reset(balance.period),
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
