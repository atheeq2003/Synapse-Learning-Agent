"""`pick_questions` and the question output models."""

from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from synapse.learning.core.generation import GeneratedQuestion, GeneratedQuestions, KeyCheck
from synapse.learning.core.questions import (
    LEVELS,
    LOW_STOCK,
    History,
    Kind,
    Level,
    Question,
    Status,
    needs_fill,
    pick_questions,
)
from synapse.platform.llm.schema_guard import forbidden_fields

CONCEPT = UUID(int=999)
MIX: dict[Level, int] = {"recall": 1, "apply": 1, "transfer": 1}
KEY_POINTS = ("kp_a", "kp_b", "kp_c")


def q(
    n: int,
    *,
    status: Status = "checked",
    level: Level = "recall",
    kind: Kind = "mcq",
    key_points: tuple[str, ...] = ("kp_a",),
) -> Question:
    return Question(UUID(int=n + 1), CONCEPT, status, level, kind, key_points)


questions = st.builds(
    lambda n, status, level, kind, kps: q(n, status=status, level=level, kind=kind, key_points=kps),
    st.integers(0, 10_000),
    st.sampled_from(["draft", "checked", "rejected"]),
    st.sampled_from(LEVELS),
    st.sampled_from(["mcq", "free_text"]),
    st.lists(st.sampled_from(KEY_POINTS), min_size=1, max_size=2, unique=True).map(tuple),
)
banks = st.lists(questions, max_size=25, unique_by=lambda item: item.id)
mixes = st.fixed_dictionaries({level: st.integers(0, 5) for level in LEVELS})


def histories(bank: list[Question]) -> st.SearchStrategy[History]:
    ids = [item.id for item in bank]
    return st.builds(
        History,
        st.sets(st.sampled_from(ids), max_size=len(ids)).map(frozenset)
        if ids
        else st.just(frozenset()),
        st.lists(st.sampled_from(KEY_POINTS), max_size=3, unique=True).map(tuple),
    )


def test_only_checked_questions_are_served() -> None:
    bank = [q(1, status="draft"), q(2, status="rejected"), q(3)]
    assert [x.id for x in pick_questions(bank, History(), MIX, True, 0, count=3)] == [q(3).id]


def test_nothing_comes_from_the_previous_attempt_even_if_the_bank_is_thin() -> None:
    bank = [q(1), q(2)]
    history = History(previous_attempt=frozenset({q(1).id, q(2).id}))
    assert pick_questions(bank, history, MIX, True, 0, count=2) == []


def test_only_mcq_when_the_model_is_unavailable() -> None:
    bank = [q(1, kind="free_text"), q(2, kind="mcq"), q(3, kind="free_text")]
    offline = pick_questions(bank, History(), MIX, False, 0, count=3)
    assert [x.kind for x in offline] == ["mcq"]
    online = pick_questions(bank, History(), MIX, True, 0, count=3)
    assert len(online) == 3


def test_a_question_on_each_open_flags_key_point_comes_first() -> None:
    bank = [
        q(1, key_points=("kp_a",)),
        q(2, key_points=("kp_b",)),
        q(3, key_points=("kp_c",)),
        q(4, key_points=("kp_a",)),
    ]
    history = History(open_key_points=("kp_c", "kp_b"))
    picked = pick_questions(bank, history, MIX, True, 7, count=3)
    assert [x.key_point_ids for x in picked[:2]] == [("kp_c",), ("kp_b",)]


def test_one_question_can_close_two_flags() -> None:
    bank = [
        q(1, key_points=("kp_a", "kp_b")),
        q(2, key_points=("kp_b",)),
        q(3, key_points=("kp_c",)),
    ]
    history = History(open_key_points=("kp_a", "kp_b"))
    picked = pick_questions(bank, history, MIX, True, 0, count=2)
    assert picked[0].id == q(1).id
    assert picked[1].id == q(3).id or picked[1].id == q(2).id  # filled from the rest
    assert len({x.id for x in picked}) == 2


def test_the_level_mix_spreads_the_picks() -> None:
    bank = [q(i, level=level) for i, level in enumerate([lv for lv in LEVELS for _ in range(3)])]
    picked = pick_questions(bank, History(), MIX, True, 3, count=3)
    assert sorted(x.level for x in picked) == ["apply", "recall", "transfer"]


