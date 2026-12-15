"""The loop's shared mode: a shared step is charged to the instance account and names no learner.

The fake budget records the account each reservation is made against, so the tests can see who
pays for a step. The learner's own loop is the control case.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest

from synapse.agents.core.loop import LoopLimits
from synapse.agents.core.stops import StopReason
from synapse.agents.runner import LoopOutcome, LoopStep, run_loop
from synapse.agents.tools import Tool, ToolArguments, ToolContext
from synapse.platform.db import UnitOfWork, UserScope
from synapse.platform.llm.adapters.base import LlmRequest, StepCompletion
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.budget import INSTANCE_ACCOUNT
from synapse.platform.llm.steps import FinalAnswer, StepOutcome
from tests.llm import FakeBudget, FakeRecorder, gateway, write_prompt

pytestmark = pytest.mark.anyio

PROMPT = "agent_loop@v1"
NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
LEARNER = UUID(int=7)


@dataclass(frozen=True)
class FakeUow:
    scope: UserScope


class Spy(FixtureAdapter):
    def __init__(self, steps: list[StepOutcome]) -> None:
        super().__init__(steps={PROMPT: steps})
        self.requests: list[LlmRequest] = []

    async def complete_step(self, request: LlmRequest) -> StepCompletion:
        self.requests.append(request)
        return await super().complete_step(request)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    write_prompt(tmp_path, "agent_loop", 1, "Read the data, call a tool or answer.")
    return tmp_path


async def run(
    root: Path, *, shared: bool, budget: FakeBudget
) -> tuple[LoopOutcome, list[LoopStep]]:
    steps: list[LoopStep] = []

    async def observe(step: LoopStep) -> None:
        steps.append(step)

    spy = Spy([FinalAnswer("done here")])
    outcome = await run_loop(
        gateway=gateway(root, FakeRecorder(), spy, budget=budget),
        uow=cast(UnitOfWork, FakeUow(UserScope(LEARNER))),
        now=NOW,
        clock=lambda: 0.0,
        prompt_id=PROMPT,
        request="map a topic",
        tools=[NOOP],
        limits=LIMITS,
        observe=observe,
        shared=shared,
    )
    return outcome, steps


class NoArguments(ToolArguments):
    pass


async def _nothing(ctx: ToolContext, args: NoArguments) -> dict[str, str]:
    return {}


NOOP = Tool("noop", "Does nothing.", NoArguments, _nothing)
LIMITS = LoopLimits(
    max_steps=4,
    max_tool_calls=4,
    max_result_chars=400,
    max_cost_musd=10**9,
    deadline_seconds=600,
)


async def test_a_shared_step_is_charged_to_the_instance_account(root: Path) -> None:
    budget = FakeBudget()
    outcome, steps = await run(root, shared=True, budget=budget)
    assert budget.accounts == [INSTANCE_ACCOUNT]
    assert LEARNER not in budget.accounts
    assert [s.shared for s in steps] == [True]
    assert outcome.prompt_id == PROMPT
    assert outcome.model is not None


async def test_a_learner_step_is_charged_to_the_learner(root: Path) -> None:
    budget = FakeBudget()
    _, steps = await run(root, shared=False, budget=budget)
    assert budget.accounts == [LEARNER]
    assert [s.shared for s in steps] == [False]


async def test_a_shared_loop_still_ends_with_its_answer(root: Path) -> None:
    outcome, _ = await run(root, shared=True, budget=FakeBudget())
    assert outcome.stop is StopReason.DONE
    assert outcome.answer == "done here"
