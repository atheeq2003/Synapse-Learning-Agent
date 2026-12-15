"""The bounded loop's state: every stop reason, the repeat rule, the caps and the refusal count.

Pure, so no database and no model: the tests advance a `LoopState` with the rules in
`agents/core/loop.py` and check the state and the stop reason at each step.
"""

from dataclasses import dataclass, replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from synapse.agents.core.limits import REFUSALS_IN_A_ROW
from synapse.agents.core.loop import (
    TRUNCATED_MARK,
    LoopLimits,
    LoopState,
    begin_turn,
    call_key,
    clip_result,
    finish,
    left_for_next_loop,
    refuse,
    request_tool,
    spend,
    stop_with,
    tool_failed,
    tool_succeeded,
)
from synapse.agents.core.stops import StopReason

LIMITS = LoopLimits(
    max_steps=4,
    max_tool_calls=3,
    max_result_chars=200,
    max_cost_musd=1_000,
    deadline_seconds=60,
)


def turn(state: LoopState, limits: LoopLimits = LIMITS, elapsed: float = 0.0) -> LoopState:
    return begin_turn(state, limits, elapsed_seconds=elapsed)


def test_a_plain_answer_is_done() -> None:
    state = finish(turn(LoopState()))
    assert state.stop is StopReason.DONE
    assert state.steps == 1


def test_a_run_of_distinct_calls_then_an_answer_is_done() -> None:
    state = LoopState()
    for key in ("a", "b"):
        state = request_tool(turn(state), key, LIMITS)
    state = finish(turn(state))
    assert state.stop is StopReason.DONE
    assert (state.steps, state.tool_calls) == (3, 2)


def test_the_step_cap_ends_the_run_before_another_turn() -> None:
    state = LoopState()
    for key in ("a", "b", "c"):
        state = request_tool(turn(state), key, LIMITS)
    state = turn(state)  # the fourth turn is the last one allowed
    assert not state.stopped
    state = turn(state)
    assert state.stop is StopReason.MAX_STEPS
    assert state.steps == LIMITS.max_steps


def test_the_tool_call_cap_ends_the_run_as_max_steps() -> None:
    tight = LoopLimits(
        max_steps=10,
        max_tool_calls=2,
        max_result_chars=200,
        max_cost_musd=1_000,
        deadline_seconds=60,
    )
    state = LoopState()
    for key in ("a", "b"):
        state = request_tool(turn(state, tight), key, tight)
    state = request_tool(turn(state, tight), "c", tight)
    assert state.stop is StopReason.MAX_STEPS
    assert state.tool_calls == 2


def test_the_repeat_rule_ends_the_run_on_the_same_call_twice_in_a_row() -> None:
    key = call_key("search_concepts", {"query": "loops"})
    state = request_tool(turn(LoopState()), key, LIMITS)
    state = request_tool(turn(state), key, LIMITS)
    assert state.stop is StopReason.REPEAT
    assert state.tool_calls == 1  # the repeated call never ran


def test_the_same_call_after_a_different_one_is_not_a_repeat() -> None:
    first = call_key("search_concepts", {"query": "loops"})
    other = call_key("due_reviews", {"limit": 3})
    state = request_tool(turn(LoopState()), first, LIMITS)
    state = request_tool(turn(state), other, LIMITS)
    state = request_tool(turn(state), first, LIMITS)
    assert not state.stopped
    assert state.tool_calls == 3


def test_a_refused_call_repeated_is_a_repeat_not_a_third_refusal() -> None:
    key = call_key("made_up", {})
    state = refuse(turn(LoopState()), key)
    state = refuse(turn(state), key)
    assert state.stop is StopReason.REPEAT


def test_three_refusals_in_a_row_end_the_run_as_refused() -> None:
    state = LoopState()
    for index in range(REFUSALS_IN_A_ROW):
        assert not state.stopped
        state = refuse(turn(state), f"bad-{index}")
    assert state.stop is StopReason.REFUSED


def test_a_tool_result_resets_the_refusal_count() -> None:
    roomy = LoopLimits(
        max_steps=10,
        max_tool_calls=3,
        max_result_chars=200,
        max_cost_musd=1_000,
        deadline_seconds=60,
    )
    state = LoopState()
    state = refuse(turn(state, roomy), "bad-1")
    state = refuse(turn(state, roomy), "bad-2")
    state = tool_succeeded(request_tool(turn(state, roomy), "good", roomy))
    state = refuse(turn(state, roomy), "bad-3")
    state = refuse(turn(state, roomy), "bad-4")
    assert not state.stopped
    assert state.refusals_in_a_row == 2


def test_an_issued_call_that_fails_is_still_a_refused_step() -> None:
    state = LoopState()
    for index in range(REFUSALS_IN_A_ROW):
        state = tool_failed(request_tool(turn(state), f"call-{index}", LIMITS))
    assert stop_of(state) is StopReason.REFUSED


def test_a_tool_error_counts_as_a_refused_step() -> None:
    state = LoopState()
    for index in range(REFUSALS_IN_A_ROW):
        state = request_tool(turn(state), f"call-{index}", LIMITS)
        state = tool_failed(state)
    assert state.stop is StopReason.REFUSED


