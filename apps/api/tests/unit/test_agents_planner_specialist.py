"""The planner specialist with fake context, reads and loop: what it asks for, what it stores and
how each refusal ends the run. The loop is tested in the runner tests and the database paths in
the integration tests."""

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest

from synapse.agents import service
from synapse.agents.core.plan import PlanProposal
from synapse.agents.core.stops import StopReason
from synapse.agents.repository import PlanInput
from synapse.agents.runner import LoopOutcome
from synapse.agents.specialists import planner
from synapse.agents.tools import Tool
from synapse.graph import service as graph
from synapse.learning import service as learning
from synapse.platform.db import UnitOfWork

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
RUN = UUID(int=50)
A, B = UUID(int=1), UUID(int=2)
LEARNER_MAP = graph.LearnerMap(
    names={A: "Limits", B: "Derivative"},
    prerequisites={B: frozenset({A})},
)
GOOD = {"days": [{"day": 1, "items": [{"concept_id": str(A), "kind": "learn", "minutes": 20}]}]}
OUT_OF_ORDER = {
    "days": [
        {"day": 1, "items": [{"concept_id": str(B), "kind": "learn", "minutes": 20}]},
        {"day": 2, "items": [{"concept_id": str(A), "kind": "learn", "minutes": 20}]},
    ]
}
FIXED = {
    "days": [
        {"day": 1, "items": [{"concept_id": str(A), "kind": "learn", "minutes": 20}]},
        {"day": 2, "items": [{"concept_id": str(B), "kind": "learn", "minutes": 20}]},
    ]
}


def done(answer: dict[str, Any] | str) -> LoopOutcome:
    text = answer if isinstance(answer, str) else json.dumps(answer)
    return LoopOutcome(
        stop=StopReason.DONE,
        answer=text,
        steps=1,
        tool_calls=0,
        cost_musd=0,
        prompt_id="agent_planner@v1",
        model="fixture-large",
    )


@asynccontextmanager
async def _scope() -> AsyncIterator[UnitOfWork]:
    yield cast(UnitOfWork, object())


