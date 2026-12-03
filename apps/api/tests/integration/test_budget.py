"""The budget on real Postgres: reserve, settle, release, expiry and the HTTP usage line."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from synapse.budget import service
from synapse.budget.config import BudgetConfig, load_budget_config
from synapse.budget.core.rules import Knobs
from synapse.budget.errors import BudgetExceededError
from synapse.budget.service import Budgeter
from synapse.http.session import SESSION_COOKIE
from synapse.platform.db import Database
from synapse.platform.llm.adapters.base import Chunk, Completion, LlmRequest
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.budget import INSTANCE_ACCOUNT, CallEstimate
from synapse.platform.llm.errors import LlmProviderError
from synapse.platform.llm.gateway import LlmGateway
from synapse.platform.llm.prompts import PromptStore
from tests.integration.conftest import Stack
from tests.integration.test_identity import PASSWORD, Api
from tests.integration.test_oauth import make
from tests.integration.test_sessions import session_of, sign_in, signed_up
from tests.llm import FakeRecorder, write_prompt
from tests.llm import config as llm_config

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

KNOBS = Knobs(output_cap_tokens=2048, reservation_seconds=900, chars_per_token=3)
LIMIT = 1_000
CONFIG = BudgetConfig(limits={"free": LIMIT, "instance": 5_000}, knobs=KNOBS)
# Priced so one output token costs exactly 1 micro-USD: an estimate of 100 tokens holds 100.
HUNDRED = CallEstimate(
    input_chars=0, expected_output_tokens=100, input_per_mtok=0, output_per_mtok=1_000_000
)
# Room for a gateway call, whose estimate holds a 1024-token ceiling at the fixture's price.
WIDE = BudgetConfig(limits={"free": 12_000, "instance": 5_000}, knobs=KNOBS)
T0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


@pytest.fixture
async def database(stack: Stack) -> AsyncIterator[Database]:
    db = Database(stack.app_url)
    yield db
    await db.dispose()


def budgeter(database: Database, clock: datetime = T0, config: BudgetConfig = CONFIG) -> Budgeter:
    return Budgeter(database, config, lambda: clock)


async def balances(database: Database, user: UUID) -> tuple[int, int]:
    """(settled, reserved) for one user, read through that user's own scope."""
    async with database.user_tx(user) as uow:
        row = (
            await uow.session.execute(
                text("SELECT settled_musd, reserved_musd FROM budget_accounts")
            )
        ).one()
    return int(row[0]), int(row[1])


async def kinds(database: Database, user: UUID) -> list[str]:
    async with database.user_tx(user) as uow:
        rows = await uow.session.execute(
            text("SELECT kind FROM budget_ledger ORDER BY created_at, id")
        )
    return [str(row[0]) for row in rows]


async def test_concurrent_reservations_never_overspend(database: Database) -> None:
    user = uuid4()
    port = budgeter(database)
    results = await asyncio.gather(
        *(port.reserve(user, HUNDRED) for _ in range(25)), return_exceptions=True
    )
    granted = [r for r in results if not isinstance(r, BaseException)]
    refused = [r for r in results if isinstance(r, BudgetExceededError)]
    assert len(granted) == LIMIT // 100
    assert len(refused) == 25 - len(granted)
    assert await balances(database, user) == (0, LIMIT)


async def test_refusal_names_the_reset_date_and_writes_nothing(database: Database) -> None:
    user = uuid4()
    port = budgeter(database)
    big = CallEstimate(0, 2_000, 0, 1_000_000)
    with pytest.raises(BudgetExceededError) as refused:
        await port.reserve(user, big)
    assert refused.value.resets_on == date(2027, 1, 1)
    assert "2027-01-01" in refused.value.detail
    async with database.user_tx(user) as uow:
        count = await uow.session.execute(text("SELECT count(*) FROM budget_accounts"))
        assert count.scalar_one() == 0


async def test_settle_replaces_the_estimate_and_is_safe_to_repeat(database: Database) -> None:
    user = uuid4()
    port = budgeter(database)
    held = await port.reserve(user, HUNDRED)
    await port.settle(held, 60)
    await port.settle(held, 60)
    await port.release(held)  # a closed reservation stays closed
    assert await balances(database, user) == (60, 0)
    assert await kinds(database, user) == ["reserve", "settle"]


async def test_release_frees_the_hold_once(database: Database) -> None:
    user = uuid4()
    port = budgeter(database)
    held = await port.reserve(user, HUNDRED)
    await port.release(held)
    await port.release(held)
    assert await balances(database, user) == (0, 0)
    assert await kinds(database, user) == ["reserve", "release"]


