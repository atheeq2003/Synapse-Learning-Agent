"""What the gateway needs from a budget: reserve before a call, then settle or release.

The `budget` module implements this; the gateway knows only the port, so `platform` imports no
module. A port is given only on an instance that runs budgets, so with none no row is written.
"""

from dataclasses import dataclass
from typing import Final, Protocol
from uuid import UUID

# The instance account: shared content that belongs to no user (the nil UUID).
INSTANCE_ACCOUNT: Final = UUID(int=0)


@dataclass(frozen=True)
class CallEstimate:
    """What the budget needs to size a reservation. Sizes and prices, never text."""

    input_chars: int
    expected_output_tokens: int
    input_per_mtok: int
    output_per_mtok: int


@dataclass(frozen=True)
class Reservation:
    """A hold on an account's budget. `account_user_id` is the nil UUID for the instance."""

    id: UUID
    account_user_id: UUID


class BudgetPort(Protocol):
    async def reserve(self, account_user_id: UUID, estimate: CallEstimate) -> Reservation:
        """Hold the estimated cost, or raise a domain error (`budget_exceeded`) before any call."""
        ...

    async def reduced(self, account_user_id: UUID) -> bool:
        """Whether this account is past its plan's soft cap, so `large` calls use reduced mode."""
        ...

    async def settle(self, reservation: Reservation, cost_micro_usd: int) -> None:
        """Record what the call cost and free the hold. Safe to repeat."""
        ...

    async def release(self, reservation: Reservation) -> None:
        """Free the hold: the call cost nothing. Safe to repeat."""
        ...
