"""The budget sweep inside the worker's periodic sweep: gated by time, isolated from failures."""

from datetime import UTC, datetime, timedelta

import pytest
from structlog.testing import capture_logs

from synapse.worker.sweeps import BUDGET_SWEEP_EVERY, every_minute_isolated

pytestmark = pytest.mark.anyio

T0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)


class Counter:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[datetime] = []
        self.fail = fail

    async def __call__(self, now: datetime) -> int:
        self.calls.append(now)
        if self.fail:
            raise RuntimeError("database is down")
        return 2


async def test_with_budgets_off_nothing_runs() -> None:
    step = every_minute_isolated(None)
    assert await step(T0) == 0
    assert await step(T0 + timedelta(hours=1)) == 0


async def test_it_runs_about_every_minute_by_the_clock_it_is_given() -> None:
    run = Counter()
    step = every_minute_isolated(run)
    assert timedelta(seconds=60) == BUDGET_SWEEP_EVERY
    assert await step(T0) == 2
    assert await step(T0 + timedelta(seconds=30)) == 0  # the worker's beat is 30 s
    assert await step(T0 + timedelta(seconds=59)) == 0
    assert await step(T0 + timedelta(seconds=60)) == 2
    assert run.calls == [T0, T0 + timedelta(seconds=60)]


async def test_a_failure_is_logged_not_raised_and_the_next_minute_tries_again() -> None:
    run = Counter(fail=True)
    step = every_minute_isolated(run)
    with capture_logs() as logs:
        assert await step(T0) == 0
    assert logs == [
        {"event": "budget_sweep_failed", "error_type": "RuntimeError", "log_level": "error"}
    ]
    run.fail = False
    assert await step(T0 + timedelta(seconds=30)) == 0
    assert await step(T0 + timedelta(seconds=60)) == 2