def test_a_missing_level_is_made_up_from_the_rest() -> None:
    bank = [q(i, level="recall") for i in range(4)]
    assert len(pick_questions(bank, History(), {"apply": 1}, True, 0, count=3)) == 3


def test_stock_is_low_below_the_threshold() -> None:
    assert needs_fill(0) and needs_fill(LOW_STOCK - 1)
    assert not needs_fill(LOW_STOCK)


@given(st.data(), mixes, st.booleans(), st.integers(0, 2**32), st.integers(0, 8))
def test_picks_obey_every_rule(
    data: st.DataObject, mix: dict[Level, int], online: bool, seed: int, count: int
) -> None:
    bank = data.draw(banks)
    history = data.draw(histories(bank))
    picked = pick_questions(bank, history, mix, online, seed, count=count)
    ids = [x.id for x in picked]
    assert len(ids) == len(set(ids)) <= count
    assert all(x in bank for x in picked)
    assert all(x.status == "checked" for x in picked)
    assert not set(ids) & history.previous_attempt
    if not online:
        assert all(x.kind == "mcq" for x in picked)
    assert picked == pick_questions(bank, history, mix, online, seed, count=count)


@given(st.data(), mixes, st.booleans(), st.integers(0, 2**32))
def test_open_flags_are_served_first_when_the_bank_can(
    data: st.DataObject, mix: dict[Level, int], online: bool, seed: int
) -> None:
    bank = data.draw(banks)
    history = data.draw(histories(bank))
    picked = pick_questions(bank, history, mix, online, seed, count=len(KEY_POINTS) + 2)
    eligible = [
        x
        for x in bank
        if x.status == "checked"
        and x.id not in history.previous_attempt
        and (online or x.kind == "mcq")
    ]
    covered: set[str] = set()
    for flag in history.open_key_points:
        if any(flag in x.key_point_ids for x in eligible):
            assert flag in {k for x in picked for k in x.key_point_ids}
            covered.add(flag)
    # The flagged questions lead: nothing outside them comes before the last flag's question.
    seen: set[str] = set()
    for item in picked:
        if set(item.key_point_ids) & (covered - seen):
            seen |= set(item.key_point_ids) & covered
        else:
            break
    assert seen == covered


def question(**changes: object) -> dict[str, object]:
    base: dict[str, object] = {
        "level": "recall",
        "kind": "mcq",
        "stem": "Which is a prime?",
        "options": ["4", "5", "6"],
        "answer_index": 1,
        "rubric": [],
        "key_point_ids": ["prime_definition"],
    }
    return base | changes


def test_a_good_mcq_and_free_text_parse() -> None:
    free = question(
        kind="free_text",
        options=[],
        answer_index=None,
        rubric=[{"key_point_id": "prime_definition", "text": "Only 1 and itself divide it."}],
    )
    parsed = GeneratedQuestions.model_validate({"questions": [question(), free]})
    assert [item.kind for item in parsed.questions] == ["mcq", "free_text"]


@pytest.mark.parametrize(
    "changes",
    [
        {"answer_index": 3},
        {"answer_index": None},
        {"options": ["4", "5"]},
        {"options": ["4", "4", "6"]},
        {"key_point_ids": []},
        {"key_point_ids": ["Not Snake"]},
        {"level": "expert"},
        {"kind": "free_text"},
        {"mastery": 1},
    ],
)
def test_a_bad_question_is_refused(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        GeneratedQuestion.model_validate(question(**changes))


def test_free_text_key_points_must_come_from_the_rubric() -> None:
    with pytest.raises(ValidationError):
        GeneratedQuestion.model_validate(
            question(
                kind="free_text",
                options=[],
                answer_index=None,
                rubric=[{"key_point_id": "other_point", "text": "x"}],
            )
        )


def test_the_key_check_passes_only_when_both_answers_are_yes() -> None:
    assert KeyCheck(key_correct=True, only_one_correct=True).passed
    assert not KeyCheck(key_correct=True, only_one_correct=False).passed
    assert not KeyCheck(key_correct=False, only_one_correct=True).passed


def test_the_output_models_hold_content_only() -> None:
    assert forbidden_fields(GeneratedQuestions) == []
    assert forbidden_fields(KeyCheck) == []