def test_a_tool_error_is_not_repeat_checked_against_its_own_call() -> None:
    key = call_key("read_base_map", {"topic_id": "t"})
    state = request_tool(turn(LoopState()), key, LIMITS)
    state = tool_failed(state)
    assert not state.stopped
    assert state.refusals_in_a_row == 1


def test_the_budget_ends_the_run_once_the_spend_reaches_the_cap() -> None:
    state = spend(turn(LoopState()), LIMITS.max_cost_musd - 1)
    assert not turn(state).stopped
    state = spend(state, 1)
    assert turn(state).stop is StopReason.BUDGET


def test_the_deadline_ends_the_run_when_the_clock_reaches_it() -> None:
    assert not turn(LoopState(), elapsed=LIMITS.deadline_seconds - 0.5).stopped
    state = turn(LoopState(), elapsed=LIMITS.deadline_seconds)
    assert state.stop is StopReason.DEADLINE


def test_the_deadline_is_checked_before_the_budget_and_the_steps() -> None:
    state = spend(LoopState(steps=LIMITS.max_steps), LIMITS.max_cost_musd)
    assert turn(state, elapsed=LIMITS.deadline_seconds).stop is StopReason.DEADLINE


def stop_of(state: LoopState) -> StopReason:
    assert state.stop is not None, "the run should have stopped"
    return state.stop


@pytest.mark.parametrize(
    "reason", [StopReason.BREAKER_OPEN, StopReason.UNROUTABLE, StopReason.ERROR]
)
def test_reasons_decided_outside_the_loop_stop_it(reason: StopReason) -> None:
    assert stop_of(stop_with(turn(LoopState()), reason)) is reason


def test_every_stop_reason_is_reachable_from_the_loop() -> None:
    key = call_key("x", {})
    reached = {
        stop_of(finish(turn(LoopState()))),
        stop_of(turn(LoopState(steps=LIMITS.max_steps))),
        stop_of(turn(spend(LoopState(), LIMITS.max_cost_musd))),
        stop_of(turn(LoopState(), elapsed=LIMITS.deadline_seconds)),
        stop_of(refuse(refuse(refuse(turn(LoopState()), "a"), "b"), "c")),
        stop_of(request_tool(request_tool(turn(LoopState()), key, LIMITS), key, LIMITS)),
        stop_of(stop_with(LoopState(), StopReason.BREAKER_OPEN)),
        stop_of(stop_with(LoopState(), StopReason.UNROUTABLE)),
        stop_of(stop_with(LoopState(), StopReason.ERROR)),
        stop_of(stop_with(LoopState(), StopReason.BUDGET)),
    }
    assert reached == set(StopReason)


def test_the_first_stop_reason_is_kept_once_a_run_has_stopped() -> None:
    state = finish(turn(LoopState()))
    later = stop_with(spend(state, 5), StopReason.ERROR)
    assert later == state
    assert finish(state) == state
    assert refuse(state, "x") == state


def test_an_event_after_a_stop_changes_nothing() -> None:
    stopped = stop_with(LoopState(steps=2, tool_calls=1), StopReason.BREAKER_OPEN)
    assert turn(stopped) == stopped
    assert request_tool(stopped, "k", LIMITS) == stopped
    assert tool_failed(stopped) == stopped
    assert spend(stopped, 3) == stopped


def test_a_negative_cost_is_a_bug() -> None:
    with pytest.raises(ValueError):
        spend(LoopState(), -1)


def test_limits_must_be_positive_and_leave_room_for_the_mark() -> None:
    with pytest.raises(ValueError):
        LoopLimits(
            max_steps=0, max_tool_calls=1, max_result_chars=200, max_cost_musd=1, deadline_seconds=1
        )
    with pytest.raises(ValueError):
        LoopLimits(
            max_steps=1,
            max_tool_calls=1,
            max_result_chars=len(TRUNCATED_MARK),
            max_cost_musd=1,
            deadline_seconds=1,
        )


def test_call_keys_ignore_key_order_and_tell_calls_apart() -> None:
    same_a = call_key("search_concepts", {"query": "a", "limit": 3})
    same_b = call_key("search_concepts", {"limit": 3, "query": "a"})
    assert same_a == same_b
    assert call_key("search_concepts", {"query": "b"}) != same_a
    assert call_key("due_reviews", {"query": "a", "limit": 3}) != same_a


def test_a_short_result_is_left_alone() -> None:
    assert clip_result("abc", 10) == "abc"


def test_a_long_result_is_cut_to_the_cap_with_a_mark() -> None:
    clipped = clip_result("x" * 500, 100)
    assert len(clipped) == 100
    assert clipped.endswith(TRUNCATED_MARK)


@dataclass(frozen=True)
class Event:
    kind: str
    key: str = "k"
    musd: int = 0
    elapsed: float = 0.0