async def test_the_sweeper_releases_expired_reservations_only(database: Database) -> None:
    user = uuid4()
    port = budgeter(database)
    old = await port.reserve(user, HUNDRED)
    fresh = await Budgeter(database, CONFIG, lambda: T0 + timedelta(seconds=800)).reserve(
        user, HUNDRED
    )
    later = T0 + timedelta(seconds=901)  # the first has expired, the second has not
    assert await service.sweep(database, now=later, config=CONFIG) >= 1
    assert await balances(database, user) == (0, 100)
    assert await service.sweep(database, now=later, config=CONFIG) == 0  # nothing left to do
    await port.settle(fresh, 40)
    assert old.id != fresh.id
    assert await balances(database, user) == (40, 0)


async def test_a_late_settle_after_the_sweeper_still_counts_the_spend(database: Database) -> None:
    user = uuid4()
    port = budgeter(database)
    held = await port.reserve(user, HUNDRED)
    await service.sweep(database, now=T0 + timedelta(hours=1), config=CONFIG)
    await port.settle(held, 70)
    assert await balances(database, user) == (70, 0)


async def test_a_new_month_starts_at_zero(database: Database) -> None:
    user = uuid4()
    november = datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
    port = budgeter(database, november)
    await port.settle(await port.reserve(user, HUNDRED), 100)
    async with database.user_tx(user) as uow:
        before = await service.usage(uow, now=november, config=CONFIG)
        after = await service.usage(uow, now=T0, config=CONFIG)
    assert (before.used_micro_usd, before.resets_on) == (100, date(2026, 12, 1))
    assert (after.used_micro_usd, after.resets_on) == (0, date(2027, 1, 1))
    await budgeter(database).reserve(user, HUNDRED)  # December opens the account afresh
    assert (await balances(database, user))[0] == 0


async def test_the_instance_account_is_charged_under_its_own_limit(database: Database) -> None:
    port = budgeter(database)
    await port.settle(await port.reserve(INSTANCE_ACCOUNT, HUNDRED), 90)
    async with database.user_tx(INSTANCE_ACCOUNT) as uow:
        usage = await service.usage(uow, now=T0, config=CONFIG)
    assert usage.limit_micro_usd == 5_000
    assert usage.used_micro_usd >= 90


async def test_a_user_sees_none_of_another_users_budget(database: Database) -> None:
    a, b = uuid4(), uuid4()
    await budgeter(database).reserve(a, HUNDRED)
    async with database.user_tx(b) as uow:
        for table in ("budget_accounts", "budget_ledger"):
            rows = await uow.session.execute(text(f"SELECT count(*) FROM {table}"))  # noqa: S608
            assert rows.scalar_one() == 0


# --- through the gateway -------------------------------------------------------------------


@pytest.fixture
def prompts(tmp_path: Path) -> Path:
    write_prompt(tmp_path, "plain", 1, "Say hi.", role="large")
    return tmp_path


def gateway_with(prompts: Path, adapter: object, port: Budgeter) -> tuple[LlmGateway, FakeRecorder]:
    recorder = FakeRecorder()
    gw = LlmGateway(
        config=llm_config(),
        prompts=PromptStore(prompts),
        adapters={"fixture": adapter},  # type: ignore[dict-item]
        recorder=recorder,
        trace_text=False,
        budget=port,
    )
    return gw, recorder


async def test_settled_spend_equals_the_cost_sent_to_langfuse(
    database: Database, prompts: Path
) -> None:
    user = uuid4()
    gw, recorder = gateway_with(
        prompts, FixtureAdapter({"plain@v1": "word " * 40}), budgeter(database, config=WIDE)
    )
    result = await gw.generate("plain@v1", user_id=user)
    langfuse_cost = recorder.only.results[0].cost_micro_usd
    assert langfuse_cost == result.cost_micro_usd
    assert langfuse_cost is not None and langfuse_cost > 0
    assert await balances(database, user) == (langfuse_cost, 0)
    async with database.user_tx(user) as uow:
        total = await uow.session.execute(
            text("SELECT sum(amount_musd) FROM budget_ledger WHERE kind = 'settle'")
        )
        assert total.scalar_one() == langfuse_cost


async def test_a_failed_provider_call_releases_the_hold(database: Database, prompts: Path) -> None:
    user = uuid4()

    class Down:
        async def complete(self, request: LlmRequest) -> Completion:
            raise LlmProviderError("unavailable")

        def stream(self, request: LlmRequest) -> object:
            raise NotImplementedError

    gw, _ = gateway_with(prompts, Down(), budgeter(database, config=WIDE))
    with pytest.raises(LlmProviderError):
        await gw.generate("plain@v1", user_id=user)
    assert await balances(database, user) == (0, 0)
    assert await kinds(database, user) == ["reserve", "release"]


