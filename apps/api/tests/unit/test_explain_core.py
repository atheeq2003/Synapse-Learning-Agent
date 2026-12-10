"""Why a score is what it is: each event that moved it, and effects that add up to it."""

from uuid import UUID

from hypothesis import given
from hypothesis import strategies as st

from synapse.learning.core import book as replay
from synapse.learning.core.explain import explain, hundredths
from synapse.learning.core.knowledge import RETRACTED, Evidence
from synapse.learning.core.mastery import SCALE, SIGNAL_OF, SIGNALS, Rules

A, B = UUID(int=1), UUID(int=2)
QUESTION = UUID(int=101)
# B needs A.
SNAPSHOTS = {1: {B: {A}}}


def rules(weight: int = SCALE // 2) -> Rules:
    return Rules(
        version="test",
        weights={signal: weight for signal in SIGNALS},
        difficulty={"easy": SCALE, "medium": SCALE, "hard": SCALE},
    )


def event(seq: int, concept: UUID, kind: str = "check_answer", passed: bool = True) -> Evidence:
    return Evidence(seq=seq, concept_id=concept, kind=kind, passed=passed)


def test_a_shown_score_is_rounded_down() -> None:
    assert hundredths(799_999) == 79
    assert hundredths(800_000) == 80
    assert hundredths(SCALE) == 100
    assert hundredths(0) == 0


def test_changes_are_newest_first_and_signed() -> None:
    found = explain([event(1, A), event(2, A), event(3, A, passed=False)], rules(), SNAPSHOTS, A)
    assert [(c.seq, c.effect, c.raised) for c in found.changes] == [
        (3, -38, False),
        (2, 25, True),
        (1, 50, True),
    ]
    assert found.score == 37


def test_a_mistake_on_a_dependent_is_listed_on_the_prerequisite() -> None:
    found = explain(
        [event(1, A), event(2, B, "downstream_mistake", passed=False)], rules(), SNAPSHOTS, A
    )
    assert [(c.kind, c.effect) for c in found.changes] == [
        ("downstream_mistake", -25),
        ("check_answer", 50),
    ]


def test_events_that_move_nothing_are_not_listed() -> None:
    log = [
        event(1, A),
        event(2, A, "memory_edit", passed=False),
        event(3, B),  # another concept
    ]
    assert [c.seq for c in explain(log, rules(), SNAPSHOTS, A).changes] == [1]


def test_answers_to_a_retracted_question_are_not_listed() -> None:
    log = [
        Evidence(seq=1, concept_id=A, kind="check_answer", passed=True, question_id=QUESTION),
        event(2, A, "self_report"),
        Evidence(seq=3, concept_id=A, kind=RETRACTED, passed=False, question_id=QUESTION),
    ]
    found = explain(log, rules(), SNAPSHOTS, A)
    assert [c.seq for c in found.changes] == [2]
    assert found.score == 50


def test_a_move_too_small_to_show_keeps_its_direction() -> None:
    found = explain([event(1, A), event(2, A, passed=False)], rules(1_000), SNAPSHOTS, A)
    assert [(c.effect, c.raised) for c in found.changes] == [(0, False), (0, True)]


def test_no_evidence_is_a_score_of_zero() -> None:
    assert explain([], rules(), SNAPSHOTS, A).changes == ()
    assert explain([], rules(), SNAPSHOTS, A).score == 0


KINDS = sorted(SIGNAL_OF)


@given(
    st.lists(
        st.tuples(st.sampled_from([A, B]), st.sampled_from(KINDS), st.booleans()), max_size=30
    ),
    st.integers(min_value=0, max_value=SCALE),
)
def test_the_shown_effects_always_add_up_to_the_shown_score(
    drawn: list[tuple[UUID, str, bool]], weight: int
) -> None:
    log = [
        event(seq, concept, kind, passed and kind != "downstream_mistake")
        for seq, (concept, kind, passed) in enumerate(drawn, start=1)
    ]
    _, scores = replay.rebuild(log, rules(weight), SNAPSHOTS)
    for concept in (A, B):
        found = explain(log, rules(weight), SNAPSHOTS, concept)
        assert sum(c.effect for c in found.changes) == found.score
        assert found.score == hundredths(scores.get(concept, 0))
