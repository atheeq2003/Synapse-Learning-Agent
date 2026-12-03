"""SQL for `budget_accounts` and `budget_ledger`. Everything runs under the caller's `user_tx`,
so row-level security limits it to that user; only the sweeper's lookup spans users."""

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
    "SELECT account_id, amount_musd FROM budget_ledger WHERE id = :id AND kind = 'reserve'"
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
    return None if row is None else ReservationRow(account_id=row[0], amount=row[1])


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
