"""The daily circuit breaker, the new-map allowance and `synapse breaker set-limit` on Postgres."""

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from synapse.budget import repository, service
from synapse.budget.config import BudgetConfig
from synapse.budget.errors import BreakerOpenError, MapAllowanceExceededError
from synapse.budget.service import Budgeter
from synapse.cli.main import main
from synapse.platform.db import Database
from synapse.platform.llm.budget import INSTANCE_ACCOUNT
from synapse.platform.telemetry import metrics
from tests.integration.conftest import Stack, run_sql
from tests.integration.test_budget import CONFIG, HUNDRED, KNOBS
from tests.integration.test_identity import Api
from tests.integration.test_oauth import make

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

# Each test uses its own UTC day: the day totals are shared by the whole test database.
NOON = timedelta(hours=12)


def day_at(index: int) -> datetime:
    return datetime(2030, 1, 1, tzinfo=UTC) + timedelta(days=index) + NOON


def small(limit: int, per_day: int = 3) -> BudgetConfig:
    """Roomy user budgets, a tiny daily limit: every call holds 100."""
    return dataclasses.replace(
        CONFIG,
        limits={"free": 1_000_000, "instance": 1_000_000},
        knobs=KNOBS,
        breaker_daily_micro_usd=limit,
        new_maps_per_day=per_day,
    )


@pytest.fixture
async def database(stack: Stack) -> AsyncIterator[Database]:
    db = Database(stack.app_url)
    yield db
    await db.dispose()


def port(database: Database, now: datetime, config: BudgetConfig) -> Budgeter:
    return Budgeter(database, config, lambda: now)


async def day_totals(database: Database, now: datetime) -> tuple[int, int]:
    async with database.user_tx(uuid4()) as uow:  # the day totals have no owner
        return await repository.read_day(uow.session, now.date())


async def clear_override(stack: Stack) -> None:
    await run_sql(stack.migrate_url, "UPDATE instance_settings SET breaker_limit_musd = NULL")


# --- the trip rule --------------------------------------------------------------------------


async def test_the_breaker_trips_at_the_limit_and_refuses_before_writing(
    database: Database,
) -> None:
    now, config = day_at(1), small(250)
    budgeter = port(database, now, config)
    for _ in range(3):  # 0 -> 100 -> 200 -> 300: the call that crosses the limit is allowed
        await budgeter.reserve(uuid4(), HUNDRED)
    refused = uuid4()
    with pytest.raises(BreakerOpenError) as error:
        await budgeter.reserve(refused, HUNDRED)
    assert error.value.resets_at == datetime(2030, 1, 3, tzinfo=UTC)
    assert "2030-01-03" in error.value.detail
    assert await day_totals(database, now) == (0, 300)
    async with database.user_tx(refused) as uow:  # the refused call left no account behind
        rows = await uow.session.execute(text("SELECT count(*) FROM budget_accounts"))
        assert rows.scalar_one() == 0


async def test_concurrent_reservations_stop_at_the_limit(database: Database) -> None:
    now, config = day_at(2), small(1_000)
    budgeter = port(database, now, config)
    results = await asyncio.gather(
        *(budgeter.reserve(uuid4(), HUNDRED) for _ in range(20)), return_exceptions=True
    )
    granted = [r for r in results if not isinstance(r, BaseException)]
    refused = [r for r in results if isinstance(r, BreakerOpenError)]
    assert len(granted) == 10 and len(refused) == 10
    assert await day_totals(database, now) == (0, 1_000)


async def test_a_new_utc_day_starts_at_zero(database: Database) -> None:
    config = small(150)
    late = datetime(2030, 1, 4, 23, 59, 59, tzinfo=UTC)
    for _ in range(2):
        await port(database, late, config).reserve(uuid4(), HUNDRED)
    with pytest.raises(BreakerOpenError):
        await port(database, late, config).reserve(uuid4(), HUNDRED)
    after_midnight = late + timedelta(seconds=1)
    await port(database, after_midnight, config).reserve(uuid4(), HUNDRED)  # closed again
    assert await day_totals(database, after_midnight) == (0, 100)


