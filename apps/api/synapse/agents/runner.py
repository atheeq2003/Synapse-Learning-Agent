"""The bounded step loop: asks the gateway for one turn at a time and enforces every limit.

Pure rules live in `agents/core/loop.py`; this module reads the clock, calls `gateway.step`, runs
the read-only tools and feeds their results back as quoted data. Nothing a model returns is
trusted: a tool name must be on the offered list, arguments must parse into the tool's model, and
a result is only ever text inside a data block.
"""

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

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
from synapse.platform.llm.gateway import LlmGateway, Message, StepResult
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
    """How a loop ended. `answer` is set only for `done`; any other stop leaves it None.
    `cancelled` is set when the loop stopped at a step because a cancel was asked (stop `done`)."""

    stop: StopReason
    answer: str | None
    steps: int
    tool_calls: int
    cost_musd: int
    cancelled: bool = False
    # The prompt and model of the last model turn that answered (None when no turn did).
    prompt_id: str | None = None
    model: str | None = None


@dataclass(frozen=True)
class LoopStep:
    """What one model turn did, for the caller to record (counts and digests, never a text the
    caller would not store). `kind` is `final`, `tool` (a tool ran), `refused` or `tool_failed`."""

    step: int
    kind: Literal["final", "tool", "refused", "tool_failed"]
    tool: str | None
    arguments: str | None  # the call key (tool name and arguments), for a digest
    result: str | None  # the tool's text, full length; None when no tool ran
    cost_musd: int
    input_tokens: int
    output_tokens: int
    # True when the model call was shared content, charged to the instance account, not the learner.
    shared: bool = False


Observer = Callable[[LoopStep], Awaitable[None]]
Cancelled = Callable[[], Awaitable[bool]]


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


@asynccontextmanager
async def _tool_scope(
    uow: UnitOfWork | None,
    open_uow: Callable[[], AbstractAsyncContextManager[UnitOfWork]] | None,
) -> AsyncIterator[UnitOfWork]:
    """The unit of work one tool call runs in: the given one, or a fresh user-scoped one that is
    open only while the tool runs (so no transaction is open while the model is called)."""
    if uow is not None:
        yield uow
        return
    if open_uow is None:  # run_loop passes exactly one of the two
        raise ValueError("pass one of uow or open_uow")
    async with open_uow() as scoped:
        yield scoped


