"""SQL for `budget_accounts` and `budget_ledger`. Everything runs under the caller's `user_tx`,
so row-level security limits it to that user. Two reads span users: the sweeper's lookup and the
monthly cost report's settled spend, both through functions that return ids and sums only."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.platform.db import Database

_ENSURE_ACCOUNT: Final = text(
    """
    INSERT INTO budget_accounts
        (id, user_id, kind, plan, period, settled_musd, reserved_musd, created_at, updated_at)
    VALUES (:id, :user_id, :kind, :plan, :period, 0, 0, :now, :now)
    ON CONFLICT (user_id) DO NOTHING
    """
)
_LOCK_ACCOUNT: Final = text(
    """
    SELECT id, plan, period, settled_musd, reserved_musd FROM budget_accounts
    WHERE user_id = :user_id FOR UPDATE
    """
)
_READ_ACCOUNT: Final = text(
    "SELECT id, plan, period, settled_musd, reserved_musd FROM budget_accounts"
    " WHERE user_id = :user_id"
)
_SAVE_ACCOUNT: Final = text(
    """
    UPDATE budget_accounts
    SET period = :period, settled_musd = :settled, reserved_musd = :reserved, updated_at = :now
    WHERE id = :id
    """
)
_ADD_LEDGER: Final = text(
    """
    INSERT INTO budget_ledger
        (id, account_id, user_id, kind, amount_musd, reservation_id, expires_at, created_at)
    VALUES (:id, :account_id, :user_id, :kind, :amount, :reservation_id, :expires_at, :now)
    """
)
_GET_RESERVATION: Final = text(
    "SELECT account_id, amount_musd, created_at FROM budget_ledger"
    " WHERE id = :id AND kind = 'reserve'"
)
_ENSURE_DAY: Final = text(
    """
    INSERT INTO budget_daily_totals (day, settled_musd, reserved_musd, updated_at)
    VALUES (:day, 0, 0, :now) ON CONFLICT (day) DO NOTHING
    """
)
_LOCK_DAY: Final = text(
    "SELECT settled_musd, reserved_musd FROM budget_daily_totals WHERE day = :day FOR UPDATE"
)
_READ_DAY: Final = text(
    "SELECT settled_musd, reserved_musd FROM budget_daily_totals WHERE day = :day"
)
_ADD_TO_DAY: Final = text(
    """
    UPDATE budget_daily_totals
    SET settled_musd = GREATEST(settled_musd + :settled, 0),
        reserved_musd = GREATEST(reserved_musd + :reserved, 0),
        updated_at = :now
    WHERE day = :day
    """
)
_READ_LIMIT: Final = text("SELECT breaker_limit_musd FROM instance_settings WHERE id = 1")
_SET_LIMIT: Final = text(
    """
    INSERT INTO instance_settings (id, breaker_limit_musd, updated_at) VALUES (1, :limit, :now)
    ON CONFLICT (id) DO UPDATE
    SET breaker_limit_musd = EXCLUDED.breaker_limit_musd, updated_at = EXCLUDED.updated_at
    """
)
# One statement: counts the claim, or returns nothing when the day's allowance is used up.
_CLAIM_MAP: Final = text(
    """
    INSERT INTO budget_map_allowance (user_id, day, used) VALUES (:user_id, :day, 1)
    ON CONFLICT (user_id, day) DO UPDATE SET used = budget_map_allowance.used + 1
    WHERE budget_map_allowance.used < :per_day
    RETURNING used
    """
)
_CLOSERS: Final = text("SELECT kind FROM budget_ledger WHERE reservation_id = :id")
_EXPIRED: Final = text(
    "SELECT user_id, reservation_id FROM budget_expired_reservations(:due, :max)"
)


@dataclass(frozen=True)
class AccountRow:
    id: UUID
    plan: str
    period: date
    settled: int
    reserved: int


@dataclass(frozen=True)
class ReservationRow:
    account_id: UUID
    amount: int
    created_at: datetime


def _account(row: tuple[UUID, str, date, int, int]) -> AccountRow:
    return AccountRow(id=row[0], plan=row[1], period=row[2], settled=row[3], reserved=row[4])


async def ensure_account(
    session: AsyncSession,
    *,
    id: UUID,
    user_id: UUID,
    kind: str,
    plan: str,
    period: date,
    now: datetime,
) -> None:
    await session.execute(
        _ENSURE_ACCOUNT,
        {"id": id, "user_id": user_id, "kind": kind, "plan": plan, "period": period, "now": now},
    )


async def lock_account(session: AsyncSession, user_id: UUID) -> AccountRow | None:
    row = (await session.execute(_LOCK_ACCOUNT, {"user_id": user_id})).one_or_none()
    return None if row is None else _account(tuple(row))


async def read_account(session: AsyncSession, user_id: UUID) -> AccountRow | None:
    row = (await session.execute(_READ_ACCOUNT, {"user_id": user_id})).one_or_none()
    return None if row is None else _account(tuple(row))


async def save_account(
    session: AsyncSession, *, id: UUID, period: date, settled: int, reserved: int, now: datetime
) -> None:
    await session.execute(
        _SAVE_ACCOUNT,
        {"id": id, "period": period, "settled": settled, "reserved": reserved, "now": now},
    )


async def add_ledger(
    session: AsyncSession,
    *,
    id: UUID,
    account_id: UUID,
    user_id: UUID,
    kind: str,
    amount: int,
    now: datetime,
    reservation_id: UUID | None = None,
    expires_at: datetime | None = None,
) -> None:
    await session.execute(
        _ADD_LEDGER,
        {
            "id": id,
            "account_id": account_id,
            "user_id": user_id,
            "kind": kind,
            "amount": amount,
            "reservation_id": reservation_id,
            "expires_at": expires_at,
            "now": now,
        },
    )


async def get_reservation(session: AsyncSession, reservation_id: UUID) -> ReservationRow | None:
    row = (await session.execute(_GET_RESERVATION, {"id": reservation_id})).one_or_none()
    return (
        None if row is None else ReservationRow(account_id=row[0], amount=row[1], created_at=row[2])
    )


async def closers(session: AsyncSession, reservation_id: UUID) -> set[str]:
    """The kinds (`settle`, `release`) of the rows that already close this reservation."""
    rows = await session.execute(_CLOSERS, {"id": reservation_id})
    return {str(row[0]) for row in rows}


async def expired_reservations(
    database: Database, *, due: datetime, limit: int
) -> list[tuple[UUID, UUID]]:
    """(user id, reservation id) of open reservations past their expiry, across users."""
    async with database.engine.connect() as connection:
        rows = await connection.execute(_EXPIRED, {"due": due, "max": limit})
        return [(row[0], row[1]) for row in rows]


async def ensure_day(session: AsyncSession, day: date, now: datetime) -> None:
    await session.execute(_ENSURE_DAY, {"day": day, "now": now})


async def lock_day(session: AsyncSession, day: date) -> tuple[int, int]:
    """(settled, reserved) of the instance for `day`; the row is locked until the transaction
    ends. Call `ensure_day` first."""
    row = (await session.execute(_LOCK_DAY, {"day": day})).one()
    return int(row[0]), int(row[1])


async def read_day(session: AsyncSession, day: date) -> tuple[int, int]:
    """(settled, reserved) for `day`, (0, 0) when nothing has been spent or held yet."""
    row = (await session.execute(_READ_DAY, {"day": day})).one_or_none()
    return (0, 0) if row is None else (int(row[0]), int(row[1]))


async def add_to_day(
    session: AsyncSession, day: date, *, settled: int, reserved: int, now: datetime
) -> None:
    await session.execute(
        _ADD_TO_DAY, {"day": day, "settled": settled, "reserved": reserved, "now": now}
    )


async def read_limit(session: AsyncSession) -> int | None:
    """The limit an operator set, or None when none was set (the config value applies)."""
    value = (await session.execute(_READ_LIMIT)).scalar_one_or_none()
    return None if value is None else int(value)


async def set_limit(session: AsyncSession, limit: int, now: datetime) -> None:
    await session.execute(_SET_LIMIT, {"limit": limit, "now": now})


async def claim_map(session: AsyncSession, *, user_id: UUID, day: date, per_day: int) -> bool:
    """Count one new map for the user today. False when the day's allowance was already used."""
    row = await session.execute(_CLAIM_MAP, {"user_id": user_id, "day": day, "per_day": per_day})
    return row.first() is not None


_SETTLED_IN_MONTH: Final = text(
    "SELECT user_id, settled_musd FROM budget_settled_in_month(:first, :next)"
)


async def settled_in_month(
    session: AsyncSession, first: datetime, next_month: datetime
) -> dict[UUID, int]:
    """Settled micro-USD per user for `[first, next_month)`, from the ledger (sched role only)."""
    rows = await session.execute(_SETTLED_IN_MONTH, {"first": first, "next": next_month})
    return {UUID(str(user_id)): int(amount) for user_id, amount in rows.all()}
