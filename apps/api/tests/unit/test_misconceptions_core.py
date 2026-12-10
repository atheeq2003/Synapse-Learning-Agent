"""Misconception flags: opened by a wrong answer tagged sure, closed by a later correct
answer on the same key point. Pure set logic."""

from uuid import UUID

from synapse.learning.core.grading import GradeResult, PointGrade, touched_key_points
from synapse.learning.core.misconceptions import FlagRow, advance, open_count

A, B = UUID(int=1), UUID(int=2)
Q1, Q2 = UUID(int=11), UUID(int=12)


def step(
    flags: dict[tuple[UUID, str], FlagRow],
    *,
    seq: int,
    kind: str = "check_answer",
    concept: UUID = A,
    passed: bool,
    sure: bool = False,
    keys: tuple[str, ...] = ("definition",),
    question: UUID = Q1,
) -> dict[tuple[UUID, str], FlagRow]:
    return advance(
        flags,
        kind=kind,
        concept_id=concept,
        passed=passed,
        sure=sure,
        key_point_ids=keys,
        seq=seq,
        question_id=question,
    )


def test_a_wrong_answer_tagged_sure_opens_a_flag_on_each_key_point() -> None:
    flags = step({}, seq=1, passed=False, sure=True, keys=("definition", "example"))
    assert flags == {
        (A, "definition"): FlagRow(True, 1, Q1),
        (A, "example"): FlagRow(True, 1, Q1),
    }


def test_a_wrong_answer_not_tagged_sure_opens_nothing() -> None:
    assert step({}, seq=1, passed=False, sure=False) == {}


def test_a_correct_answer_opens_nothing_even_when_sure() -> None:
    assert step({}, seq=1, passed=True, sure=True) == {}


def test_a_later_correct_answer_on_the_key_point_closes_the_flag() -> None:
    opened = step({}, seq=1, passed=False, sure=True)
    closed = step(opened, seq=2, passed=True)
    assert closed == {(A, "definition"): FlagRow(False, 2, Q1)}
    assert open_count(closed, A) == 0


def test_a_correct_answer_closes_only_the_key_points_it_covered() -> None:
    opened = step({}, seq=1, passed=False, sure=True, keys=("definition", "example"))
    closed = step(opened, seq=2, passed=True, keys=("example",))
    assert closed[(A, "definition")].open is True
    assert closed[(A, "example")].open is False


def test_a_correct_answer_on_another_concept_does_not_close_it() -> None:
    opened = step({}, seq=1, passed=False, sure=True)
    other = step(opened, seq=2, passed=True, concept=B)
    assert other[(A, "definition")].open is True


def test_a_correct_answer_without_a_flag_creates_nothing() -> None:
    assert step({}, seq=1, passed=True) == {}


def test_a_flag_opens_again_after_it_closed_and_keeps_its_history() -> None:
    flags = step({}, seq=1, passed=False, sure=True)
    flags = step(flags, seq=2, passed=True)
    flags = step(flags, seq=3, passed=False, sure=True, question=Q2)
    assert flags == {(A, "definition"): FlagRow(True, 3, Q2)}


def test_a_probe_answer_closes_a_flag_like_a_check_answer() -> None:
    opened = step({}, seq=1, passed=False, sure=True)
    closed = step(opened, seq=2, kind="probe_answer", passed=True)
    assert closed[(A, "definition")].open is False


def test_events_that_are_not_answers_never_touch_flags() -> None:
    opened = step({}, seq=1, passed=False, sure=True)
    for kind in ("self_report", "inferred_pass", "downstream_mistake", "chat_signal"):
        assert step(opened, seq=2, kind=kind, passed=True) == opened
        assert step({}, seq=2, kind=kind, passed=False, sure=True) == {}


def test_the_open_count_counts_only_open_flags_of_the_concept() -> None:
    flags = step({}, seq=1, passed=False, sure=True, keys=("a", "b"))
    flags = step(flags, seq=2, passed=False, sure=True, concept=B, keys=("c",))
    flags = step(flags, seq=3, passed=True, keys=("a",))
    assert open_count(flags, A) == 1
    assert open_count(flags, B) == 1
    assert open_count({}, A) == 0


def test_a_free_text_wrong_answer_bears_on_the_points_it_missed() -> None:
    grade = GradeResult(
        points=[
            PointGrade(key_point_id="kp_a", result="covered"),
            PointGrade(key_point_id="kp_b", result="missed"),
            PointGrade(key_point_id="kp_c", result="misconception", misconception_id="wrong_idea"),
        ]
    )
    assert touched_key_points(grade, ["kp_a", "kp_b", "kp_c"], passed=False) == ("kp_b", "kp_c")


def test_a_free_text_pass_bears_on_the_points_it_covered() -> None:
    grade = GradeResult(points=[PointGrade(key_point_id="kp_a", result="covered")])
    assert touched_key_points(grade, ["kp_a"], passed=True) == ("kp_a",)


def test_a_wrong_answer_that_covered_everything_bears_on_every_point() -> None:
    grade = GradeResult(points=[PointGrade(key_point_id="kp_a", result="covered")])
    assert touched_key_points(grade, ["kp_a"], passed=False) == ("kp_a",)


def test_a_multiple_choice_answer_bears_on_all_of_its_key_points() -> None:
    assert touched_key_points(None, ["kp_a", "kp_b"], passed=False) == ("kp_a", "kp_b")
    assert touched_key_points(None, ["kp_a", "kp_b"], passed=True) == ("kp_a", "kp_b")
