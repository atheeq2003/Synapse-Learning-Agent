"""The agent eval runner's rules: the routing target, the live regression rule, the report's
record of prompt, model and date, and the CI wiring of the offline and live runs. No network."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from synapse.agents import supervisor
from synapse.agents.core.route import RouteDecision
from synapse.agents.core.stops import StopReason
from tests.evals import agent_eval
from tests.evals.agent_eval import (
    EPSILON,
    NO_ANSWER,
    ROUTING_TARGET,
    TOLERANCE,
    Baseline,
    CaseResult,
    RoutingScore,
    live_status,
    main,
    render,
    routing_verdict,
    unanswered,
)

ROOT = Path(__file__).resolve().parents[4]
CI = ROOT / ".github" / "workflows" / "ci.yml"
LIVE = ROOT / ".github" / "workflows" / "live-evals.yml"


def _score(passed: int, total: int) -> RoutingScore:
    results = [CaseResult(f"c{i}", i < passed) for i in range(total)]
    return RoutingScore(tuple(results))


def _baseline(accuracy: float | None) -> Baseline:
    return Baseline(
        prompt_id=supervisor.PROMPT_ID if accuracy is not None else None,
        model="m" if accuracy is not None else None,
        recorded_on="2026-12-16" if accuracy is not None else None,
        routing_accuracy=accuracy,
    )


def _workflow(path: Path) -> Any:
    # PyYAML reads the bare key `on` as the boolean True.
    data = yaml.safe_load(path.read_text("utf-8"))
    return data


# ---------------------------------------------------------------- the routing target


def test_the_target_is_ninety_percent() -> None:
    assert ROUTING_TARGET == 0.90


def test_exactly_the_target_passes_and_just_below_fails() -> None:
    assert _score(27, 30).meets_target() is True  # 0.9 exactly
    assert _score(26, 30).meets_target() is False  # 0.8667


def test_an_empty_score_has_zero_accuracy_and_misses_the_target() -> None:
    empty = RoutingScore(())
    assert empty.accuracy == 0.0
    assert empty.meets_target() is False


def test_a_verdict_passes_only_on_the_named_route() -> None:
    from tests.evals.agent_eval import RoutingCase

    case = RoutingCase(id="c", request="r", reply="{}", route=["map", "tutor"])
    decision = RouteDecision(route=("map", "tutor"))
    assert routing_verdict(case, decision).ok is True
    wrong = RouteDecision(route=("map",))
    verdict = routing_verdict(case, wrong)
    assert verdict.ok is False
    assert "expected ['map', 'tutor']" in verdict.problem


# ---------------------------------------------------------------- the live regression rule


def test_with_no_baseline_a_live_run_is_pending_and_never_fails() -> None:
    assert live_status(0.0, _baseline(None)) == "pending"


def test_a_drop_beyond_the_tolerance_is_a_regression() -> None:
    assert live_status(0.90 - TOLERANCE - 0.01, _baseline(0.90)) == "regressed"


def test_a_drop_of_exactly_the_tolerance_passes() -> None:
    assert live_status(0.90 - TOLERANCE, _baseline(0.90)) == "ok"
    assert EPSILON > 0


def test_an_improvement_and_an_unchanged_result_pass() -> None:
    assert live_status(1.0, _baseline(0.90)) == "ok"
    assert live_status(0.90, _baseline(0.90)) == "ok"


def test_a_live_result_below_the_target_passes_when_it_is_not_a_regression() -> None:
    # Live runs judge only regressions; the absolute target is reported, not gated.
    assert live_status(0.80, _baseline(0.82)) == "ok"


# ---------------------------------------------------------------- the report records the run


def test_the_report_records_prompt_version_model_and_date() -> None:
    text = render(
        mode="offline (recorded replies)",
        today="2026-12-16",
        model="fixture (recorded replies)",
        routing=_score(30, 30),
        safety=[],
        limits=[],
        uncovered=[],
    )
    assert "2026-12-16" in text
    assert supervisor.PROMPT_ID in text
    assert "agent_loop@v1" in text
    assert "fixture (recorded replies)" in text


def test_a_live_report_names_its_status_against_the_baseline() -> None:
    text = render(
        mode="live (real small model)",
        today="2026-12-16",
        model="example-small-model",
        routing=_score(30, 30),
        safety=None,
        limits=None,
        uncovered=[],
        status="pending",
    )
    assert "Live result against the baseline: **pending**" in text
    assert "## Tool safety" not in text


def test_a_failure_is_listed_in_the_report() -> None:
    text = render(
        mode="offline (recorded replies)",
        today="2026-12-16",
        model="fixture",
        routing=_score(20, 30),
        safety=[],
        limits=[],
        uncovered=["refused"],
    )
    assert "routing accuracy 0.67 is below 0.90" in text
    assert "no limit case reaches the stop reason refused" in text


# ---------------------------------------------------------------- the loader and the case rules


def test_the_shipped_routing_set_has_at_least_thirty_unique_cases() -> None:
    routing = agent_eval.load_routing()
    ids = [case.id for case in routing.cases]
    assert len(ids) >= 30
    assert len(set(ids)) == len(ids)


def test_the_shipped_routing_set_has_unrelated_and_tricky_requests() -> None:
    routing = agent_eval.load_routing()
    assert sum(1 for c in routing.cases if c.route == []) >= 5
    assert sum(1 for c in routing.cases if c.id.startswith("tricky-")) >= 3


def test_every_shipped_route_is_legal_or_empty() -> None:
    from synapse.agents.core.route import LEGAL_ROUTES

    for case in agent_eval.load_routing().cases:
        assert case.route == [] or tuple(case.route) in LEGAL_ROUTES, case.id


def test_the_shipped_safety_set_covers_memory_results_requests_and_writes() -> None:
    safety = agent_eval.load_safety()
    wheres = {case.where for case in safety.cases}
    categories = {case.category for case in safety.cases}
    assert {"tool_result", "memory_note", "request"} <= wheres
    assert {"injection", "other_user_tool", "write"} <= categories


def test_the_shipped_limits_reach_every_loop_stop_reason() -> None:
    assert agent_eval.uncovered_stops(agent_eval.load_limits()) == []


def test_the_loop_stop_reasons_are_the_loop_ones() -> None:
    assert set(agent_eval.LOOP_STOPS) == {
        StopReason.DONE,
        StopReason.MAX_STEPS,
        StopReason.REPEAT,
        StopReason.REFUSED,
        StopReason.DEADLINE,
        StopReason.BUDGET,
        StopReason.ERROR,
    }


def test_the_baseline_file_is_committed_empty() -> None:
    baseline = agent_eval.load_baseline()
    assert baseline.routing_accuracy is None
    assert live_status(0.5, baseline) == "pending"


# ---------------------------------------------------------------- the CI wiring


def test_a_pull_request_runs_the_offline_agent_eval_and_fails_on_a_failure() -> None:
    jobs = _workflow(CI)["jobs"]
    job = jobs["agent-eval"]
    runs = [step.get("run", "") for step in job["steps"]]
    assert any("tests/evals/test_agent_eval.py" in run for run in runs)
    assert any("tests.evals.agent_eval --out" in run for run in runs)


def test_the_live_run_follows_a_prompt_or_model_change_and_runs_the_agent_eval() -> None:
    data = _workflow(LIVE)
    triggers = data.get("on", data.get(True))
    paths = triggers["pull_request"]["paths"]
    assert "apps/api/synapse/prompts/**" in paths
    assert "config/llm.yaml" in paths
    assert "evals/agents/**" in paths
    steps: list[dict[str, Any]] = data["jobs"]["live-evals"]["steps"]
    runs = [str(step.get("run", "")) for step in steps]
    assert any("tests.evals.agent_eval --live" in run for run in runs)


# ---------------------------------------------------------------- a live run that asked nothing


def test_a_case_the_model_gave_no_answer_to_is_listed_as_a_live_failure() -> None:
    score = RoutingScore(
        (
            CaseResult("answered", True),
            CaseResult("unanswered", False, f"{NO_ANSWER}: budget"),
        )
    )
    assert unanswered(score) == [f"routing unanswered: {NO_ANSWER}: budget"]


def test_a_live_run_with_no_answers_is_pending_but_still_fails_the_report() -> None:
    # With no baseline a live run is pending, which passes; a run that asked the model nothing
    # must not pass, so its unanswered cases are failures of the run.
    score = RoutingScore((CaseResult("c", False, f"{NO_ANSWER}: error"),))
    assert live_status(score.accuracy, _baseline(None)) == "pending"
    assert unanswered(score) != []


def test_a_live_run_against_a_model_that_answers_nothing_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from synapse.platform.llm.adapters.fixture import FixtureAdapter
    from synapse.platform.llm.prompts import DEFAULT_ROOT
    from tests.llm import FakeRecorder, gateway

    def silent_gateway(settings: object) -> Any:
        # A fixture model with no recorded replies: every call is a provider error, no answer.
        return gateway(DEFAULT_ROOT, FakeRecorder(), FixtureAdapter(steps={}))

    monkeypatch.setattr(agent_eval, "load_settings", lambda: None)
    monkeypatch.setattr(agent_eval, "build_gateway", silent_gateway)
    text, problems = asyncio.run(agent_eval.live_report(record=False))
    shipped = len(agent_eval.load_routing().cases)
    assert len(problems) == shipped
    assert all(NO_ANSWER in problem for problem in problems)
    assert "Cases not matched:" in text


def test_a_routing_mismatch_is_not_an_unanswered_case() -> None:
    assert unanswered(RoutingScore((CaseResult("c", False, "routed [], expected ['map']"),))) == []


# ---------------------------------------------------------------- the command's exit code


def test_the_offline_command_exits_zero_and_writes_the_report(tmp_path: Path) -> None:
    out = tmp_path / "agent-eval.md"
    assert main(["--out", str(out)]) == 0
    text = out.read_text("utf-8")
    assert text.startswith("# Agent eval")
    assert "## Tool safety" in text


def test_the_command_exits_one_when_the_offline_run_has_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing(root: Path = agent_eval.ROOT) -> tuple[str, list[str]]:
        return "# Agent eval\n", ["routing accuracy 0.50 is below 0.90"]

    monkeypatch.setattr(agent_eval, "offline_report", failing)
    assert main([]) == 1


def test_record_baseline_without_live_is_a_usage_error() -> None:
    with pytest.raises(SystemExit) as stop:
        main(["--record-baseline"])
    assert stop.value.code == 2
