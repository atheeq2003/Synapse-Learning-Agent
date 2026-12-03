"""The gateway reserves before a call and settles the cost it recorded, or releases."""

import types
from collections.abc import AsyncGenerator
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from synapse.budget.errors import BudgetExceededError
from synapse.platform.llm.adapters.base import Chunk, Completion, LlmRequest, Usage
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.budget import INSTANCE_ACCOUNT
from synapse.platform.llm.errors import LlmProviderError
from tests.llm import GOOD_SCHEMA, FakeBudget, FakeRecorder, gateway, write_prompt

pytestmark = pytest.mark.anyio

GOOD = '{"title": "T", "points": ["a"]}'


@pytest.fixture
def root(tmp_path: Path, schemas: types.ModuleType) -> Path:
    write_prompt(tmp_path, "plain", 1, "Say hi.", role="large")
    write_prompt(tmp_path, "facts", 1, "Facts.", schema=GOOD_SCHEMA)
    return tmp_path


class Billed:
    """Fails after the provider billed tokens (a truncated answer)."""

    async def complete(self, request: LlmRequest) -> Completion:
        raise LlmProviderError("truncated", usage=Usage(1000, 2000))

    def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
        raise NotImplementedError


async def test_generate_settles_the_cost_the_generation_recorded(root: Path) -> None:
    recorder, budget = FakeRecorder(), FakeBudget()
    gw = gateway(root, recorder, FixtureAdapter({"plain@v1": "x" * 400}), budget=budget)
    result = await gw.generate("plain@v1", user_id=uuid4())
    recorded = recorder.only.results[0].cost_micro_usd
    assert recorded == result.cost_micro_usd > 0
    assert budget.events == [("reserve", None), ("settle", recorded)]


async def test_a_failure_with_no_usage_releases(root: Path) -> None:
    budget = FakeBudget()

    class Down:
        async def complete(self, request: LlmRequest) -> Completion:
            raise LlmProviderError("unavailable")

        def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
            raise NotImplementedError

    gw = gateway(root, FakeRecorder(), Down(), budget=budget)
    with pytest.raises(LlmProviderError):
        await gw.generate("plain@v1", user_id=uuid4())
    assert budget.events == [("reserve", None), ("release", None)]


async def test_a_billed_but_unusable_answer_settles(root: Path) -> None:
    recorder, budget = FakeRecorder(), FakeBudget()
    gw = gateway(root, recorder, Billed(), budget=budget)
    with pytest.raises(LlmProviderError):
        await gw.generate("plain@v1", user_id=uuid4())
    cost = recorder.only.results[0].cost_micro_usd
    assert cost is not None and cost > 0
    assert budget.events == [("reserve", None), ("settle", cost)]


async def test_invalid_structured_output_settles_its_cost(root: Path) -> None:
    recorder, budget = FakeRecorder(), FakeBudget()
    gw = gateway(root, recorder, FixtureAdapter({"facts@v1": "not json " * 20}), budget=budget)
    from synapse.platform.llm.errors import LlmOutputInvalid
    from tests.llm import Facts

    with pytest.raises(LlmOutputInvalid):
        await gw.structured(Facts, "facts@v1", user_id=uuid4())
    cost = recorder.only.results[0].cost_micro_usd
    assert budget.events == [("reserve", None), ("settle", cost)]


async def test_a_refused_call_runs_nothing_and_records_nothing(root: Path) -> None:
    recorder = FakeRecorder()
    budget = FakeBudget(refuse=BudgetExceededError(date(2027, 1, 1)))

    class Never:
        async def complete(self, request: LlmRequest) -> Completion:
            raise AssertionError("the provider must not be called")

        def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
            raise AssertionError("the provider must not be called")

    gw = gateway(root, recorder, Never(), budget=budget)
    with pytest.raises(BudgetExceededError):
        await gw.generate("plain@v1", user_id=uuid4())
    with pytest.raises(BudgetExceededError):
        _ = [piece async for piece in gw.stream("plain@v1", user_id=uuid4())]
    assert recorder.generations == []
    assert budget.events == []