async def test_settle_and_release_move_the_day_totals(database: Database) -> None:
    now, config = day_at(5), small(10_000)
    budgeter = port(database, now, config)
    settled = await budgeter.reserve(uuid4(), HUNDRED)
    released = await budgeter.reserve(uuid4(), HUNDRED)
    assert await day_totals(database, now) == (0, 200)
    await budgeter.settle(settled, 60)
    await budgeter.settle(settled, 60)  # a repeat changes nothing
    await budgeter.release(released)
    assert await day_totals(database, now) == (60, 0)


async def test_a_late_settle_after_a_release_keeps_the_other_holds(database: Database) -> None:
    now, config = day_at(40), small(10_000)
    budgeter = port(database, now, config)
    first = await budgeter.reserve(uuid4(), HUNDRED)
    await budgeter.reserve(uuid4(), HUNDRED)  # a second hold that stays open
    await budgeter.release(first)  # what the sweeper does to a slow call
    assert await day_totals(database, now) == (0, 100)
    await budgeter.settle(first, 60)  # the slow call finishes: its spend counts, no second return
    assert await day_totals(database, now) == (60, 100)


async def test_a_hold_is_returned_to_the_day_it_was_made_on(database: Database) -> None:
    config = small(10_000)
    first, second = day_at(6), day_at(7)
    held = await port(database, first, config).reserve(uuid4(), HUNDRED)
    await port(database, second, config).settle(held, 40)
    assert await day_totals(database, first) == (0, 0)
    assert await day_totals(database, second) == (40, 0)


async def test_the_breaker_status_follows_the_day_totals(database: Database) -> None:
    now, config = day_at(8), small(150)
    async with database.user_tx(INSTANCE_ACCOUNT) as uow:
        assert not (await service.breaker_status(uow, now=now, config=config)).is_open
    for _ in range(2):
        await port(database, now, config).reserve(uuid4(), HUNDRED)
    async with database.user_tx(INSTANCE_ACCOUNT) as uow:
        status = await service.breaker_status(uow, now=now, config=config)
    assert status.is_open and status.resets_at == datetime(2030, 1, 10, tzinfo=UTC)


async def test_a_breaker_refusal_applies_to_the_instance_account_too(database: Database) -> None:
    now, config = day_at(9), small(100)
    await port(database, now, config).reserve(INSTANCE_ACCOUNT, HUNDRED)
    with pytest.raises(BreakerOpenError):
        await port(database, now, config).reserve(INSTANCE_ACCOUNT, HUNDRED)


# --- the operator command -------------------------------------------------------------------


