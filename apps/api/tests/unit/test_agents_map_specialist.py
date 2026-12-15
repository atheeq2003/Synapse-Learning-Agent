"""The map specialist with fake ports: cached, refused, stored, and every proposal refusal.

The loop is a canned outcome (the real loop is tested in the runner tests and the database paths in
the integration tests). What is checked here is the decision the specialist makes on each outcome.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest

import synapse.budget.service as budget_service
from synapse.agents.core import proposal
from synapse.agents.core.stops import StopReason
from synapse.agents.runner import LoopOutcome
from synapse.agents.specialists import map as specialist
from synapse.agents.tools import Tool
from synapse.budget.config import BudgetConfig
from synapse.budget.errors import MapAllowanceExceededError
from synapse.budget.service import default_config
from synapse.graph.service import CachedMap, StoredProposal, WrittenMap
from synapse.platform.db import UnitOfWork

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
TOPIC = "Calculus"
ROOT_ID = UUID(int=1)
WRITTEN = WrittenMap(
    base_map_id=UUID(int=2),
    root_concept_id=ROOT_ID,
    nodes=3,
    edges=2,
    cycle_drops=(),
    self_drops=0,
)
GOOD = (
    '{"nodes": [{"name": "Limits", "description": "A"},'
    ' {"name": "Functions", "description": "B"}],'
    ' "links": [{"prerequisite": "Functions", "dependent": "Limits"},'
    ' {"prerequisite": "Limits", "dependent": "Calculus"}]}'
)


@asynccontextmanager
async def _scope() -> AsyncIterator[UnitOfWork]:
    yield cast(UnitOfWork, object())


def answer(text: str) -> LoopOutcome:
    return LoopOutcome(
        stop=StopReason.DONE,
        answer=text,
        steps=2,
        tool_calls=1,
        cost_musd=0,
        prompt_id="agent_map@v1",
        model="fixture-large",
    )


@dataclass
class FakeContext:
    """What the specialist reads from its run, with the loop answered by `outcome`."""

    outcome: LoopOutcome | None = None
    request: str = TOPIC
    now: datetime = NOW
    loops: list[dict[str, Any]] = field(default_factory=list)

    def unit_of_work(self) -> Any:
        return _scope()

    async def loop(
        self, *, prompt_id: str, tools: Sequence[Tool], shared: bool = False
    ) -> LoopOutcome:
        self.loops.append(
            {"prompt_id": prompt_id, "tools": tuple(t.name for t in tools), "shared": shared}
        )
        assert self.outcome is not None
        return self.outcome


@dataclass
class FakePorts:
    cached_map: CachedMap | None = None
    verdict: str = "ok"
    stored: StoredProposal = field(default_factory=lambda: StoredProposal(WRITTEN, None))
    stores: list[dict[str, Any]] = field(default_factory=list)
    hooks: list[WrittenMap] = field(default_factory=list)
    raising_hook: bool = False
    # What a read sees once a store has been attempted (a concurrent run may have stored it).
    cached_after_store: CachedMap | None = None

    def ports(self) -> specialist.MapPorts:
        async def cached(uow: UnitOfWork, topic: str) -> CachedMap | None:
            if self.stores:
                return self.cached_after_store
            return self.cached_map

        async def policy(topic: str) -> Any:
            return self.verdict

        async def store(
            topic: str, checked: proposal.CheckedMap, prompt_id: str, model: str
        ) -> StoredProposal:
            self.stores.append(
                {"topic": topic, "nodes": len(checked.nodes), "prompt": prompt_id, "model": model}
            )
            return self.stored

        async def hook(written: WrittenMap) -> None:
            if self.raising_hook:
                raise RuntimeError("the hook failed")
            self.hooks.append(written)

        return specialist.MapPorts(cached=cached, policy=policy, store=store, after_commit=(hook,))


def settings(budget: BudgetConfig | None = None) -> specialist.MapSettings:
    return specialist.MapSettings(max_nodes=10, max_depth=3, budget_config=budget)


async def explore(ctx: FakeContext, ports: FakePorts, budget: BudgetConfig | None = None) -> Any:
    return await specialist.explore_map(ctx, ports=ports.ports(), settings=settings(budget))


async def test_a_cached_map_ends_done_with_no_model_call() -> None:
    ctx = FakeContext()
    ports = FakePorts(cached_map=CachedMap(UUID(int=9), ("Limits", "Calculus")))
    result = await explore(ctx, ports)
    assert result.stop is StopReason.DONE
    assert "already stored" in result.answer
    assert ctx.loops == []
    assert ports.stores == []


async def test_a_refused_topic_never_reaches_the_loop() -> None:
    ctx = FakeContext()
    result = await explore(ctx, FakePorts(verdict="refused"))
    assert result.stop is StopReason.REFUSED
    assert result.answer == proposal.POLICY_REFUSAL
    assert ctx.loops == []


async def test_an_unavailable_policy_check_ends_the_run_in_error() -> None:
    result = await explore(FakeContext(), FakePorts(verdict="unavailable"))
    assert result.stop is StopReason.ERROR


async def test_an_empty_or_long_topic_is_refused_before_anything_runs() -> None:
    for text in ("   ", "x" * (proposal.MAX_NAME_CHARS + 1)):
        ctx = FakeContext(request=text)
        result = await explore(ctx, FakePorts())
        assert result.stop is StopReason.REFUSED
        assert result.answer == proposal.TOPIC_REFUSAL
        assert ctx.loops == []


async def test_a_new_map_runs_the_four_map_tools_as_shared_content_and_is_stored() -> None:
    ctx = FakeContext(outcome=answer(GOOD))
    ports = FakePorts()
    result = await explore(ctx, ports)
    assert len(ctx.loops) == 1
    assert ctx.loops[0]["prompt_id"] == specialist.PROMPT_ID
    assert ctx.loops[0]["shared"] is True
    assert set(ctx.loops[0]["tools"]) == {
        "search_concepts",
        "read_edges",
        "read_base_map",
        "check_cycle",
    }
    assert ports.stores == [
        {"topic": TOPIC, "nodes": 3, "prompt": "agent_map@v1", "model": "fixture-large"}
    ]
    assert ports.hooks == [WRITTEN]
    assert result.stop is StopReason.DONE
    assert "checked and stored" in result.answer


async def test_a_loop_that_stopped_early_passes_its_stop_reason_on() -> None:
    stopped = LoopOutcome(stop=StopReason.BUDGET, answer=None, steps=1, tool_calls=0, cost_musd=0)
    ports = FakePorts()
    result = await explore(FakeContext(outcome=stopped), ports)
    assert result.stop is StopReason.BUDGET
    assert ports.stores == []


async def test_a_cancelled_loop_ends_done_and_stores_nothing() -> None:
    cancelled = LoopOutcome(
        stop=StopReason.DONE, answer=None, steps=0, tool_calls=0, cost_musd=0, cancelled=True
    )
    ports = FakePorts()
    result = await explore(FakeContext(outcome=cancelled), ports)
    assert result.stop is StopReason.DONE
    assert result.cancelled is True
    assert ports.stores == []


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("not json at all", "schema"),
        ('{"nodes": [], "links": [], "extra": 1}', "schema"),  # a field the schema does not have
        (
            '{"nodes": [{"name": "A"}, {"name": "B"}],'
            ' "links": [{"prerequisite": "A", "dependent": "Calculus"},'
            ' {"prerequisite": "B", "dependent": "A"},'
            ' {"prerequisite": "A", "dependent": "B"}]}',
            "cycle",
        ),
        (
            '{"nodes": [{"name": "A"}, {"name": "a"}],'
            ' "links": [{"prerequisite": "A", "dependent": "Calculus"}]}',
            "duplicate",
        ),
        (
            '{"nodes": ['
            + ",".join(f'{{"name": "N{i}"}}' for i in range(12))
            + '], "links": ['
            + ",".join(f'{{"prerequisite": "N{i}", "dependent": "Calculus"}}' for i in range(12))
            + "]}",
            "node_cap",
        ),
    ],
)
async def test_an_invalid_proposal_is_refused_with_its_reason_and_stored_nothing(
    text: str, reason: str
) -> None:
    ports = FakePorts()
    result = await explore(FakeContext(outcome=answer(text)), ports)
    assert result.stop is StopReason.REFUSED
    assert result.answer == proposal.REFUSAL_TEXT[cast(proposal.Refusal, reason)]
    assert ports.stores == []
    assert ports.hooks == []


async def test_a_store_refused_at_write_time_is_refused_and_runs_no_hook() -> None:
    ports = FakePorts(stored=StoredProposal(None, "cycle"))
    result = await explore(FakeContext(outcome=answer(GOOD)), ports)
    assert result.stop is StopReason.REFUSED
    assert result.answer == proposal.REFUSAL_TEXT["cycle"]
    assert ports.hooks == []


async def test_a_map_stored_by_a_concurrent_run_is_served_not_refused() -> None:
    stored_by_other = CachedMap(UUID(int=7), ("Limits", "Calculus"))
    ports = FakePorts(stored=StoredProposal(None, "stored"), cached_after_store=stored_by_other)
    result = await explore(FakeContext(outcome=answer(GOOD)), ports)
    assert result.stop is StopReason.DONE
    assert "already stored" in result.answer
    assert ports.hooks == []


async def test_a_failing_hook_never_undoes_the_stored_map() -> None:
    ports = FakePorts(raising_hook=True)
    result = await explore(FakeContext(outcome=answer(GOOD)), ports)
    assert result.stop is StopReason.DONE
    assert ports.stores != []


async def test_the_allowance_is_claimed_before_the_loop_and_a_refusal_ends_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claimed: list[datetime] = []

    async def refuse(uow: UnitOfWork, *, now: datetime, config: BudgetConfig) -> None:
        claimed.append(now)
        raise MapAllowanceExceededError(datetime(2026, 12, 16, tzinfo=UTC))

    monkeypatch.setattr(budget_service, "claim_new_map", refuse)
    ctx = FakeContext(outcome=answer(GOOD))
    result = await explore(ctx, FakePorts(), budget=default_config())
    assert claimed == [NOW]
    assert result.stop is StopReason.REFUSED
    assert result.answer == proposal.ALLOWANCE_REFUSAL
    assert ctx.loops == []


async def test_a_new_map_within_the_allowance_claims_it_then_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claimed: list[str] = []

    async def allow(uow: UnitOfWork, *, now: datetime, config: BudgetConfig) -> None:
        claimed.append("claimed")

    monkeypatch.setattr(budget_service, "claim_new_map", allow)
    ctx = FakeContext(outcome=answer(GOOD))
    result = await explore(ctx, FakePorts(), budget=default_config())
    assert claimed == ["claimed"]
    assert result.stop is StopReason.DONE
    assert len(ctx.loops) == 1


async def test_a_cached_map_does_not_use_the_allowance(monkeypatch: pytest.MonkeyPatch) -> None:
    async def never(uow: UnitOfWork, *, now: datetime, config: BudgetConfig) -> None:
        raise AssertionError("a cached map must not claim the allowance")

    monkeypatch.setattr(budget_service, "claim_new_map", never)
    ports = FakePorts(cached_map=CachedMap(UUID(int=9), ("Calculus",)))
    result = await explore(FakeContext(), ports, budget=default_config())
    assert result.stop is StopReason.DONE


def test_the_worker_and_the_map_agent_store_through_the_same_write() -> None:
    from synapse.graph import mapbuild, service

    assert vars(mapbuild)["write_base_map"] is service.write_base_map


def test_the_factory_returns_a_specialist_the_run_job_can_call() -> None:
    run = specialist.map_specialist(FakePorts().ports(), settings())
    assert callable(run)


def test_every_refusal_reason_has_a_fixed_sentence() -> None:
    assert set(proposal.REFUSAL_TEXT) == {
        "schema",
        "duplicate",
        "cycle",
        "node_cap",
        "depth",
        "unlinked",
    }
