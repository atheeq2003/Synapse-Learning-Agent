"""The quiz-quality verdict: level and key judgements decide pass or fail, and a missing judgement
is a failure, never a pass."""

from synapse.learning.core.generation import GeneratedQuestion, KeyCheck
from synapse.learning.core.quiz_quality import LevelCheck, judge_question

MCQ = GeneratedQuestion.model_validate(
    {
        "level": "apply",
        "kind": "mcq",
        "stem": "Which key is a fifth above C?",
        "options": ["F", "G", "B"],
        "answer_index": 1,
        "rubric": [],
        "key_point_ids": ["fifth_above"],
    }
)
FREE = GeneratedQuestion.model_validate(
    {
        "level": "recall",
        "kind": "free_text",
        "stem": "State the chain rule.",
        "rubric": [{"key_point_id": "chain_rule", "text": "Outer times inner."}],
        "key_point_ids": ["chain_rule"],
    }
)
RIGHT_LEVEL = LevelCheck(level_matches=True)
WRONG_LEVEL = LevelCheck(level_matches=False)
GOOD_KEY = KeyCheck(key_correct=True, only_one_correct=True)


def test_a_correct_mcq_with_the_right_level_passes() -> None:
    verdict = judge_question(MCQ, GOOD_KEY, RIGHT_LEVEL)
    assert verdict.passed
    assert verdict.failures == ()


def test_a_level_that_does_not_match_fails_and_says_which_level() -> None:
    verdict = judge_question(MCQ, GOOD_KEY, WRONG_LEVEL)
    assert not verdict.passed
    assert verdict.failures == ("does not test the apply level",)


def test_a_wrong_key_fails() -> None:
    verdict = judge_question(MCQ, KeyCheck(key_correct=False, only_one_correct=True), RIGHT_LEVEL)
    assert verdict.failures == ("the key is not a correct answer",)


def test_two_correct_options_fail() -> None:
    verdict = judge_question(MCQ, KeyCheck(key_correct=True, only_one_correct=False), RIGHT_LEVEL)
    assert verdict.failures == ("more than one option is correct",)


def test_a_missing_judgement_is_a_failure_not_a_pass() -> None:
    assert judge_question(MCQ, None, None).failures == (
        "level not judged",
        "key not judged",
    )
    assert judge_question(FREE, None, None).failures == ("level not judged",)


def test_free_text_gets_no_key_judgement() -> None:
    verdict = judge_question(FREE, None, RIGHT_LEVEL)
    assert verdict.passed
    assert verdict.kind == "free_text"


def test_the_verdict_carries_level_and_kind() -> None:
    verdict = judge_question(FREE, None, WRONG_LEVEL)
    assert (verdict.level, verdict.kind) == ("recall", "free_text")
