"""The bounded loop's state, advanced one event at a time. Pure: no clock, no model, no tool.

The runner (`agents/runner.py`) reads the time and the spent cost and passes them in. Every method
returns a new state. Once a state holds a stop reason, every later event leaves it unchanged, so
the first limit that is hit is the one that is reported.

A model turn is one `begin_turn`. Inside it the model asks for a tool (`request_tool`), asks for
something that cannot run (`refuse`), or answers in text (`finish`). A tool that ran and failed is
`tool_failed`: it has used a tool call and counts as a refused step.
"""

import json
import math
from dataclasses import dataclass, replace
from typing import Any, Final

from synapse.agents.core.limits import REFUSALS_IN_A_ROW
from synapse.agents.core.stops import StopReason

TRUNCATED_MARK: Final = "...[truncated]"


@dataclass(frozen=True)
class LoopLimits:
    """The caps one run is held to. Built from `config/agents.yaml` by the runner."""

    max_steps: int
    max_tool_calls: int
    max_result_chars: int
    max_cost_musd: int
    deadline_seconds: int

    def __post_init__(self) -> None:
        for name in (
            "max_steps",
            "max_tool_calls",
            "max_result_chars",
            "max_cost_musd",
            "deadline_seconds",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be above zero")
        if self.max_result_chars <= len(TRUNCATED_MARK):
            raise ValueError("max_result_chars must leave room for the truncation mark")


@dataclass(frozen=True)
class LoopState:
    steps: int = 0
    tool_calls: int = 0
    refusals_in_a_row: int = 0
    # The key of the last call that was run or refused; a call equal to it is a repeat.
    last_call: str | None = None
    cost_musd: int = 0
    stop: StopReason | None = None

    @property
    def stopped(self) -> bool:
        return self.stop is not None


def call_key(name: str, arguments: Any) -> str:
    """A stable key for one call: the tool name and its arguments, sorted, as compact JSON.

    Arguments that do not serialise (they cannot come from a parsed JSON reply) are keyed by
    their repr, so the key always exists and two equal calls always get equal keys.
    """
    try:
        body = json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError):
        body = repr(arguments)
    return f"{name}\x1f{body}"


def clip_result(text: str, limit: int) -> str:
    """The text, cut so that it is at most `limit` characters long, with a visible mark."""
    if len(text) <= limit:
        return text
    return text[: limit - len(TRUNCATED_MARK)] + TRUNCATED_MARK


def _stopped(state: LoopState, reason: StopReason) -> LoopState:
    return state if state.stopped else replace(state, stop=reason)


def begin_turn(state: LoopState, limits: LoopLimits, *, elapsed_seconds: float) -> LoopState:
    """Start one model turn, or stop. Checks run in this order: deadline, budget, steps. The
    spent cost is what `spend` has added so far."""
    if state.stopped:
        return state
    if elapsed_seconds >= limits.deadline_seconds:
        return _stopped(state, StopReason.DEADLINE)
    if state.cost_musd >= limits.max_cost_musd:
        return _stopped(state, StopReason.BUDGET)
    if state.steps >= limits.max_steps:
        return _stopped(state, StopReason.MAX_STEPS)
    return replace(state, steps=state.steps + 1)


def left_for_next_loop(
    limits: LoopLimits, *, steps_spent: int, cost_left_musd: int, seconds_elapsed: float
) -> LoopLimits | StopReason:
    """The caps a further loop of the same run may use. `steps_spent` counts the model turns the
    specialist already took in this run, `seconds_elapsed` the seconds the run has used, and
    `cost_left_musd` what the run's hold has left. A cap already spent is the stop reason,
    checked in the same order as `begin_turn`; otherwise the loop gets the caps that are left."""
    seconds = limits.deadline_seconds - seconds_elapsed
    if seconds <= 0:
        return StopReason.DEADLINE
    if cost_left_musd <= 0:
        return StopReason.BUDGET
    steps = limits.max_steps - steps_spent
    if steps <= 0:
        return StopReason.MAX_STEPS
    return replace(
        limits,
        max_steps=steps,
        max_cost_musd=cost_left_musd,
        deadline_seconds=math.ceil(seconds),
    )


def spend(state: LoopState, musd: int) -> LoopState:
    """Add what one model call cost. Negative amounts are a bug and raise."""
    if musd < 0:
        raise ValueError("a cost cannot be negative")
    return state if state.stopped else replace(state, cost_musd=state.cost_musd + musd)


def request_tool(state: LoopState, key: str, limits: LoopLimits) -> LoopState:
    """The model asked to run a known tool with arguments `key`. Checks the repeat rule and the
    tool-call cap. A tool-call cap stop is reported as `max_steps`: it is the same kind of limit."""
    if state.stopped:
        return state
    if key == state.last_call:
        return _stopped(state, StopReason.REPEAT)
    if state.tool_calls >= limits.max_tool_calls:
        return _stopped(state, StopReason.MAX_STEPS)
    return replace(state, tool_calls=state.tool_calls + 1, last_call=key)


def tool_succeeded(state: LoopState) -> LoopState:
    """A tool ran and returned a result. Only a result resets the refusal count: a call that was
    issued but failed is still a refused step."""
    if state.stopped:
        return state
    return replace(state, refusals_in_a_row=0)


def refuse(state: LoopState, key: str) -> LoopState:
    """The model asked for something that cannot run: an unknown tool or arguments that do not
    parse. The repeat rule applies first; then the refusal counts toward the three-in-a-row stop."""
    if state.stopped:
        return state
    if key == state.last_call:
        return _stopped(state, StopReason.REPEAT)
    refusals = state.refusals_in_a_row + 1
    stopped = _stopped(state, StopReason.REFUSED) if refusals >= REFUSALS_IN_A_ROW else state
    return replace(stopped, refusals_in_a_row=refusals, last_call=key)


def tool_failed(state: LoopState) -> LoopState:
    """A tool that `request_tool` let run raised a tool error. It counts as a refused step; the
    call itself was already counted, so the repeat rule is not applied again here."""
    if state.stopped:
        return state
    refusals = state.refusals_in_a_row + 1
    stopped = _stopped(state, StopReason.REFUSED) if refusals >= REFUSALS_IN_A_ROW else state
    return replace(stopped, refusals_in_a_row=refusals)


def finish(state: LoopState) -> LoopState:
    """The model answered in text. The run is done."""
    return _stopped(state, StopReason.DONE)


def stop_with(state: LoopState, reason: StopReason) -> LoopState:
    """Stop for a reason decided outside the loop: an open breaker, an unroutable request, an
    error, or a budget refusal from the gateway."""
    return _stopped(state, reason)