async def audit_rows(stack: Stack) -> list[tuple[str, str, UUID | None]]:
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(stack.migrate_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            rows = await connection.execute(
                text(
                    "SELECT event_type, actor_kind, actor_user_id FROM audit_events"
                    " WHERE event_type = 'breaker_limit_set'"
                )
            )
            return [(str(r[0]), str(r[1]), r[2]) for r in rows]
    finally:
        await engine.dispose()


def test_set_limit_raises_the_limit_and_writes_an_operator_audit_event(
    stack: Stack,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stack.env(monkeypatch)
    now, config = day_at(10), small(100)

    async def run() -> None:
        db = Database(stack.app_url)
        try:
            await port(db, now, config).reserve(uuid4(), HUNDRED)
            with pytest.raises(BreakerOpenError):
                await port(db, now, config).reserve(uuid4(), HUNDRED)
        finally:
            await db.dispose()

    async def after() -> None:
        db = Database(stack.app_url)
        try:
            await port(db, now, config).reserve(uuid4(), HUNDRED)  # the new limit applies
        finally:
            await db.dispose()

    try:
        asyncio.run(run())
        assert main(["breaker", "set-limit", "--usd", "0.001"]) == 0  # 1_000 micro-USD
        assert capsys.readouterr().out.strip().splitlines()[-1] == "The daily limit is now $0.001."
        asyncio.run(after())
        rows = asyncio.run(audit_rows(stack))
        assert ("breaker_limit_set", "operator", None) in rows
    finally:
        asyncio.run(clear_override(stack))


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_set_limit_refuses_a_value_that_is_not_a_number_of_dollars(
    stack: Stack,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    value: str,
) -> None:
    stack.env(monkeypatch)
    assert main(["breaker", "set-limit", f"--usd={value}"]) == 1
    assert "number of dollars" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["0", "-1", "0.0000001"])
def test_set_limit_refuses_a_limit_of_zero_or_less(
    stack: Stack,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    value: str,
) -> None:
    stack.env(monkeypatch)
    assert main(["breaker", "set-limit", "--usd", value]) == 1
    assert "above 0" in capsys.readouterr().err


def test_set_limit_without_the_maint_url_names_the_setting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("MAINT_DATABASE_URL", raising=False)
    assert main(["breaker", "set-limit", "--usd", "5"]) == 1
    assert "MAINT_DATABASE_URL" in capsys.readouterr().err


async def test_the_app_role_can_read_but_not_write_the_operator_limit(database: Database) -> None:
    async with database.user_tx(uuid4()) as uow:
        await uow.session.execute(text("SELECT breaker_limit_musd FROM instance_settings"))
    for statement in (
        "UPDATE instance_settings SET breaker_limit_musd = 1",
        "INSERT INTO instance_settings (id, updated_at) VALUES (1, now())",
        "DELETE FROM budget_daily_totals",
    ):
        with pytest.raises(DBAPIError):
            async with database.user_tx(uuid4()) as uow:
                await uow.session.execute(text(statement))


# --- the new-map allowance ------------------------------------------------------------------


async def claim(database: Database, user: UUID, now: datetime, config: BudgetConfig) -> None:
    async with database.user_tx(user) as uow:
        await service.claim_new_map(uow, now=now, config=config)


async def test_the_fourth_new_map_in_a_day_is_refused_with_the_reset_time(
    database: Database,
) -> None:
    user, now, config = uuid4(), day_at(11), small(10_000)
    for _ in range(3):
        await claim(database, user, now, config)
    with pytest.raises(MapAllowanceExceededError) as error:
        await claim(database, user, now, config)
    assert error.value.resets_at == datetime(2030, 1, 13, tzinfo=UTC)
    assert "2030-01-13" in error.value.detail
    await claim(database, uuid4(), now, config)  # another user has their own three


async def test_the_allowance_starts_again_on_the_next_utc_day(database: Database) -> None:
    user, config = uuid4(), small(10_000)
    late = datetime(2030, 1, 20, 23, 59, 59, tzinfo=UTC)
    for _ in range(3):
        await claim(database, user, late, config)
    with pytest.raises(MapAllowanceExceededError):
        await claim(database, user, late, config)
    await claim(database, user, late + timedelta(seconds=1), config)


async def test_concurrent_claims_never_pass_the_allowance(database: Database) -> None:
    user, now, config = uuid4(), day_at(12), small(10_000)
    results = await asyncio.gather(
        *(claim(database, user, now, config) for _ in range(8)), return_exceptions=True
    )
    assert sum(1 for r in results if r is None) == 3
    assert all(isinstance(r, MapAllowanceExceededError) for r in results if r is not None)


async def test_an_allowance_of_zero_refuses_every_claim(database: Database) -> None:
    with pytest.raises(MapAllowanceExceededError):
        await claim(database, uuid4(), day_at(13), small(10_000, per_day=0))


async def test_a_user_sees_none_of_another_users_allowance(database: Database) -> None:
    a, b, now, config = uuid4(), uuid4(), day_at(14), small(10_000)
    await claim(database, a, now, config)
    async with database.user_tx(b) as uow:
        rows = await uow.session.execute(text("SELECT count(*) FROM budget_map_allowance"))
        assert rows.scalar_one() == 0
    with pytest.raises(DBAPIError):  # nor can b write a row for a
        async with database.user_tx(b) as uow:
            await uow.session.execute(
                text(
                    "INSERT INTO budget_map_allowance (user_id, day, used)"
                    " VALUES (:user, '2030-01-01', 1)"
                ),
                {"user": a},
            )


# --- the two metrics ------------------------------------------------------------------------


@pytest.fixture
def reader() -> Iterator[InMemoryMetricReader]:
    saved = (metrics._provider, metrics._state, metrics._spend)
    memory = InMemoryMetricReader()
    metrics.install(MeterProvider(metric_readers=[memory]))
    yield memory
    metrics._provider, metrics._state, metrics._spend = saved


def reading(reader: InMemoryMetricReader, name: str) -> float | None:
    data = reader.get_metrics_data()
    for resource in data.resource_metrics if data else []:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                if metric.name == name:
                    points = list(metric.data.data_points)
                    return float(points[-1].value if hasattr(points[-1], "value") else 0)
    return None


async def test_spend_and_breaker_state_are_exported(
    database: Database, reader: InMemoryMetricReader
) -> None:
    now, config = day_at(15), small(150)
    budgeter = port(database, now, config)
    first = await budgeter.reserve(uuid4(), HUNDRED)
    await budgeter.settle(first, 70)
    assert reading(reader, metrics.LLM_SPEND) == 70
    assert reading(reader, metrics.BREAKER_STATE) == 0
    await budgeter.reserve(uuid4(), HUNDRED)  # 70 settled + 100 held passes 150
    assert reading(reader, metrics.BREAKER_STATE) == 1
    with pytest.raises(BreakerOpenError):
        await budgeter.reserve(uuid4(), HUNDRED)
    assert reading(reader, metrics.BREAKER_STATE) == 1
    assert set(metrics.METRIC_NAMES) == {
        "synapse.breaker.state",
        "synapse.llm.spend_musd",
        "synapse.topic.resolve.duration",
        "synapse.map.first_node.duration",
        "synapse.tutor.first_token.duration",
        "synapse.jobs.age",
        "synapse.extraction.lag",
        "synapse.llm.traces.purged",
        "synapse.agent.runs",
        "synapse.agent.steps",
        "synapse.agent.run.cost_musd",
        "synapse.agent.route.duration",
        "synapse.agent.run.duration",
        "synapse.http.requests",
        "synapse.http.duration",
        "synapse.jobs.depth",
    }


# --- over HTTP ------------------------------------------------------------------------------


@pytest.fixture
def hosted_api(stack: Stack) -> Iterator[Api]:
    yield from make(stack, feature_budgets="true")


@pytest.fixture
def self_host_api(stack: Stack) -> Iterator[Api]:
    yield from make(stack)


def test_status_is_open_to_everyone_and_closed_on_a_quiet_day(hosted_api: Api) -> None:
    response = hosted_api.client.get("/v1/status")  # no sign-in
    assert response.headers["cache-control"] == "public, max-age=15"
    assert response.status_code == 200
    body = response.json()
    assert body["breaker_open"] is False
    resets = datetime.fromisoformat(body["resets_at"])
    assert resets > datetime.now(UTC) and resets.hour == 0 and resets.minute == 0


def test_status_reports_an_open_breaker_and_closes_again_when_the_limit_is_raised(
    hosted_api: Api, stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.env(monkeypatch)

    async def spend_something() -> None:
        db = Database(stack.app_url)
        try:
            await Budgeter(db, CONFIG, lambda: datetime.now(UTC)).reserve(uuid4(), HUNDRED)
        finally:
            await db.dispose()

    try:
        asyncio.run(spend_something())  # today now holds at least 100
        assert main(["breaker", "set-limit", "--usd", "0.0001"]) == 0  # 100 micro-USD
        assert hosted_api.client.get("/v1/status").json()["breaker_open"] is True
        assert main(["breaker", "set-limit", "--usd", "1000"]) == 0
        assert hosted_api.client.get("/v1/status").json()["breaker_open"] is False
    finally:
        asyncio.run(clear_override(stack))


def test_self_host_never_shows_a_breaker(self_host_api: Api) -> None:
    assert self_host_api.client.get("/v1/status").json()["breaker_open"] is False


def test_a_breaker_refusal_is_problem_json_with_status_503(hosted_api: Api) -> None:
    from fastapi import APIRouter

    router = APIRouter()
    now = datetime(2030, 2, 1, 23, 0, tzinfo=UTC)

    @router.get("/v1/_breaker_probe")
    async def probe() -> None:
        raise BreakerOpenError(now)

    hosted_api.client.app.include_router(router)  # type: ignore[attr-defined]
    response = hosted_api.client.get("/v1/_breaker_probe")
    assert response.status_code == 503
    assert response.json()["code"] == "breaker_open"
    assert "2030-02-01" in response.json()["detail"]


def test_an_allowance_refusal_is_problem_json_with_status_429(hosted_api: Api) -> None:
    from fastapi import APIRouter

    router = APIRouter()

    @router.get("/v1/_allowance_probe")
    async def probe() -> None:
        raise MapAllowanceExceededError(datetime(2030, 2, 2, tzinfo=UTC))

    hosted_api.client.app.include_router(router)  # type: ignore[attr-defined]
    response = hosted_api.client.get("/v1/_allowance_probe")
    assert response.status_code == 429
    assert response.json()["code"] == "map_allowance_exceeded"
