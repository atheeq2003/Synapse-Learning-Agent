"""Budget math: pure, whole micro-USD (1_000_000 = $1), time and limits passed in.

An account holds `settled` (spent this month) and `reserved` (estimates of calls in flight).
A call is allowed while `settled + reserved + estimate` stays within the limit. A reservation
is an estimate, so the settled cost can be a little more or less: settle records what was
spent, and the account may pass its limit by that gap only.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final

TOKENS_PER_PRICE_UNIT: Final = 1_000_000


@dataclass(frozen=True)
class Knobs:
    """How a reservation is sized and how long it lives (from `config/budgets.yaml`)."""

    output_cap_tokens: int
    reservation_seconds: int
    chars_per_token: int


@dataclass(frozen=True)
class Balance:
    """An account's counters for the month that starts on `period`."""

    period: date
    settled: int
    reserved: int

    @property
    def used(self) -> int:
        return self.settled + self.reserved


@dataclass(frozen=True)
class Decision:
    allowed: bool
    remaining: int  # what is left before this call, never negative


def month_start(now: datetime) -> date:
    """The first day of `now`'s UTC month."""
    moment = now.astimezone(UTC)
    return date(moment.year, moment.month, 1)


def next_reset(period: date) -> date:
    """The first day of the month after `period`'s month."""
    following = period.replace(day=28) + timedelta(days=4)
    return following.replace(day=1)


def expires_at(now: datetime, knobs: Knobs) -> datetime:
    return now + timedelta(seconds=knobs.reservation_seconds)


def roll(balance: Balance, period: date) -> Balance:
    """Start a new month at zero spend. Reservations still open are kept: they will close."""
    if balance.period >= period:
        return balance
    return Balance(period=period, settled=0, reserved=balance.reserved)


def estimate(
    *,
    input_chars: int,
    expected_output_tokens: int,
    input_per_mtok: int,
    output_per_mtok: int,
    knobs: Knobs,
) -> int:
    """What a call is expected to cost: the input at its price, plus the output the prompt
    expects, capped. Rounded up. Not the full `max_tokens`, so small budgets are not refused
    for a ceiling that is rarely reached."""
    input_tokens = -(-max(input_chars, 0) // knobs.chars_per_token)
    output_tokens = min(max(expected_output_tokens, 0), knobs.output_cap_tokens)
    total = input_tokens * input_per_mtok + output_tokens * output_per_mtok
    return -(-total // TOKENS_PER_PRICE_UNIT)


def decide(balance: Balance, limit: int, amount: int) -> Decision:
    remaining = max(limit - balance.used, 0)
    return Decision(allowed=amount <= remaining, remaining=remaining)


def after_reserve(balance: Balance, amount: int) -> Balance:
    return Balance(balance.period, balance.settled, balance.reserved + amount)


def after_settle(balance: Balance, *, reserved: int, actual: int, still_held: bool) -> Balance:
    """Record the actual cost and free the estimate. `still_held` is false when the reservation
    was already released (by the sweeper) before the call finished: only the spend is added."""
    freed = reserved if still_held else 0
    return Balance(balance.period, balance.settled + actual, max(balance.reserved - freed, 0))


def after_release(balance: Balance, *, reserved: int) -> Balance:
    return Balance(balance.period, balance.settled, max(balance.reserved - reserved, 0))


# --- Daily circuit breaker and the new-map allowance -------------------------------------------


def day_start(now: datetime) -> date:
    """The UTC day `now` falls in."""
    return now.astimezone(UTC).date()


def next_day(day: date) -> datetime:
    """Midnight UTC that ends `day`: when the breaker and the allowance reset."""
    return datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(days=1)


def past_soft_cap(*, used: int, soft_cap: int | None) -> bool:
    """Reduced mode is on once the month's spend (settled plus held) reaches the plan's soft cap.
    A plan with no soft cap never enters it."""
    return soft_cap is not None and used >= soft_cap


def breaker_open(*, settled: int, reserved: int, limit: int) -> bool:
    """The breaker is open once the day's reserved plus settled total reaches the limit. The call
    that crosses it was allowed, and a call settles at its actual cost, so spend can pass the limit
    by the calls already in flight."""
    return settled + reserved >= limit