async def test_stream_settles_after_the_last_piece(root: Path) -> None:
    recorder, budget = FakeRecorder(), FakeBudget()
    gw = gateway(root, recorder, FixtureAdapter({"plain@v1": "y" * 100}), budget=budget)
    pieces = [p async for p in gw.stream("plain@v1", user_id=uuid4())]
    assert pieces[-1].done is not None
    assert budget.events == [("reserve", None), ("settle", pieces[-1].done.cost_micro_usd)]


async def test_a_stream_closed_early_settles_the_cost_of_what_was_generated(root: Path) -> None:
    recorder, budget = FakeRecorder(), FakeBudget()
    gw = gateway(root, recorder, FixtureAdapter({"plain@v1": "y" * 100}), budget=budget)
    stream = gw.stream("plain@v1", user_id=uuid4())
    await anext(stream)
    await stream.aclose()
    cost = recorder.only.results[0].cost_micro_usd
    assert cost is not None
    assert budget.events == [("reserve", None), ("settle", cost)]


async def test_shared_content_charges_the_instance_account(root: Path) -> None:
    budget = FakeBudget()
    gw = gateway(root, FakeRecorder(), FixtureAdapter({"plain@v1": "hi"}), budget=budget)
    await gw.generate("plain@v1", shared=True)
    user = uuid4()
    await gw.generate("plain@v1", user_id=user)
    assert budget.accounts == [INSTANCE_ACCOUNT, user]
    assert isinstance(budget.accounts[1], UUID)


async def test_a_call_must_name_its_account(root: Path) -> None:
    budget = FakeBudget()
    gw = gateway(root, FakeRecorder(), FixtureAdapter({"plain@v1": "hi"}), budget=budget)
    with pytest.raises(ValueError, match="user_id"):
        await gw.generate("plain@v1")
    with pytest.raises(ValueError, match="user_id"):
        await gw.generate("plain@v1", user_id=uuid4(), shared=True)
    with pytest.raises(ValueError, match="user_id"):
        _ = [piece async for piece in gw.stream("plain@v1")]
    assert budget.events == []


async def test_a_budget_that_fails_to_settle_does_not_fail_the_call(root: Path) -> None:
    class Broken(FakeBudget):
        async def settle(self, reservation: object, cost_micro_usd: int) -> None:
            raise RuntimeError("db down")

    gw = gateway(root, FakeRecorder(), FixtureAdapter({"plain@v1": "hi"}), budget=Broken())
    assert (await gw.generate("plain@v1", user_id=uuid4())).text == "hi"


async def test_without_a_budget_nothing_is_reserved(root: Path) -> None:
    gw = gateway(root, FakeRecorder(), FixtureAdapter({"plain@v1": "hi"}))
    assert (await gw.generate("plain@v1", user_id=uuid4())).text == "hi"


async def test_the_estimate_holds_the_prompts_expected_output_not_max_tokens(
    tmp_path: Path,
) -> None:
    (tmp_path / "e").mkdir()
    (tmp_path / "e" / "v1.md").write_text(
        "---\nname: e\nversion: 1\nrole: small\nmax_tokens: 8000\nexpected_output_tokens: 300\n"
        "---\nHi.\n",
        encoding="utf-8",
    )
    seen: list[object] = []

    class Spy(FakeBudget):
        async def reserve(self, account_user_id: object, estimate: object) -> object:  # type: ignore[override]
            seen.append(estimate)
            return await super().reserve(account_user_id, estimate)

    gw = gateway(tmp_path, FakeRecorder(), FixtureAdapter({"e@v1": "ok"}), budget=Spy())
    await gw.generate("e@v1", user_id=uuid4())
    assert getattr(seen[0], "expected_output_tokens") == 300  # noqa: B009
