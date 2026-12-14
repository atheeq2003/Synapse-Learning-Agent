"""The bounded step loop: asks the gateway for one turn at a time and enforces every limit.

Pure rules live in `agents/core/loop.py`; this module reads the clock, calls `gateway.step`, runs
the read-only tools and feeds their results back as quoted data. Nothing a model returns is
trusted: a tool name must be on the offered list, arguments must parse into the tool's model, and
a result is only ever text inside a data block.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

import structlog
from opentelemetry import trace
from pydantic import ValidationError

from synapse.agents.core.limits import AgentLimits
from synapse.agents.core.loop import (
    LoopLimits,
    LoopState,
    begin_turn,
    call_key,
    finish,
    refuse,
    request_tool,
    spend,
    stop_with,
    tool_failed,
    tool_succeeded,
)
from synapse.agents.core.stops import StopReason
from synapse.agents.tools import Tool, ToolContext, execute, parse_arguments, specs_for, tool_named
from synapse.budget.service import BreakerOpenError, BudgetExceededError
from synapse.errors import DomainError
from synapse.platform.db import UnitOfWork
from synapse.platform.llm.config import Role
from synapse.platform.llm.errors import LlmError
from synapse.platform.llm.gateway import LlmGateway, Message
from synapse.platform.llm.steps import FinalAnswer, outcome_text

log = structlog.get_logger("synapse.agents")
tracer = trace.get_tracer("synapse.agents")

REFUSED_NOTE: Final = (
    "The step was refused: the tool is not offered or its arguments are not valid. Choose one of "
    "the offered tools with valid arguments, or answer in plain text."
)
TOOL_FAILED_NOTE: Final = "The tool could not answer this request. Try another step or answer."


@dataclass(frozen=True)
class LoopOutcome:
    """How a loop ended. `answer` is set only for `done`; any other stop leaves it None."""

    stop: StopReason
    answer: str | None
    steps: int
    tool_calls: int
    cost_musd: int


def loop_limits(limits: AgentLimits, specialist: str) -> LoopLimits:
    """One specialist's step and tool caps, with the run's cost and deadline, as the loop reads."""
    own = limits.for_specialist(specialist)
    run = limits.run
    return LoopLimits(
        max_steps=own.max_steps,
        max_tool_calls=own.max_tool_calls,
        max_result_chars=own.max_result_chars,
        max_cost_musd=run.max_cost_musd,
        deadline_seconds=run.deadline_seconds,
    )


def _quoted(name: str, text: str) -> str:
    """Wrap text in a named data block. Angle brackets are escaped: no text can close the block."""
    safe = text.replace("<", "&lt;").replace(">", "&gt;")
    return f'<data name="{name}">\n{safe}\n</data>'


async def run_loop(
    *,
    gateway: LlmGateway,
    uow: UnitOfWork,
    now: datetime,
    clock: Callable[[], float],
    prompt_id: str,
    request: str,
    tools: Sequence[Tool],
    limits: LoopLimits,
    role: Role | None = None,
) -> LoopOutcome:
    """Run one specialist's loop until a stop reason. `clock` returns monotonic seconds; `now` is
    the time the tools read as the present. The tools run in `uow`, so they see only its user.

    Provider and budget failures end the run with a stop reason. Any other exception (a database
    error, a bug) propagates: the caller records the run as `error` and does not retry it."""
    specs = specs_for(tools)
    offered = {tool.name: tool for tool in tools}
    ctx = ToolContext(uow=uow, now=now)
    user_id = uow.scope.user_id
    history: list[Message] = [Message("user", _quoted("request", request))]
    state = LoopState()
    answer: str | None = None
    started = clock()

    with tracer.start_as_current_span("agents.loop"):
        while True:
            state = begin_turn(state, limits, elapsed_seconds=clock() - started)
            if state.stopped:
                break
            with tracer.start_as_current_span("agents.step"):
                try:
                    turn = await gateway.step(
                        prompt_id,
                        None,
                        tools=specs,
                        messages=history,
                        role=role,
                        user_id=user_id,
                    )
                except BreakerOpenError:
                    state = stop_with(state, StopReason.BREAKER_OPEN)
                    break
                except BudgetExceededError:
                    state = stop_with(state, StopReason.BUDGET)
                    break
                except LlmError:
                    state = stop_with(state, StopReason.ERROR)
                    break
            state = spend(state, turn.result.cost_micro_usd)
            outcome = turn.outcome
            if isinstance(outcome, FinalAnswer):
                state = finish(state)
                answer = outcome.text
                break
            history.append(Message("assistant", outcome_text(outcome)))
            key = call_key(outcome.name, outcome.arguments)
            tool = offered.get(outcome.name)
            if tool is None:
                state = refuse(state, key)
                history.append(Message("user", REFUSED_NOTE))
                continue
            try:
                args = parse_arguments(tool, outcome.arguments)
            except ValidationError:
                state = refuse(state, key)
                history.append(Message("user", REFUSED_NOTE))
                continue
            state = request_tool(state, key, limits)
            if state.stopped:
                break
            with tracer.start_as_current_span("agents.tool"):
                try:
                    text = await execute(tool, args, ctx, max_chars=limits.max_result_chars)
                except DomainError:  # an unknown id, another user's id, a missing concept
                    state = tool_failed(state)
                    history.append(Message("user", TOOL_FAILED_NOTE))
                    continue
            state = tool_succeeded(state)
            history.append(Message("user", _quoted("tool_result", text)))

    stop = state.stop or StopReason.ERROR
    log.info(
        "agent_loop_stopped",
        stop_reason=stop.value,
        steps=state.steps,
        tool_calls=state.tool_calls,
        cost_micro_usd=state.cost_musd,
    )
    return LoopOutcome(
        stop=stop,
        answer=answer if stop is StopReason.DONE else None,
        steps=state.steps,
        tool_calls=state.tool_calls,
        cost_musd=state.cost_musd,
    )


def tools_by_name(names: Sequence[str]) -> tuple[Tool, ...]:
    """The registered tools for these names, in the order given. An unknown name is a bug in the
    caller (the route table names the tools), so it raises rather than being skipped."""
    found: list[Tool] = []
    for name in names:
        tool = tool_named(name)
        if tool is None:
            raise ValueError(f"no read-only tool named {name}")
        found.append(tool)
    return tuple(found)
