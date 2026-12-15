"""The rules of a run as a job: how much is held, whether a day's allowance is used up, when a
lease has run out, and what a settlement records. Pure: the caller passes the clock and the figures.
"""

from datetime import datetime, timedelta
from typing import Final

LEASE_SECONDS: Final = 180  # a worker renews its lease this often while it holds a run
RENEW_SECONDS: Final = 30  # how often a live worker renews (well inside the lease)
STREAM_TTL_SECONDS: Final = 3600  # a run's Redis Stream lives an hour after it ends
REQUEST_TTL_SECONDS: Final = 900  # the request text waits this long for a worker to take it
ANSWER_CHARS: Final = 4000
REQUEST_CHARS: Final = 2000
ROUTE_PENDING: Final = "pending"  # `agent_runs.route` until the route is decided
ROUTE_NONE: Final = "none"  # stored for a run that was decided to have no route


def hold_amount(*, remaining_musd: int, max_cost_musd: int) -> int:
    """The worst case a run holds: its own cap, never above what the learner has left this month.
    Raises `ValueError` when either figure is not above zero (a caller bug, checked before any
    money moves). The caller turns a zero remainder into a budget refusal before calling this."""
    if max_cost_musd <= 0:
        raise ValueError("a run's cost cap must be above zero")
    if remaining_musd <= 0:
        raise ValueError("no budget is left to hold")
    return min(max_cost_musd, remaining_musd)


def runs_allowed(started_today: int, per_day: int) -> bool:
    """Whether a learner may start one more run today, given how many they started today."""
    if started_today < 0 or per_day <= 0:
        raise ValueError("counts must be zero or more, and the daily cap above zero")
    return started_today < per_day


def lease_until(now: datetime, seconds: int = LEASE_SECONDS) -> datetime:
    return now + timedelta(seconds=seconds)


def lease_expired(until: datetime | None, now: datetime) -> bool:
    """A run with no lease, or one whose lease is past, is up for the sweeper."""
    return until is None or until < now


def settled_cost(recorded_musd: int, cap_musd: int) -> int:
    """What a settlement records: the cost the run recorded, bounded to its cap. The cap holds
    because the loop stops at it; the bound only protects the ledger from a bad count."""
    if cap_musd < 0:
        raise ValueError("a cap cannot be negative")
    return min(max(recorded_musd, 0), cap_musd)


def route_text(route: tuple[str, ...]) -> str:
    """The route as stored: the specialists joined in order, or `none` for an empty route."""
    return ",".join(route) if route else ROUTE_NONE


def route_from_text(stored: str) -> tuple[str, ...]:
    """The inverse of `route_text`; `pending` (not decided) and `none` both read as no route."""
    if stored in (ROUTE_PENDING, ROUTE_NONE, ""):
        return ()
    return tuple(part for part in stored.split(",") if part)