EVENTS = st.one_of(
    st.builds(Event, st.just("turn"), elapsed=st.floats(min_value=0, max_value=200)),
    st.builds(Event, st.just("call"), key=st.sampled_from(["a", "b", "c"])),
    st.builds(Event, st.just("refuse"), key=st.sampled_from(["a", "b", "c", "d"])),
    st.builds(Event, st.just("failed")),
    st.builds(Event, st.just("spend"), musd=st.integers(min_value=0, max_value=400)),
    st.builds(Event, st.just("finish")),
    st.builds(Event, st.just("breaker")),
)


def apply(state: LoopState, event: Event, limits: LoopLimits) -> LoopState:
    if event.kind == "turn":
        return begin_turn(state, limits, elapsed_seconds=event.elapsed)
    if event.kind == "call":
        return request_tool(state, event.key, limits)
    if event.kind == "refuse":
        return refuse(state, event.key)
    if event.kind == "failed":
        return tool_failed(state)
    if event.kind == "spend":
        return spend(state, event.musd)
    if event.kind == "finish":
        return finish(state)
    return stop_with(state, StopReason.BREAKER_OPEN)


@given(
    events=st.lists(EVENTS, max_size=60),
    max_steps=st.integers(min_value=1, max_value=6),
    max_tool_calls=st.integers(min_value=1, max_value=6),
    max_cost=st.integers(min_value=1, max_value=500),
)
def test_no_sequence_of_events_breaks_a_cap_or_leaves_a_stop_behind(
    events: list[Event], max_steps: int, max_tool_calls: int, max_cost: int
) -> None:
    limits = LoopLimits(
        max_steps=max_steps,
        max_tool_calls=max_tool_calls,
        max_result_chars=200,
        max_cost_musd=max_cost,
        deadline_seconds=100,
    )
    state = LoopState()
    for event in events:
        before = state
        state = apply(state, event, limits)
        assert state.steps <= limits.max_steps
        assert state.tool_calls <= limits.max_tool_calls
        assert state.refusals_in_a_row <= REFUSALS_IN_A_ROW
        if before.stopped:
            assert state == before
        if state.stop is None:
            assert state.refusals_in_a_row < REFUSALS_IN_A_ROW
            assert state.steps <= limits.max_steps
    if state.stop is not None:
        assert state.stop in set(StopReason)


@given(
    text=st.text(max_size=400), limit=st.integers(min_value=len(TRUNCATED_MARK) + 1, max_value=300)
)
def test_a_clipped_result_fits_and_keeps_its_start(text: str, limit: int) -> None:
    clipped = clip_result(text, limit)
    assert len(clipped) <= limit
    if len(text) <= limit:
        assert clipped == text
    else:
        assert clipped.startswith(text[: limit - len(TRUNCATED_MARK)])
        assert clipped.endswith(TRUNCATED_MARK)


def _run_limits() -> LoopLimits:
    return LoopLimits(
        max_steps=6,
        max_tool_calls=8,
        max_result_chars=4000,
        max_cost_musd=100,
        deadline_seconds=60,
    )


def test_a_first_loop_keeps_the_caps_and_rounds_the_seconds_up() -> None:
    limits = _run_limits()
    left = left_for_next_loop(limits, steps_spent=0, cost_left_musd=100, seconds_elapsed=0.25)
    assert left == replace(limits, deadline_seconds=60)


def test_a_later_loop_gets_only_the_steps_seconds_and_cost_that_are_left() -> None:
    left = left_for_next_loop(_run_limits(), steps_spent=4, cost_left_musd=30, seconds_elapsed=20.5)
    assert left == replace(_run_limits(), max_steps=2, max_cost_musd=30, deadline_seconds=40)


def test_a_spent_cap_is_the_stop_reason_in_the_order_of_begin_turn() -> None:
    limits = _run_limits()
    assert left_for_next_loop(limits, steps_spent=6, cost_left_musd=50, seconds_elapsed=1) is (
        StopReason.MAX_STEPS
    )
    assert left_for_next_loop(limits, steps_spent=0, cost_left_musd=0, seconds_elapsed=1) is (
        StopReason.BUDGET
    )
    assert left_for_next_loop(limits, steps_spent=0, cost_left_musd=50, seconds_elapsed=60) is (
        StopReason.DEADLINE
    )
    assert left_for_next_loop(limits, steps_spent=6, cost_left_musd=0, seconds_elapsed=60) is (
        StopReason.DEADLINE
    )


@given(
    st.integers(min_value=0, max_value=5),
    st.integers(min_value=1, max_value=100),
    st.floats(min_value=0.0, max_value=59.9),
)
def test_a_later_loop_never_gets_more_than_the_caps_left(
    steps_spent: int, cost_left: int, elapsed: float
) -> None:
    limits = _run_limits()
    left = left_for_next_loop(
        limits, steps_spent=steps_spent, cost_left_musd=cost_left, seconds_elapsed=elapsed
    )
    assert isinstance(left, LoopLimits)
    assert left.max_steps == 6 - steps_spent
    assert left.max_cost_musd == cost_left
    assert 1 <= left.deadline_seconds <= limits.deadline_seconds
