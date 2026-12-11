"""The offline grading eval: the labelled set is well formed, pending rubrics are reported and not
scored, a recorded rubric is gated at the target, and a recording that does not grade every
labelled answer fails.

No network, no key. The recordings used here are built in a temporary folder and are not
committed: they test the runner, not the grader.
"""

import json
from pathlib import Path

from synapse.learning.core.grading import GradeResult
from tests.evals.grading_eval import (
    ROOT,
    GradeRecord,
    GradingRecording,
    failures,
    load_labelled,
    load_recording,
    render,
    score_grading,
    score_rubric,
)

RUBRICS = load_labelled()


def test_the_labelled_set_has_three_rubrics_of_six_answers_each() -> None:
    assert len(RUBRICS) == 3
    for rubric in RUBRICS:
        assert len(rubric.answers) == 6, rubric.rubric_id


def test_every_rubric_has_both_covered_and_missed_labels() -> None:
    for rubric in RUBRICS:
        labels = {v for a in rubric.answers for v in a.labels.values()}
        assert labels == {"covered", "missed"}, rubric.rubric_id


def test_every_pending_rubric_is_reported_and_never_fails(tmp_path: Path) -> None:
    (tmp_path / "labelled.json").write_text(
        (ROOT / "labelled.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    rows = score_grading(tmp_path)
    assert {r.rubric_id for r in rows} == {r.rubric_id for r in RUBRICS}
    assert all(r.agreement is None and r.problem == "" for r in rows)
    assert failures(rows) == []
    assert "pending" in render(rows, mode="offline", today="2026-12-11")


def test_a_committed_recording_must_meet_the_target() -> None:
    for rubric in RUBRICS:
        recording = load_recording(rubric.rubric_id)
        if recording is None:
            continue
        row = score_rubric(rubric, recording)
        assert row.problem == "", rubric.rubric_id
        assert row.agreement is not None and row.agreement.meets() is True, rubric.rubric_id


def _recording(rubric_id: str, grades: list[GradeRecord]) -> GradingRecording:
    return GradingRecording(
        rubric_id=rubric_id,
        prompt_id="grade_answer@v1",
        model="fixture",
        recorded_on="2026-12-11",
        origin="synthetic test recording, not a model run",
        grades=grades,
    )


def _grade(pairs: dict[str, str]) -> GradeResult:
    return GradeResult.model_validate(
        {
            "points": [
                {"key_point_id": k, "result": v, "misconception_id": None} for k, v in pairs.items()
            ]
        }
    )


def test_a_recording_that_agrees_with_every_label_meets_the_target() -> None:
    rubric = RUBRICS[0]
    grades = [
        GradeRecord(
            answer_id=a.id,
            grade=_grade(
                {k: ("covered" if v == "covered" else "missed") for k, v in a.labels.items()}
            ),
        )
        for a in rubric.answers
    ]
    row = score_rubric(rubric, _recording(rubric.rubric_id, grades))
    assert row.agreement is not None and row.agreement.rate == 1.0
    assert failures([row]) == []


def test_a_recording_below_the_target_is_a_failure() -> None:
    rubric = RUBRICS[0]
    grades = [
        GradeRecord(
            answer_id=a.id,
            grade=_grade({k: "missed" for k in a.labels}),
        )
        for a in rubric.answers
    ]
    row = score_rubric(rubric, _recording(rubric.rubric_id, grades))
    assert row.agreement is not None and row.agreement.meets() is False
    assert failures([row]) and "below 0.85" in failures([row])[0]


def test_a_recording_that_skips_an_answer_is_a_problem_not_a_score() -> None:
    rubric = RUBRICS[0]
    grades = [
        GradeRecord(
            answer_id=rubric.answers[0].id,
            grade=_grade(
                {
                    "attn_weights": "covered",
                    "attn_weighted_sum": "covered",
                    "attn_direct": "covered",
                }
            ),
        )
    ]
    row = score_rubric(rubric, _recording(rubric.rubric_id, grades))
    assert row.agreement is None
    assert "does not grade exactly" in row.problem
    assert failures([row])


def test_a_grade_that_repeats_a_key_point_is_a_problem() -> None:
    rubric = RUBRICS[0]
    repeated = GradeResult.model_validate(
        {
            "points": [
                {"key_point_id": "attn_weights", "result": "covered", "misconception_id": None},
                {"key_point_id": "attn_weights", "result": "missed", "misconception_id": None},
            ]
        }
    )
    grades = [GradeRecord(answer_id=a.id, grade=repeated) for a in rubric.answers]
    row = score_rubric(rubric, _recording(rubric.rubric_id, grades))
    assert row.agreement is None
    assert "twice" in row.problem
    assert failures([row]) == [f"{rubric.rubric_id}: {row.problem}"]


def test_the_default_recordings_folder_is_inside_the_repository() -> None:
    assert ROOT.name == "grading"
    assert (ROOT / "labelled.json").exists()


def test_recordings_load_from_a_folder_and_are_scored(tmp_path: Path) -> None:
    (tmp_path / "recordings").mkdir()
    rubric = RUBRICS[0]
    recording = _recording(
        rubric.rubric_id,
        [
            GradeRecord(answer_id=a.id, grade=_grade({k: "covered" for k in a.labels}))
            for a in rubric.answers
        ],
    )
    (tmp_path / "recordings" / f"{rubric.rubric_id}.json").write_text(
        json.dumps(recording.model_dump(mode="json")), encoding="utf-8"
    )
    (tmp_path / "labelled.json").write_text(
        (ROOT / "labelled.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    rows = score_grading(tmp_path)
    scored = {r.rubric_id: r for r in rows}
    agreement = scored[rubric.rubric_id].agreement
    assert agreement is not None and agreement.rate is not None
    assert all(scored[r.rubric_id].agreement is None for r in RUBRICS[1:])
