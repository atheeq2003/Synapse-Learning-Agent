"""The agent layer's pure vocabulary: the stop reasons and the limit shape."""

from synapse.agents.core.limits import (
    REFUSALS_IN_A_ROW,
    SPECIALISTS,
    AgentLimits,
    RunLimits,
    SpecialistLimits,
)
from synapse.agents.core.stops import StopReason


def test_the_stop_reasons_are_the_agreed_nine() -> None:
    assert {reason.value for reason in StopReason} == {
        "done",
        "max_steps",
        "budget",
        "deadline",
        "repeat",
        "refused",
        "breaker_open",
        "unroutable",
        "error",
    }


def test_three_refusals_in_a_row_end_a_run() -> None:
    assert REFUSALS_IN_A_ROW == 3


def test_the_specialists_are_map_tutor_and_planner() -> None:
    assert SPECIALISTS == ("map", "tutor", "planner")


def test_limits_are_looked_up_by_specialist() -> None:
    tutor = SpecialistLimits(max_steps=4, max_tool_calls=4, max_result_chars=3000)
    limits = AgentLimits(
        run=RunLimits(max_cost_musd=50_000, deadline_seconds=120, max_runs_per_day=10),
        specialists={"tutor": tutor},
    )
    assert limits.for_specialist("tutor") is tutor
    assert limits.run.max_runs_per_day == 10