@dataclass
class FakeContext:
    outcomes: list[LoopOutcome]
    plan: PlanInput | None = field(
        default_factory=lambda: PlanInput(datetime(2026, 12, 16).date(), 60)
    )
    request: str = "Learn calculus by Friday"
    run_id: UUID = RUN
    now: datetime = NOW
    loops: list[Sequence[tuple[str, str]]] = field(default_factory=list)

    def unit_of_work(self) -> Any:
        return _scope()

    async def loop(
        self,
        *,
        prompt_id: str,
        tools: Sequence[Tool],
        shared: bool = False,
        context: Sequence[tuple[str, str]] = (),
    ) -> LoopOutcome:
        assert prompt_id == "agent_planner@v1"
        assert [tool.name for tool in tools] == list(planner.PLANNER_TOOLS)
        self.loops.append(context)
        return self.outcomes.pop(0)


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Record what the specialist stores instead of writing it."""
    calls: list[dict[str, Any]] = []

    async def store(uow: Any, **kwargs: Any) -> UUID:
        calls.append(kwargs)
        return UUID(int=77)

    async def learner(uow: Any) -> graph.LearnerMap:
        return LEARNER_MAP

    async def states(uow: Any, ids: Any, *, now: datetime) -> dict[UUID, str]:
        return {}  # nothing held: every prerequisite must be planned

    async def dues(uow: Any) -> dict[UUID, datetime]:
        return {}

    monkeypatch.setattr(service, "store_plan", store)
    monkeypatch.setattr(graph, "learner_map", learner)
    monkeypatch.setattr(learning, "states_for", states)
    monkeypatch.setattr(learning, "review_due_times", dues)
    return calls


async def test_a_valid_plan_is_stored_as_proposed_and_the_run_is_done(
    stored: list[dict[str, Any]],
) -> None:
    ctx = FakeContext([done(GOOD)])
    result = await planner.plan(ctx)
    assert result.stop is StopReason.DONE
    assert result.answer == "A 1-day plan is ready to accept."
    assert len(stored) == 1
    assert stored[0]["run_id"] == RUN
    assert stored[0]["goal"] == "Learn calculus by Friday"
    assert stored[0]["plan"] == ctx.plan
    assert isinstance(stored[0]["proposal"], PlanProposal)
    assert len(ctx.loops) == 1


async def test_a_plan_that_breaks_order_is_sent_back_once_and_the_fix_is_stored(
    stored: list[dict[str, Any]],
) -> None:
    ctx = FakeContext([done(OUT_OF_ORDER), done(FIXED)])
    result = await planner.plan(ctx)
    assert result.stop is StopReason.DONE
    assert len(ctx.loops) == 2
    first, second = ctx.loops
    assert "problems" not in dict(first)
    problems = dict(second)["problems"]
    assert "placed before one of its prerequisites" in problems
    assert len(stored) == 1
    assert stored[0]["proposal"].days[1].items[0].concept_id == B


async def test_a_plan_that_stays_invalid_ends_refused_and_stores_nothing(
    stored: list[dict[str, Any]],
) -> None:
    ctx = FakeContext([done(OUT_OF_ORDER), done(OUT_OF_ORDER)])
    result = await planner.plan(ctx)
    assert result.stop is StopReason.REFUSED
    assert result.answer == planner.REFUSAL_TEXT["checks"]
    assert len(ctx.loops) == 2
    assert stored == []


async def test_an_answer_that_is_not_a_plan_is_sent_back_then_refused(
    stored: list[dict[str, Any]],
) -> None:
    ctx = FakeContext([done("sure, here is a plan"), done('{"days": []}')])
    result = await planner.plan(ctx)
    assert result.stop is StopReason.REFUSED
    assert "not one plan object" in dict(ctx.loops[1])["problems"]
    assert stored == []


async def test_a_run_without_a_deadline_and_time_is_refused_before_any_model_call(
    stored: list[dict[str, Any]],
) -> None:
    ctx = FakeContext([], plan=None)
    result = await planner.plan(ctx)
    assert result.stop is StopReason.REFUSED
    assert result.answer == planner.REFUSAL_TEXT["inputs"]
    assert ctx.loops == []


async def test_a_deadline_before_today_is_refused_before_any_model_call(
    stored: list[dict[str, Any]],
) -> None:
    ctx = FakeContext([], plan=PlanInput(datetime(2026, 12, 14).date(), 60))
    result = await planner.plan(ctx)
    assert result.stop is StopReason.REFUSED
    assert ctx.loops == []


async def test_a_learner_with_no_map_is_refused_before_any_model_call(
    stored: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def empty(uow: Any) -> graph.LearnerMap:
        return graph.LearnerMap(names={}, prerequisites={})

    monkeypatch.setattr(graph, "learner_map", empty)
    ctx = FakeContext([])
    result = await planner.plan(ctx)
    assert result.stop is StopReason.REFUSED
    assert result.answer == planner.REFUSAL_TEXT["map"]
    assert ctx.loops == []


async def test_a_loop_that_ran_out_of_budget_ends_with_its_stop_and_stores_nothing(
    stored: list[dict[str, Any]],
) -> None:
    budget = LoopOutcome(StopReason.BUDGET, None, 0, 0, 0)
    result = await planner.plan(FakeContext([budget]))
    assert result.stop is StopReason.BUDGET
    assert stored == []


async def test_a_cancelled_loop_stores_nothing(stored: list[dict[str, Any]]) -> None:
    cancelled = LoopOutcome(StopReason.DONE, None, 0, 0, 0, cancelled=True)
    result = await planner.plan(FakeContext([cancelled]))
    assert result.stop is StopReason.DONE
    assert result.cancelled
    assert stored == []


async def test_the_planner_sees_its_map_and_dues_as_quoted_data(
    stored: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def dues(uow: Any) -> dict[UUID, datetime]:
        return {B: datetime(2026, 12, 15, 8, 0, tzinfo=UTC)}

    async def states(uow: Any, ids: Any, *, now: datetime) -> dict[UUID, str]:
        return {A: "learned", B: "fading"}

    monkeypatch.setattr(learning, "review_due_times", dues)
    monkeypatch.setattr(learning, "states_for", states)
    review = {
        "days": [{"day": 1, "items": [{"concept_id": str(B), "kind": "review", "minutes": 20}]}]
    }
    ctx = FakeContext([done(review)])
    await planner.plan(ctx)
    blocks = dict(ctx.loops[0])
    assert blocks["goal"] == "Learn calculus by Friday"
    assert "Plan at most 2 days." in blocks["dates"]
    assert f"{B} | Derivative | fading | needs: {A}" in blocks["map"]
    assert f"{B} | Derivative | review on plan day 1" in blocks["reviews"]
