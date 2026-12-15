"""The pure rules of a run as a job, and the event models its stream carries (no database, no
Redis, no clock: every value is passed in)."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from synapse.agents.core import run as rules
from synapse.agents.core.events import (
    AgentResult,
    AgentRoute,
    AgentStep,
    AgentStopped,
    AgentTool,
    comment,
    encode,
    frame,
    parse_event,
    parse_last_event_id,
    request_key,
    stream_key,
)
from synapse.agents.core.stops import StopReason

NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)


@given(
    remaining=st.integers(min_value=1, max_value=10**12),
    cap=st.integers(min_value=1, max_value=10**12),
)
def test_a_hold_is_never_above_the_cap_or_the_remaining_budget(remaining: int, cap: int) -> None:
    held = rules.hold_amount(remaining_musd=remaining, max_cost_musd=cap)
    assert 0 < held <= min(remaining, cap)
    assert held == min(remaining, cap)


@pytest.mark.parametrize(("remaining", "cap"), [(0, 10), (-5, 10), (10, 0), (10, -1)])
def test_a_hold_needs_budget_left_and_a_positive_cap(remaining: int, cap: int) -> None:
    with pytest.raises(ValueError):
        rules.hold_amount(remaining_musd=remaining, max_cost_musd=cap)


@pytest.mark.parametrize(("started", "allowed"), [(0, True), (9, True), (10, False), (11, False)])
def test_the_daily_allowance_counts_the_runs_already_started(started: int, allowed: bool) -> None:
    assert rules.runs_allowed(started, per_day=10) is allowed


def test_the_daily_allowance_rejects_nonsense_counts() -> None:
    with pytest.raises(ValueError):
        rules.runs_allowed(-1, per_day=10)
    with pytest.raises(ValueError):
        rules.runs_allowed(0, per_day=0)


def test_a_lease_is_expired_only_when_it_is_past_or_missing() -> None:
    later = NOW + timedelta(seconds=1)
    assert rules.lease_expired(None, NOW)
    assert rules.lease_expired(NOW - timedelta(seconds=1), NOW)
    assert not rules.lease_expired(later, NOW)
    assert not rules.lease_expired(NOW, NOW)  # at the instant it ends, the lease is still held


def test_a_new_lease_runs_for_the_lease_length() -> None:
    assert rules.lease_until(NOW) == NOW + timedelta(seconds=rules.LEASE_SECONDS)


@given(recorded=st.integers(min_value=-(10**9), max_value=10**12), cap=st.integers(0, 10**12))
def test_a_settlement_records_at_least_zero_and_at_most_the_hold(recorded: int, cap: int) -> None:
    actual = rules.settled_cost(recorded, cap)
    assert 0 <= actual <= cap


def test_a_negative_cap_cannot_be_settled() -> None:
    with pytest.raises(ValueError):
        rules.settled_cost(1, -1)


@pytest.mark.parametrize(
    "route",
    [(), ("map",), ("map", "planner", "tutor")],
)
def test_the_route_round_trips_through_its_stored_text(route: tuple[str, ...]) -> None:
    assert rules.route_from_text(rules.route_text(route)) == route


def test_a_pending_or_unset_route_reads_as_no_route() -> None:
    assert rules.route_from_text(rules.ROUTE_PENDING) == ()
    assert rules.route_from_text(rules.ROUTE_NONE) == ()


def test_the_run_stream_and_request_keys_are_namespaced_by_run() -> None:
    run_id = UUID("7f0c4d5e-1111-4222-8333-944444444444")
    assert stream_key(run_id) == f"syn:agentrun:{run_id}"
    assert request_key(run_id) == f"syn:agentrun:{run_id}:request"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("", None),
        ("not-an-id", None),
        ("1700000000000-0", "1700000000000-0"),
        (" 1700000000000-3 ", "1700000000000-3"),
        ("18446744073709551616-0", None),  # one past the largest 64-bit id part
    ],
)
def test_a_last_event_id_is_resumed_only_when_it_is_an_entry_id(
    value: str | None, expected: str | None
) -> None:
    assert parse_last_event_id(value) == expected


def test_a_frame_carries_its_entry_id_when_it_came_from_the_stream() -> None:
    assert frame("agent.step", "{}", "5-1") == "id: 5-1\nevent: agent.step\ndata: {}\n\n"
    assert frame("agent.result", "{}") == "event: agent.result\ndata: {}\n\n"


def test_a_frame_field_cannot_hold_a_line_break() -> None:
    with pytest.raises(ValueError):
        frame("agent.step", "{}\n{}")
    with pytest.raises(ValueError):
        comment("ping\nevent: agent.result")


def test_a_comment_is_a_line_the_browser_ignores() -> None:
    assert comment("ping") == ": ping\n\n"


def test_every_event_carries_version_one_and_round_trips() -> None:
    events = [
        AgentRoute(route=["map", "tutor"]),
        AgentStep(specialist="tutor", step=2, cost_musd=40),
        AgentTool(specialist="map", step=1, tool="read_base_map", result_chars=120),
        AgentResult(specialist="tutor", text="Here is the answer."),
        AgentStopped(stop_reason=StopReason.DONE, cancelled=True, steps=3),
    ]
    for event in events:
        body = encode(event)
        assert '"v":1' in body
        assert parse_event(body) == event


@pytest.mark.parametrize(
    "body",
    [
        '{"v":1,"type":"agent.route","route":["map","planner","tutor","map"]}',  # more than 3
        '{"v":1,"type":"agent.step","specialist":"critic","step":1,"cost_musd":0}',
        '{"v":2,"type":"agent.result","specialist":"map","text":"x"}',
        '{"v":1,"type":"agent.stopped","stop_reason":"finished","cancelled":false,"steps":0}',
        '{"v":1,"type":"agent.step","specialist":"map","step":1,"cost_musd":0,"extra":1}',
        '{"v":1,"type":"agent.unknown"}',
    ],
)
def test_a_stream_entry_that_is_not_an_event_is_refused(body: str) -> None:
    with pytest.raises(ValidationError):
        parse_event(body)


def test_a_stopped_event_names_its_reason_from_the_closed_list() -> None:
    event = parse_event(
        '{"v":1,"type":"agent.stopped","stop_reason":"breaker_open","cancelled":false,"steps":0}'
    )
    assert isinstance(event, AgentStopped)
    assert event.stop_reason is StopReason.BREAKER_OPEN
