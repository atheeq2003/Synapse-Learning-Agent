"""Sweeps that run on a slower beat than the worker's periodic sweep."""

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Final

import structlog

log = structlog.get_logger("synapse.worker")

BUDGET_SWEEP_EVERY: Final = timedelta(seconds=60)

type Sweep = Callable[[datetime], Awaitable[int]]


def every_minute_isolated(run: Sweep | None, *, every: timedelta = BUDGET_SWEEP_EVERY) -> Sweep:
    """Wrap the budget sweep for the periodic sweep.

    With `run` None (budgets are off) it does nothing. Otherwise it runs `run` at most once per
    `every`, judged by the `now` it is given, and a failure is logged and counts as zero so the
    other sweeps still run.
    """
    last: datetime | None = None

    async def step(now: datetime) -> int:
        nonlocal last
        if run is None or (last is not None and now - last < every):
            return 0
        last = now
        try:
            return await run(now)
        except Exception as error:
            log.error("budget_sweep_failed", error_type=type(error).__name__)
            return 0

    return step
