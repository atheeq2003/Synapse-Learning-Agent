"""The monthly cost report's settled side on real Postgres: the ledger's settled spend per user for
one month, through the function the sched role may call, with the user accounts only."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from synapse.budget import cost_report
from synapse.budget.config import BudgetConfig
from synapse.budget.core.rules import Knobs
from synapse.budget.service import Budgeter
from synapse.platform.db import Database, SchedDatabase
from synapse.platform.llm.budget import CallEstimate
from tests.integration.conftest import Stack

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

KNOBS = Knobs(output_cap_tokens=2048, reservation_seconds=900, chars_per_token=3)
CONFIG = BudgetConfig(limits={"free": 1_000_000, "instance": 5_000_000}, knobs=KNOBS)
# One output token costs one micro-USD, so an estimate of 100 tokens holds 100 micro-USD.
HUNDRED = CallEstimate(
    input_chars=0, expected_output_tokens=100, input_per_mtok=0, output_per_mtok=1_000_000
)
DECEMBER = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
NOVEMBER = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
FIRST, NEXT = cost_report.month_bounds("2026-12")


@pytest.fixture
async def database(stack: Stack) -> AsyncIterator[Database]:
    db = Database(stack.app_url)
    yield db
    await db.dispose()


@pytest.fixture
async def sched(stack: Stack) -> AsyncIterator[SchedDatabase]:
    db = SchedDatabase(stack.sched_url)
    yield db
    await db.dispose()


async def spend(database: Database, user: UUID, clock: datetime, actual: int) -> None:
    """Reserve, then settle at `actual`: one settle row in the ledger at `clock`."""
    port = Budgeter(database, CONFIG, lambda: clock)
    held = await port.reserve(user, HUNDRED)
    await port.settle(held, actual)


async def test_the_month_sums_each_users_settled_spend(
    database: Database, sched: SchedDatabase
) -> None:
    alice, bob, late = uuid4(), uuid4(), uuid4()
    await spend(database, alice, DECEMBER, 60)
    await spend(database, alice, DECEMBER, 25)
    await spend(database, bob, DECEMBER, 40)
    await spend(database, late, NOVEMBER, 90)  # another month: not in this report

    settled = await cost_report.settled_by_user(sched, FIRST, NEXT)

    assert settled[alice] == 85
    assert settled[bob] == 40
    assert late not in settled


async def test_a_released_hold_is_not_spend(database: Database, sched: SchedDatabase) -> None:
    user = uuid4()
    port = Budgeter(database, CONFIG, lambda: DECEMBER)
    held = await port.reserve(user, HUNDRED)
    await port.release(held)
    settled = await cost_report.settled_by_user(sched, FIRST, NEXT)
    assert user not in settled


async def test_the_instance_account_is_left_out(database: Database, sched: SchedDatabase) -> None:
    # Every settle also adds to the instance's day total, but the report reads user accounts only:
    # the amount for one user is that user's own spend, counted once.
    user = uuid4()
    await spend(database, user, DECEMBER, 11)
    settled = await cost_report.settled_by_user(sched, FIRST, NEXT)
    assert settled[user] == 11
