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
from synapse.tutor import config as relate_config
from synapse.tutor.core.relate_agreement import TARGET, Agreement
from synapse.tutor.relate.graph import BRIDGE, CHOOSE, JUDGE
from synapse.tutor.relate.schemas import Judge
from tests.evals.relate_eval import (
    ROOT,
    Baseline,
    EvalResult,
    Fingerprint,
    JudgeRecord,
    JudgeRecording,
    RelateCase,
    baseline_for,
    failures,
    fingerprint,
    load_baseline,
    load_cases,
    load_recording,
    record_live,
    regression,
    render,
    score,
    version_problems,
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


# Before and after: the stored version, the version in use, and the drop rule.

CURRENT_CONFIG = relate_config.DEFAULT_FILE.read_text(encoding="utf-8")
BASE = Baseline(
    config_version=2,
    config_digest="0" * 64,
    prompts={JUDGE: "1" * 64},
    recorded_on="2026-12-11",
    agree=10,
    total=12,
)


def _fingerprint(**changes: object) -> Fingerprint:
    values: dict[str, object] = {
        "config_version": 2,
        "config_digest": "0" * 64,
        "prompts": {JUDGE: "1" * 64},
    }
    values.update(changes)
    return Fingerprint(**values)  # type: ignore[arg-type]


def _result(agree: int | None, total: int = 12) -> EvalResult:
    agreement = None if agree is None else Agreement(agree, total, 0, 0)
    return EvalResult(
        cases=12, rated=total if agree is not None else 0, agreement=agreement, recorded=True
    )


def test_the_committed_baseline_matches_the_files_in_the_repository() -> None:
    # The committed files must follow the versioning rules: no unversioned config change and no
    # stored prompt version edited or removed. Storing a new version is a separate step
    # (--record-baseline, after the change is accepted), so a version bump alone passes here.
    baseline = load_baseline()
    assert baseline is not None
    assert version_problems(baseline, fingerprint()) == []


def test_a_changed_config_value_without_a_version_bump_is_a_problem(tmp_path: Path) -> None:
    config_file = tmp_path / "relate.yaml"
    config_file.write_text(CURRENT_CONFIG, encoding="utf-8")
    base = _baseline_for_files(config_file)
    config_file.write_text(
        CURRENT_CONFIG.replace("similarity_threshold: 0.70", "similarity_threshold: 0.75"),
        encoding="utf-8",
    )
    issues = version_problems(base, fingerprint(config_file=config_file))
    assert len(issues) == 1 and "bump config_version" in issues[0]


def test_a_changed_config_value_with_a_version_bump_is_a_new_version(tmp_path: Path) -> None:
    config_file = tmp_path / "relate.yaml"
    config_file.write_text(CURRENT_CONFIG, encoding="utf-8")
    base = _baseline_for_files(config_file)
    bumped = CURRENT_CONFIG.replace("config_version: 2", "config_version: 3").replace(
        "similarity_threshold: 0.70", "similarity_threshold: 0.75"
    )
    config_file.write_text(bumped, encoding="utf-8")
    assert version_problems(base, fingerprint(config_file=config_file)) == []


def test_the_config_version_alone_does_not_change_the_digest(tmp_path: Path) -> None:
    config_file = tmp_path / "relate.yaml"
    config_file.write_text(CURRENT_CONFIG, encoding="utf-8")
    before = fingerprint(config_file=config_file)
    config_file.write_text(
        CURRENT_CONFIG.replace("config_version: 2", "config_version: 9"), encoding="utf-8"
    )
    after = fingerprint(config_file=config_file)
    assert after.config_digest == before.config_digest
    assert after.config_version == 9


def _write_prompts(root: Path) -> Path:
    for prompt_id in (CHOOSE, BRIDGE, JUDGE):
        name = prompt_id.split("@")[0]
        (root / name).mkdir(parents=True)
        (root / name / "v1.md").write_text(f"{name} text", encoding="utf-8")
    return root


def test_editing_an_existing_prompt_file_in_place_is_a_problem(tmp_path: Path) -> None:
    prompts = _write_prompts(tmp_path / "prompts")
    base = _baseline_for_files(prompt_root=prompts)
    (prompts / "relate_judge" / "v1.md").write_text("edited text", encoding="utf-8")
    issues = version_problems(base, fingerprint(prompt_root=prompts), prompt_root=prompts)
    assert [item.split(" ")[0] for item in issues] == [JUDGE]
    assert "changed in place" in issues[0]


def test_editing_a_stored_prompt_version_no_longer_in_use_is_a_problem(tmp_path: Path) -> None:
    # The code points at v1 for the judge; a v1 file edited after v2 exists must still be caught.
    prompts = _write_prompts(tmp_path / "prompts")
    base = _baseline_for_files(prompt_root=prompts)
    (prompts / "relate_judge" / "v2.md").write_text("new text", encoding="utf-8")
    (prompts / "relate_judge" / "v1.md").write_text("edited text", encoding="utf-8")
    issues = version_problems(base, fingerprint(prompt_root=prompts), prompt_root=prompts)
    assert issues == [f"{JUDGE} changed in place: a prompt change is a new file (a new version)"]


def test_removing_a_stored_prompt_version_is_a_problem(tmp_path: Path) -> None:
    prompts = _write_prompts(tmp_path / "prompts")
    base = _baseline_for_files(prompt_root=prompts)
    current = fingerprint(prompt_root=prompts)
    (prompts / "relate_judge" / "v1.md").unlink()
    issues = version_problems(base, current, prompt_root=prompts)
    assert issues == [f"{JUDGE} is missing: a released prompt version is never removed"]


def test_a_new_prompt_version_beside_the_stored_one_is_not_an_edit(tmp_path: Path) -> None:
    prompts = _write_prompts(tmp_path / "prompts")
    base = _baseline_for_files(prompt_root=prompts)
    (prompts / "relate_judge" / "v2.md").write_text("new text", encoding="utf-8")
    assert version_problems(base, fingerprint(prompt_root=prompts), prompt_root=prompts) == []


def _baseline_for_files(
    config_file: Path = relate_config.DEFAULT_FILE,
    prompt_root: Path = DEFAULT_ROOT,
) -> Baseline:
    current = fingerprint(config_file=config_file, prompt_root=prompt_root)
    return Baseline(
        config_version=current.config_version,
        config_digest=current.config_digest,
        prompts=current.prompts,
        recorded_on="2026-12-11",
    )


def test_a_drop_from_the_stored_rate_fails_and_is_named() -> None:
    change = regression(_result(9), BASE)  # 9 of 12 is 0.75, the stored 10 of 12 is 0.83
    assert change.status == "dropped"
    bad = failures(_result(9), change=change)
    assert any("dropped from 0.83 (stored) to 0.75" in item for item in bad)


def test_a_tie_or_a_rise_from_the_stored_rate_passes() -> None:
    assert regression(_result(10), BASE).status == "held"
    assert regression(_result(11), BASE).status == "held"
    assert failures(_result(11), change=regression(_result(11), BASE)) == []


def test_pending_on_either_side_never_fails() -> None:
    no_base = regression(_result(9), None)
    no_run = regression(_result(None), BASE)
    assert no_base.status == "pending" and no_run.status == "pending"
    assert failures(_result(11), change=no_base) == []
    assert failures(_result(None), change=no_run) == []


def test_a_stored_baseline_must_be_whole() -> None:
    with pytest.raises(ValueError):
        Baseline(
            config_version=2,
            config_digest="0" * 64,
            prompts={},
            recorded_on="2026-12-11",
            agree=3,
        )
    with pytest.raises(ValueError):
        Baseline(
            config_version=2,
            config_digest="0" * 64,
            prompts={},
            recorded_on="2026-12-11",
            agree=5,
            total=4,
        )


def test_a_baseline_stores_a_scored_run_and_refuses_an_unscored_one() -> None:
    scored = baseline_for(_result(9), _fingerprint(), recorded_on="2026-12-13")
    assert (scored.agree, scored.total, scored.rate) == (9, 12, 0.75)
    # An unrated run must not overwrite a stored rate with an empty one.
    with pytest.raises(ValueError):
        baseline_for(_result(None), _fingerprint(), recorded_on="2026-12-13")
    broken = EvalResult(12, 0, None, recorded=True, problems=["not judged: x"])
    with pytest.raises(ValueError):
        baseline_for(broken, _fingerprint(), recorded_on="2026-12-13")


def test_the_report_shows_the_stored_and_this_run_side_by_side() -> None:
    change = regression(_result(9), BASE)
    report = render(
        _result(9),
        mode="offline",
        today="2026-12-13",
        threshold=THRESHOLD,
        model="fx",
        baseline=BASE,
        current=_fingerprint(),
        change=change,
    )
    assert "## Before and after" in report
    assert "| before (stored) | config v2, recorded 2026-12-11, agreement 0.83 (10 of 12)" in report
    assert "| after (this run) | config v2 |" in report and "0.75 (9 of 12)" in report
    assert "Change: **dropped**." in report
    assert "dropped from 0.83 (stored) to 0.75" in report