async def test_no_transaction_is_open_while_the_provider_answers(
    database: Database, prompts: Path
) -> None:
    user = uuid4()
    seen: dict[str, int] = {}

    class Probe:
        async def complete(self, request: LlmRequest) -> Completion:
            async with database.engine.connect() as connection:
                count = await connection.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                        " AND state LIKE 'idle in transaction%'"
                    )
                )
                seen["open"] = int(count.scalar_one())
            return await FixtureAdapter({"plain@v1": "ok"}).complete(request)

        def stream(self, request: LlmRequest) -> AsyncIterator[Chunk]:
            raise NotImplementedError

    gw, _ = gateway_with(prompts, Probe(), budgeter(database, config=WIDE))
    await gw.generate("plain@v1", user_id=user)
    assert seen["open"] == 0


async def test_the_gateway_refuses_before_calling_when_the_budget_is_spent(
    database: Database, prompts: Path
) -> None:
    user = uuid4()
    port = budgeter(database, config=WIDE)
    await port.settle(await port.reserve(user, HUNDRED), 3_000)  # 9_000 left; a call holds 10_240
    calls: list[int] = []

    class Counting:
        async def complete(self, request: LlmRequest) -> Completion:
            calls.append(1)
            raise AssertionError("the provider must not be called")

        def stream(self, request: LlmRequest) -> AsyncIterator[Chunk]:
            raise NotImplementedError

    gw, recorder = gateway_with(prompts, Counting(), port)
    with pytest.raises(BudgetExceededError):
        await gw.generate("plain@v1", user_id=user)
    assert calls == [] and recorder.generations == []
    assert await balances(database, user) == (3_000, 0)


# --- HTTP and self-host --------------------------------------------------------------------


@pytest.fixture
def hosted_api(stack: Stack) -> Iterator[Api]:
    yield from make(stack, feature_budgets="true")


@pytest.fixture
def self_host_api(stack: Stack) -> Iterator[Api]:
    yield from make(stack)


def token_of(api: Api) -> str:
    email = signed_up(api)
    return session_of(sign_in(api, email, PASSWORD))


def usage_of(api: Api, token: str) -> dict[str, object]:
    response = api.client.get("/v1/usage", headers={"Cookie": f"{SESSION_COOKIE}={token}"})
    assert response.status_code == 200, response.text
    body: dict[str, object] = response.json()
    return body


def test_usage_starts_at_zero_with_the_free_limit_and_the_reset_date(hosted_api: Api) -> None:
    body = usage_of(hosted_api, token_of(hosted_api))
    assert body["used_micro_usd"] == 0
    assert body["limit_micro_usd"] == 500_000
    first_of_next_month = date.fromisoformat(str(body["resets_on"]))
    assert first_of_next_month.day == 1
    assert first_of_next_month > datetime.now(UTC).date()


def test_usage_needs_a_session(hosted_api: Api) -> None:
    assert hosted_api.client.get("/v1/usage").status_code == 401


def test_usage_shows_what_the_user_has_spent(hosted_api: Api, stack: Stack) -> None:
    token = token_of(hosted_api)
    me = hosted_api.client.get("/v1/me", headers={"Cookie": f"{SESSION_COOKIE}={token}"})
    user = UUID(me.json()["id"])
    assert isinstance(hosted_api.client.app.state.budget, Budgeter)  # type: ignore[attr-defined]

    async def spend() -> None:
        # Its own engine: the app's belongs to the test client's event loop.
        db = Database(stack.app_url)
        try:
            port = budgeter(db, datetime.now(UTC), config=load_budget_config())
            await port.settle(await port.reserve(user, HUNDRED), 31)
        finally:
            await db.dispose()

    asyncio.run(spend())
    assert usage_of(hosted_api, token)["used_micro_usd"] == 31


def test_self_host_has_no_budget_and_writes_no_rows(self_host_api: Api, stack: Stack) -> None:
    assert self_host_api.client.app.state.budget is None  # type: ignore[attr-defined]
    body = usage_of(self_host_api, token_of(self_host_api))
    assert body["limit_micro_usd"] is None and body["used_micro_usd"] == 0

    async def count() -> int:
        db = Database(stack.app_url)
        try:
            async with db.user_tx(uuid4()) as uow:
                rows = await uow.session.execute(text("SELECT count(*) FROM budget_ledger"))
                return int(rows.scalar_one())
        finally:
            await db.dispose()

    assert asyncio.run(count()) == 0


def test_a_budget_refusal_is_problem_json_with_status_402(hosted_api: Api) -> None:
    app = hosted_api.client.app

    async def spend() -> None:
        raise BudgetExceededError(date(2027, 1, 1))

    app.add_api_route("/v1/test/spend", spend, methods=["GET"])  # type: ignore[attr-defined]

    response = TestClient(app).get("/v1/test/spend")
    assert response.status_code == 402
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["code"] == "budget_exceeded"
    assert "2027-01-01" in body["detail"]
