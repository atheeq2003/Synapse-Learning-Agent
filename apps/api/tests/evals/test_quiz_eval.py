"""The offline quiz eval: the concept list is well formed, a concept without a recording is
pending, and a recorded question with a failed judgement is listed as a failure.

No network, no key. The recordings used here are built in a temporary folder and are not
committed: they test the runner, not the model.
"""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from synapse.learning.core.generation import GeneratedQuestion, KeyCheck
from synapse.learning.core.quiz_quality import LevelCheck
from tests.evals.quiz_eval import (
    ROOT,
    QuizItem,
    QuizRecording,
    failures,
    load_specs,
    render,
    score_quiz,
)

MCQ = {
    "level": "apply",
    "kind": "mcq",
    "stem": "Which key is a fifth above C?",
    "options": ["F", "G", "B"],
    "answer_index": 1,
    "rubric": [],
    "key_point_ids": ["fifth_above"],
}


def _recording(items: list[QuizItem]) -> QuizRecording:
    return QuizRecording(
        topic="music-theory",
        concept="Intervals",
        generate_prompt_id="question_generate@v1",
        model="fixture",
        recorded_on="2026-12-11",
        origin="synthetic test recording, not a model run",
        items=items,
    )


def test_every_concept_has_a_topic_and_a_description() -> None:
    specs = load_specs()
    assert {s.topic for s in specs} == {"transformers", "personal-finance-basics", "music-theory"}
    assert all(s.description for s in specs)


def test_without_recordings_every_concept_is_pending_and_nothing_fails(tmp_path: Path) -> None:
    (tmp_path / "concepts.json").write_text(
        (ROOT / "concepts.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    rows, pending = score_quiz(tmp_path)
    assert rows == []
    assert {p.topic for p in pending} == {s.topic for s in load_specs()}
    assert failures(rows) == []
    assert "pending (no recording)" in render(rows, pending, mode="offline", today="2026-12-11")


def test_a_recording_with_no_questions_is_refused() -> None:
    with pytest.raises(ValidationError):
        _recording([])


def test_a_recorded_question_with_a_wrong_key_is_listed_as_a_failure(tmp_path: Path) -> None:
    (tmp_path / "recordings").mkdir()
    (tmp_path / "concepts.json").write_text(
        json.dumps(
            {"concepts": [{"topic": "music-theory", "concept": "Intervals", "description": "x"}]}
        ),
        encoding="utf-8",
    )
    item = QuizItem(
        question=GeneratedQuestion.model_validate(MCQ),
        key_check=KeyCheck(key_correct=False, only_one_correct=True),
        level_check=LevelCheck(level_matches=True),
    )
    (tmp_path / "recordings" / "music-theory.json").write_text(
        _recording([item]).model_dump_json(), encoding="utf-8"
    )
    rows, pending = score_quiz(tmp_path)
    bad = failures(rows)
    assert len(rows) == 1 and pending == []
    assert [r.verdict.failures for r in bad] == [("the key is not a correct answer",)]
    report = render(rows, pending, mode="offline", today="2026-12-11")
    assert "music-theory / Intervals / question 1: the key is not a correct answer" in report
    assert "Failed: 1" in report


def test_a_recorded_question_that_passes_is_not_listed(tmp_path: Path) -> None:
    (tmp_path / "recordings").mkdir()
    (tmp_path / "concepts.json").write_text(
        json.dumps(
            {"concepts": [{"topic": "music-theory", "concept": "Intervals", "description": "x"}]}
        ),
        encoding="utf-8",
    )
    item = QuizItem(
        question=GeneratedQuestion.model_validate(MCQ),
        key_check=KeyCheck(key_correct=True, only_one_correct=True),
        level_check=LevelCheck(level_matches=True),
    )
    (tmp_path / "recordings" / "music-theory.json").write_text(
        _recording([item]).model_dump_json(), encoding="utf-8"
    )
    rows, _ = score_quiz(tmp_path)
    assert failures(rows) == []
    assert "Passed: 1" in render(rows, [], mode="offline", today="2026-12-11")
