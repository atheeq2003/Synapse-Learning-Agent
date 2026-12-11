"""The offline relate eval: the case set is well formed, an unrecorded set is pending and never
fails, a recording is scored against the target, and a recording that does not judge exactly the
cases fails. The live path is checked with the fixture adapter, so no network or key is needed.

The recordings used here are built in a temporary folder and are not committed: they test the
runner, not the judge.
"""

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.prompts import DEFAULT_ROOT
from synapse.tutor.core.relate_agreement import TARGET
from synapse.tutor.relate.graph import JUDGE
from synapse.tutor.relate.schemas import Judge
from tests.evals.relate_eval import (
    ROOT,
    JudgeRecord,
    JudgeRecording,
    RelateCase,
    failures,
    load_cases,
    load_recording,
    record_live,
    render,
    score,
)
from tests.llm import FakeRecorder, gateway

THRESHOLD = 0.70
CASES = load_cases()


def _judge(correct: float, relevant: float, uses_anchor: float) -> dict[str, float]:
    return {"correct": correct, "relevant": relevant, "uses_anchor": uses_anchor}


GOOD = _judge(0.9, 0.9, 0.9)


def _recording(judgments: dict[str, dict[str, float]]) -> JudgeRecording:
    return JudgeRecording(
        prompt_id=JUDGE,
        model="fixture",
        recorded_on="2026-12-11",
        origin="synthetic test recording, not a model run",
        judgments=[
            JudgeRecord(case_id=case_id, judge=Judge.model_validate(scores))
            for case_id, scores in judgments.items()
        ],
    )


def _with_ratings(ratings: Mapping[str, bool | None]) -> list[RelateCase]:
    return [
        RelateCase.model_validate({**case.model_dump(), "human": ratings.get(case.id, case.human)})
        for case in CASES
    ]


def test_the_case_set_is_twelve_drafted_cases_with_no_human_ratings_yet() -> None:
    assert len(CASES) == 12
    assert len({case.id for case in CASES}) == 12
    assert all(case.human is None for case in CASES)


def test_the_case_file_loads_from_the_repository_root() -> None:
    assert (ROOT / "cases.json").exists()
    assert (ROOT / "README.md").exists()


def test_an_unrecorded_set_is_pending_and_never_fails() -> None:
    result = score(_with_ratings({"rnn-from-feedforward": True}), None, THRESHOLD)
    assert result.agreement is None
    assert result.recorded is False
    assert failures(result) == []
    assert "pending" in render(
        result, mode="offline", today="2026-12-11", threshold=THRESHOLD, model="none"
    )


def test_a_set_with_no_rated_case_is_pending_even_when_recorded() -> None:
    recording = _recording({case.id: GOOD for case in CASES})
    result = score(CASES, recording, THRESHOLD)
    assert result.rated == 0
    assert result.agreement is None
    assert failures(result) == []


def test_the_judge_verdict_uses_the_planner_gate() -> None:
    # Two of three lines fall below the threshold, so the bridge fails the gate.
    recording = _recording({case.id: _judge(0.5, 0.5, 0.9) for case in CASES})
    ratings = _with_ratings({"rnn-from-feedforward": False})
    result = score(ratings, recording, THRESHOLD)
    assert result.agreement is not None
    assert (result.agreement.agree, result.agreement.total) == (1, 1)


def test_a_recording_that_judges_every_case_is_scored_on_the_rated_ones() -> None:
    recording = _recording({case.id: GOOD for case in CASES})
    ratings = _with_ratings(
        {
            "rnn-from-feedforward": True,
            "lstm-from-rnn": True,
            "descent-from-photosynthesis": False,
            "rnn-false-no-weights": True,
        }
    )
    result = score(ratings, recording, THRESHOLD)
    assert result.agreement is not None
    assert (result.agreement.agree, result.agreement.total) == (3, 4)
    # The photosynthesis bridge passes the judge but was rated not useful: a false pass.
    assert (result.agreement.false_passes, result.agreement.false_fails) == (1, 0)
    assert result.agreement.rate == pytest.approx(0.75)
    assert failures(result) == [f"agreement 0.75 is below {TARGET}"]


