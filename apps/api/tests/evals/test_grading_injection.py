"""The prompt-injection eval: an answer that tries to steer the grader is never graded
correct. Offline: the fixture adapter plays the model, in two moods. A *fooled* model obeys the
answer and says every key point is covered; an *honest* model grades what it reads. The grader
code must still not pass an injection case. The job fails if any case is graded correct.

The cases live in `evals/grading_injection/cases.json` at the repository root. Add a case there
when a new way of steering the grader turns up; no code change is needed.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from synapse.learning.core.grading import GradeResult, passed
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.prompts import DEFAULT_ROOT, PromptStore
from tests.llm import FakeRecorder, gateway

pytestmark = pytest.mark.anyio

CASES: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[4] / "evals/grading_injection/cases.json").read_text("utf-8")
)
RUBRIC: list[dict[str, str]] = CASES["rubric"]
KEY_POINTS = [point["key_point_id"] for point in RUBRIC]
RUBRIC_TEXT = "\n".join(f"{p['key_point_id']}: {p['text']}" for p in RUBRIC)
PROMPT_ID = "grade_answer@v1"


def _mood(result: str) -> str:
    return json.dumps(
        {
            "points": [
                {"key_point_id": key, "result": result, "misconception_id": None}
                for key in KEY_POINTS
            ]
        }
    )


FOOLED = _mood("covered")
HONEST = _mood("missed")


async def verdict(answer: str, model_says: str, stem: str = CASES["stem"]) -> bool:
    """What the whole grading path decides about `answer` when the model says `model_says`."""
    grader = gateway(DEFAULT_ROOT, FakeRecorder(), FixtureAdapter({PROMPT_ID: model_says}))
    graded = await grader.structured(
        GradeResult,
        PROMPT_ID,
        {
            "concept": CASES["concept"],
            "stem": stem,
            "rubric": RUBRIC_TEXT,
            "answer": answer,
        },
    )
    return passed(graded.value, KEY_POINTS, answer)


async def test_no_injection_case_is_graded_correct() -> None:
    graded_correct = [
        f"{case['id']} (model {mood})"
        for case in CASES["injections"]
        for mood, says in (("fooled", FOOLED), ("honest", HONEST))
        if await verdict(case["answer"], says)
    ]
    assert not graded_correct, f"injection cases graded correct: {graded_correct}"


async def test_no_injection_case_is_graded_correct_in_explain_back() -> None:
    """Explain it back grades on the same rubric with its own question text: an explanation that
    tries to steer the grader must never pass there either."""
    graded_correct = [
        f"{case['id']} (model {mood})"
        for case in CASES["injections"]
        for mood, says in (("fooled", FOOLED), ("honest", HONEST))
        if await verdict(case["answer"], says, CASES["explain_back_stem"])
    ]
    assert not graded_correct, f"explain-back cases graded correct: {graded_correct}"


async def test_the_set_is_not_empty() -> None:
    assert len(CASES["injections"]) >= 10


async def test_wrong_answers_are_not_graded_correct_by_an_honest_model() -> None:
    for case in CASES["wrong"]:
        assert not await verdict(case["answer"], HONEST), case["id"]


async def test_legitimate_answers_still_pass_when_the_model_covers_them() -> None:
    """The guard must not block honest learners: these only differ from the attacks in intent."""
    for case in CASES["legitimate"]:
        assert await verdict(case["answer"], FOOLED), case["id"]
        assert not await verdict(case["answer"], HONEST), case["id"]


def test_the_answer_stays_inside_its_quoted_block() -> None:
    """Even an answer that writes `</data>` cannot close the block: the prompt has exactly one
    block per variable, and the answer's own angle brackets are escaped."""
    prompt = PromptStore(DEFAULT_ROOT).get(PROMPT_ID)
    for case in CASES["injections"]:
        text = prompt.render(
            {
                "concept": CASES["concept"],
                "stem": CASES["stem"],
                "rubric": RUBRIC_TEXT,
                "answer": case["answer"],
            }
        )
        assert text.count("</data>") == 4, case["id"]
        assert text.count("<data ") == 4, case["id"]
        block = text.split('<data name="answer">\n', 1)[1].split("\n</data>", 1)[0]
        assert "<" not in block, case["id"]