async def run_loop(
    *,
    gateway: LlmGateway,
    now: datetime,
    clock: Callable[[], float],
    prompt_id: str,
    request: str,
    tools: Sequence[Tool],
    limits: LoopLimits,
    context: Sequence[tuple[str, str]] = (),
    uow: UnitOfWork | None = None,
    open_uow: Callable[[], AbstractAsyncContextManager[UnitOfWork]] | None = None,
    user_id: UUID | None = None,
    observe: Observer | None = None,
    cancelled: Cancelled | None = None,
    role: Role | None = None,
    shared: bool = False,
) -> LoopOutcome:
    """Run one specialist's loop until a stop reason. `clock` returns monotonic seconds; `now` is
    the time the tools read as the present.

    Tools run in `uow` (a test passes one), or in a user-scoped unit of work opened for each tool
    call by `open_uow` (the job does this, so no transaction is held across a model call). The
    learner is `user_id`, or the scope of `uow`. `observe` sees each model turn after it ends;
    `cancelled` is asked before each turn and a true answer stops the loop as `done`.
    `shared` makes each model call shared content: the gateway charges the instance account (the
    caller passes a gateway that has the budget port), and no learner is named on the call.

    Provider and budget failures end the run with a stop reason. Any other exception (a database
    error, a bug) propagates: the caller records the run as `error` and does not retry it."""
    if (uow is None) == (open_uow is None):
        raise ValueError("pass one of uow or open_uow")
    learner = user_id if user_id is not None else (uow.scope.user_id if uow is not None else None)
    if learner is None:
        raise ValueError("pass user_id when tools open their own unit of work")
    specs = specs_for(tools)
    offered = {tool.name: tool for tool in tools}
    history: list[Message] = [Message("user", _quoted("request", request))]
    # More quoted data for the prompt (a concept's level, its notes): data, never instructions.
    history.extend(Message("user", _quoted(name, text)) for name, text in context)
    state = LoopState()
    answer: str | None = None
    was_cancelled = False
    started = clock()
    served: tuple[str, str] | None = None  # the prompt and model of the last answered turn

    with tracer.start_as_current_span("agents.loop"):
        while True:
            if cancelled is not None and await cancelled():
                state = finish(state)
                was_cancelled = True
                break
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
                        user_id=None if shared else learner,
                        shared=shared,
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
            served = (turn.result.prompt_id, turn.result.model)
            outcome = turn.outcome
            tokens = (turn.result.usage.input_tokens, turn.result.usage.output_tokens)
            if isinstance(outcome, FinalAnswer):
                state = finish(state)
                answer = outcome.text
                await _observed(observe, state, "final", None, None, None, turn, tokens, shared)
                break
            history.append(Message("assistant", outcome_text(outcome)))
            key = call_key(outcome.name, outcome.arguments)
            tool = offered.get(outcome.name)
            if tool is None:
                state = refuse(state, key)
                history.append(Message("user", REFUSED_NOTE))
                await _observed(
                    observe, state, "refused", outcome.name, key, None, turn, tokens, shared
                )
                continue
            try:
                args = parse_arguments(tool, outcome.arguments)
            except ValidationError:
                state = refuse(state, key)
                history.append(Message("user", REFUSED_NOTE))
                await _observed(
                    observe, state, "refused", tool.name, key, None, turn, tokens, shared
                )
                continue
            state = request_tool(state, key, limits)
            if state.stopped:
                await _observed(
                    observe, state, "refused", tool.name, key, None, turn, tokens, shared
                )
                break
            with tracer.start_as_current_span("agents.tool"):
                try:
                    async with _tool_scope(uow, open_uow) as tool_uow:
                        text = await execute(
                            tool,
                            args,
                            ToolContext(uow=tool_uow, now=now),
                            max_chars=limits.max_result_chars,
                        )
                except DomainError:  # an unknown id, another user's id, a missing concept
                    state = tool_failed(state)
                    history.append(Message("user", TOOL_FAILED_NOTE))
                    await _observed(
                        observe, state, "tool_failed", tool.name, key, None, turn, tokens, shared
                    )
                    continue
            state = tool_succeeded(state)
            history.append(Message("user", _quoted("tool_result", text)))
            await _observed(observe, state, "tool", tool.name, key, text, turn, tokens, shared)

    stop = state.stop or StopReason.ERROR
    log.info(
        "agent_loop_stopped",
        stop_reason=stop.value,
        steps=state.steps,
        tool_calls=state.tool_calls,
        cost_micro_usd=state.cost_musd,
        cancelled=was_cancelled,
    )
    return LoopOutcome(
        stop=stop,
        answer=answer if stop is StopReason.DONE and not was_cancelled else None,
        steps=state.steps,
        tool_calls=state.tool_calls,
        cost_musd=state.cost_musd,
        cancelled=was_cancelled,
        prompt_id=served[0] if served else None,
        model=served[1] if served else None,
    )


async def _observed(
    observe: Observer | None,
    state: LoopState,
    kind: Literal["final", "tool", "refused", "tool_failed"],
    tool: str | None,
    arguments: str | None,
    result: str | None,
    turn: StepResult,
    tokens: tuple[int, int],
    shared: bool,
) -> None:
    if observe is None:
        return
    await observe(
        LoopStep(
            step=state.steps,
            kind=kind,
            tool=tool,
            arguments=arguments,
            result=result,
            cost_musd=turn.result.cost_micro_usd,
            input_tokens=tokens[0],
            output_tokens=tokens[1],
            shared=shared,
        )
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