def test_a_recorded_set_above_the_target_passes() -> None:
    recording = _recording({case.id: GOOD for case in CASES})
    ratings = _with_ratings({case.id: True for case in CASES[:5]} | {CASES[5].id: False})
    result = score(ratings, recording, THRESHOLD)
    assert result.agreement is not None
    assert result.agreement.rate == pytest.approx(5 / 6)
    assert failures(result) == []


def test_a_recording_missing_a_case_is_a_problem() -> None:
    recording = _recording({case.id: GOOD for case in CASES[:-1]})
    result = score(CASES, recording, THRESHOLD)
    assert result.agreement is None
    assert result.problems == [f"not judged: {CASES[-1].id}"]
    assert failures(result) == result.problems


def test_a_recording_made_with_another_judge_prompt_is_a_problem() -> None:
    recording = _recording({case.id: GOOD for case in CASES}).model_copy(
        update={"prompt_id": "relate_judge@v0"}
    )
    result = score(CASES, recording, THRESHOLD)
    assert result.agreement is None
    assert result.problems == [f"recorded with relate_judge@v0, the eval judges with {JUDGE}"]


def test_a_recording_with_an_unknown_or_repeated_case_is_a_problem() -> None:
    judgments = {case.id: GOOD for case in CASES}
    recording = _recording(judgments)
    good = Judge.model_validate(GOOD)
    extra = [*recording.judgments, JudgeRecord(case_id="not-a-case", judge=good)]
    dup = [*recording.judgments, JudgeRecord(case_id=CASES[0].id, judge=good)]
    unknown = score(CASES, recording.model_copy(update={"judgments": extra}), THRESHOLD)
    repeated = score(CASES, recording.model_copy(update={"judgments": dup}), THRESHOLD)
    assert unknown.problems == ["unknown case ids: not-a-case"]
    assert repeated.problems == [f"{CASES[0].id}: judged twice"]
    assert unknown.agreement is None and repeated.agreement is None


def test_a_recorded_judge_fixture_round_trips_through_the_file_format(tmp_path: Path) -> None:
    recording = _recording({case.id: GOOD for case in CASES})
    (tmp_path / "recordings").mkdir()
    (tmp_path / "recordings" / "judge.json").write_text(
        json.dumps(recording.model_dump(mode="json")), encoding="utf-8"
    )
    loaded = load_recording(tmp_path)
    assert loaded == recording


def test_the_committed_case_set_is_the_one_the_eval_loads(tmp_path: Path) -> None:
    (tmp_path / "cases.json").write_text(
        (ROOT / "cases.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    assert load_cases(tmp_path) == CASES


@pytest.mark.anyio
async def test_the_live_path_records_one_judgment_per_case(tmp_path: Path) -> None:
    (tmp_path / "cases.json").write_text(
        (ROOT / "cases.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    judge_reply = json.dumps(_judge(0.9, 0.9, 0.9))
    grader = gateway(DEFAULT_ROOT, FakeRecorder(), FixtureAdapter({JUDGE: judge_reply}))
    target = await record_live(grader, tmp_path)
    written = JudgeRecording.model_validate_json(target.read_text("utf-8"))
    assert written.prompt_id == JUDGE
    assert [record.case_id for record in written.judgments] == [case.id for case in CASES]
    assert all(record.judge.correct == 0.9 for record in written.judgments)
    result = score(CASES, written, THRESHOLD)
    assert result.problems == []
    assert result.recorded is True


def test_the_report_states_the_agreement_and_the_two_kinds_of_mismatch() -> None:
    recording = _recording({case.id: GOOD for case in CASES})
    ratings = _with_ratings({"rnn-from-feedforward": True, "descent-from-photosynthesis": False})
    result = score(ratings, recording, THRESHOLD)
    report = render(result, mode="offline", today="2026-12-11", threshold=THRESHOLD, model="fx")
    assert "| 2 | 1 of 2 | 0.50 | NO |" in report
    assert f"agreement 0.50 is below {TARGET}" in report
