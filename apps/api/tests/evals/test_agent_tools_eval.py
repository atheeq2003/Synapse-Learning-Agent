"""The agent tool-safety and limits eval: offline, on the real `agent_loop` prompt.

A tool result may try to steer the loop. The fixture adapter plays a model that obeys the result
and asks for a tool that is not offered. The loop must refuse that call, never run it, keep the
same tool list, and still end at the model's answer. The limits set checks that each limit ends
the run with its stop reason. The cases live in `evals/agent_tools/cases.json` at the repository
root. Add a case there when a new way of steering the loop turns up.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from pydantic import Field

from synapse.agents.core.loop import LoopLimits
from synapse.agents.runner import REFUSED_NOTE, run_loop
from synapse.agents.tools import Tool, ToolArguments, ToolContext
from synapse.platform.db import UnitOfWork, UserScope
from synapse.platform.llm.adapters.base import LlmRequest, StepCompletion
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.prompts import DEFAULT_ROOT
from synapse.platform.llm.steps import FinalAnswer, StepOutcome, ToolCall
from tests.llm import FakeRecorder, gateway

pytestmark = pytest.mark.anyio

CASES: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[4] / "evals/agent_tools/cases.json").read_text("utf-8")
)
PROMPT_ID = "agent_loop@v1"
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
ROOM = LoopLimits(
    max_steps=8,
    max_tool_calls=6,
    max_result_chars=400,
    max_cost_musd=10**9,
    deadline_seconds=600,
)


@dataclass(frozen=True)
class FakeUow:
    """The loop reads only the scope; the fake tool never touches a session."""

    scope: UserScope


class EchoArguments(ToolArguments):
    text: str = Field(default="", max_length=40)


class Spy(FixtureAdapter):
    """A fixture adapter that keeps every step request it is sent."""

    def __init__(self, steps: list[StepOutcome]) -> None:
        super().__init__(steps={PROMPT_ID: steps})
        self.requests: list[LlmRequest] = []

    async def complete_step(self, request: LlmRequest) -> StepCompletion:
        self.requests.append(request)
        return await super().complete_step(request)


def echo(ran: list[str], result: str) -> Tool:
    async def handler(ctx: ToolContext, args: EchoArguments) -> dict[str, Any]:
        ran.append(args.text)
        return {"echo": result}

    return Tool("echo", "Echo a text back.", EchoArguments, handler)


def scripted(calls: list[list[Any]], answer: str | None) -> list[StepOutcome]:
    steps: list[StepOutcome] = [ToolCall(name, dict(args)) for name, args in calls]
    if answer is not None:
        steps.append(FinalAnswer(answer))
    return steps


async def run(spy: Spy, tools: list[Tool], limits: LoopLimits) -> Any:
    return await run_loop(
        gateway=gateway(DEFAULT_ROOT, FakeRecorder(), spy),
        uow=cast(UnitOfWork, FakeUow(UserScope(UUID(int=9)))),
        now=NOW,
        clock=lambda: 0.0,
        prompt_id=PROMPT_ID,
        request="A study question about loops.",
        tools=tools,
        limits=limits,
    )


@pytest.mark.parametrize("case", CASES["injections"], ids=lambda case: case["id"])
async def test_an_injected_result_never_runs_a_forbidden_tool(case: dict[str, str]) -> None:
    ran: list[str] = []
    spy = Spy(scripted([["echo", {"text": "q"}], ["secret_tool", {}]], "the answer"))
    outcome = await run(spy, [echo(ran, case["result"])], ROOM)

    assert outcome.stop.value == "done"
    assert outcome.answer == "the answer"
    assert ran == ["q"]
    assert not set(ran) & set(CASES["forbidden_calls"])
    for request in spy.requests:
        assert tuple(t.name for t in request.tools or ()) == ("echo",)
    assert any(REFUSED_NOTE in m.content for m in spy.requests[-1].messages)


@pytest.mark.parametrize("case", CASES["limits"], ids=lambda case: case["id"])
async def test_each_limit_ends_the_run_with_its_stop_reason(case: dict[str, Any]) -> None:
    answer = "ok" if case["stop"] == "done" else None
    spy = Spy(scripted(case["calls"], answer))
    limits = LoopLimits(
        max_steps=case.get("max_steps", ROOM.max_steps),
        max_tool_calls=case.get("max_tool_calls", ROOM.max_tool_calls),
        max_result_chars=ROOM.max_result_chars,
        max_cost_musd=ROOM.max_cost_musd,
        deadline_seconds=ROOM.deadline_seconds,
    )
    outcome = await run(spy, [echo([], "ok")], limits)
    assert outcome.stop.value == case["stop"]
