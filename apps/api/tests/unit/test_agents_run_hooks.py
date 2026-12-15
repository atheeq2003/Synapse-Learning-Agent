"""The loop's hooks for a run job: the per-turn observer, the cancel check, and tools that open
their own user-scoped unit of work. The model is a fixture adapter that replays a sequence."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from pydantic import Field

from synapse.agents.core.loop import LoopLimits
from synapse.agents.core.stops import StopReason
from synapse.agents.runner import LoopStep, run_loop
from synapse.agents.tools import Tool, ToolArguments, ToolContext
from synapse.platform.db import UnitOfWork, UserScope
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.steps import FinalAnswer, StepOutcome, ToolCall
from tests.llm import FakeRecorder, gateway, write_prompt

pytestmark = pytest.mark.anyio

PROMPT = "agent_loop@v1"
NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
LEARNER = UUID(int=42)
ROOM = LoopLimits(
    max_steps=8,
    max_tool_calls=6,
    max_result_chars=400,
    max_cost_musd=10**9,
    deadline_seconds=600,
)


@dataclass(frozen=True)
class FakeUow:
    scope: UserScope


class EchoArguments(ToolArguments):
    text: str = Field(max_length=40)


def echo(seen: list[str]) -> Tool:
    async def handler(ctx: ToolContext, args: EchoArguments) -> dict[str, Any]:
        seen.append(args.text)
        return {"echo": args.text}

    return Tool("echo", "Echo the text back.", EchoArguments, handler)


def scripted(steps: list[StepOutcome]) -> FixtureAdapter:
    return FixtureAdapter(steps={PROMPT: steps})


@pytest.fixture
def root(tmp_path: Path) -> Path:
    write_prompt(tmp_path, "agent_loop", 1, "Read the data, call a tool or answer.")
    return tmp_path


@asynccontextmanager
async def scoped(uow: UnitOfWork) -> AsyncIterator[UnitOfWork]:
    yield uow


async def test_the_observer_sees_each_turn_with_its_tool_and_its_result(root: Path) -> None:
    seen: list[str] = []
    steps: list[LoopStep] = []

    async def observe(step: LoopStep) -> None:
        steps.append(step)

    adapter = scripted([ToolCall("echo", {"text": "hi"}), FinalAnswer("done!")])
    outcome = await run_loop(
        gateway=gateway(root, FakeRecorder(), adapter),
        uow=cast(UnitOfWork, FakeUow(UserScope(LEARNER))),
        now=NOW,
        clock=lambda: 0.0,
        prompt_id=PROMPT,
        request="hello",
        tools=[echo(seen)],
        limits=ROOM,
        observe=observe,
    )
    assert outcome.stop is StopReason.DONE
    assert outcome.answer == "done!"
    assert [(s.step, s.kind, s.tool) for s in steps] == [(1, "tool", "echo"), (2, "final", None)]
    assert steps[0].result is not None and "hi" in steps[0].result
    assert steps[0].arguments is not None
    assert steps[1].result is None and steps[1].arguments is None


async def test_a_refused_step_is_observed_without_a_result(root: Path) -> None:
    steps: list[LoopStep] = []

    async def observe(step: LoopStep) -> None:
        steps.append(step)

    adapter = scripted([ToolCall("no_such_tool", {}), FinalAnswer("fine")])
    await run_loop(
        gateway=gateway(root, FakeRecorder(), adapter),
        uow=cast(UnitOfWork, FakeUow(UserScope(LEARNER))),
        now=NOW,
        clock=lambda: 0.0,
        prompt_id=PROMPT,
        request="hello",
        tools=[echo([])],
        limits=ROOM,
        observe=observe,
    )
    assert [(s.kind, s.result) for s in steps] == [("refused", None), ("final", None)]


async def test_a_cancel_asked_before_a_turn_stops_the_loop_as_done_and_cancelled(
    root: Path,
) -> None:
    adapter = scripted([FinalAnswer("never")])

    async def cancelled() -> bool:
        return True

    outcome = await run_loop(
        gateway=gateway(root, FakeRecorder(), adapter),
        uow=cast(UnitOfWork, FakeUow(UserScope(LEARNER))),
        now=NOW,
        clock=lambda: 0.0,
        prompt_id=PROMPT,
        request="hello",
        tools=[echo([])],
        limits=ROOM,
        cancelled=cancelled,
    )
    assert outcome.stop is StopReason.DONE
    assert outcome.cancelled is True
    assert outcome.answer is None
    assert outcome.steps == 0  # no model call was made


async def test_a_cancel_between_turns_keeps_what_was_spent_and_no_answer(root: Path) -> None:
    answers = iter([False, True])

    async def cancelled() -> bool:
        return next(answers)

    adapter = scripted([ToolCall("echo", {"text": "x"}), FinalAnswer("never")])
    seen: list[str] = []
    outcome = await run_loop(
        gateway=gateway(root, FakeRecorder(), adapter),
        uow=cast(UnitOfWork, FakeUow(UserScope(LEARNER))),
        now=NOW,
        clock=lambda: 0.0,
        prompt_id=PROMPT,
        request="hello",
        tools=[echo(seen)],
        limits=ROOM,
        cancelled=cancelled,
    )
    assert seen == ["x"]
    assert outcome.cancelled is True
    assert outcome.answer is None
    assert outcome.steps == 1


async def test_tools_can_open_their_own_scope_for_the_learner(root: Path) -> None:
    opened: list[UUID] = []
    seen: list[str] = []

    @asynccontextmanager
    async def open_uow() -> AsyncIterator[UnitOfWork]:
        opened.append(LEARNER)
        yield cast(UnitOfWork, FakeUow(UserScope(LEARNER)))

    adapter = scripted([ToolCall("echo", {"text": "a"}), FinalAnswer("ok")])
    outcome = await run_loop(
        gateway=gateway(root, FakeRecorder(), adapter),
        now=NOW,
        clock=lambda: 0.0,
        prompt_id=PROMPT,
        request="hello",
        tools=[echo(seen)],
        limits=ROOM,
        open_uow=open_uow,
        user_id=LEARNER,
    )
    assert outcome.stop is StopReason.DONE
    assert seen == ["a"]
    assert opened == [LEARNER]  # one scope for the one tool call; none for the answer


async def test_the_loop_needs_exactly_one_way_to_reach_the_tools(root: Path) -> None:
    with pytest.raises(ValueError):
        await run_loop(
            gateway=gateway(root, FakeRecorder(), scripted([FinalAnswer("x")])),
            now=NOW,
            clock=lambda: 0.0,
            prompt_id=PROMPT,
            request="hello",
            tools=[echo([])],
            limits=ROOM,
            user_id=LEARNER,
        )


async def test_a_scope_opened_by_the_caller_must_name_the_learner(root: Path) -> None:
    def open_uow() -> Any:
        return scoped(cast(UnitOfWork, FakeUow(UserScope(LEARNER))))

    with pytest.raises(ValueError):
        await run_loop(
            gateway=gateway(root, FakeRecorder(), scripted([FinalAnswer("x")])),
            now=NOW,
            clock=lambda: 0.0,
            prompt_id=PROMPT,
            request="hello",
            tools=[echo([])],
            limits=ROOM,
            open_uow=open_uow,
        )
