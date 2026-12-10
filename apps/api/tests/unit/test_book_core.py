"""Replay of the evidence log: a rebuild gives the same knowledge as the live writes, and a
retraction gives the knowledge of a log without the retracted question's answers."""

from uuid import UUID

from hypothesis import given
from hypothesis import strategies as st

from synapse.learning.core import book as replay
from synapse.learning.core import mastery as scoring
from synapse.learning.core.knowledge import Book, Evidence, KnowledgeState, advance
from synapse.learning.core.mastery import SCALE, SIGNALS, Rules

A, B, C = UUID(int=1), UUID(int=2), UUID(int=3)
QUESTIONS = [UUID(int=101), UUID(int=102), UUID(int=103)]
# B needs A; C needs B.
NEEDS: dict[UUID, set[UUID]] = {B: {A}, C: {B}}
SNAPSHOTS = {1: NEEDS}
RULES = Rules(
    version="test",
    weights={signal: SCALE // 2 for signal in SIGNALS},
    difficulty={"easy": SCALE, "medium": SCALE, "hard": SCALE},
)
KEYS = ("definition", "example")


def answer(
    seq: int,
    concept: UUID,
    question: UUID,
    *,
    kind: str,
    passed: bool,
    level: str,
    sure: bool,
    keys: tuple[str, ...],
) -> Evidence:
    return Evidence(
        seq=seq,
        concept_id=concept,
        kind=kind,
        passed=passed,
        level=level,
        sure=sure,
        key_point_ids=keys,
        question_id=question,
    )


def standing(book: Book) -> dict[UUID, tuple[int, bool, bool, bool, int]]:
    """What a stored row holds, for comparing two books (the flag seq is left out on purpose)."""
    return {
        concept: (
            ks.mastery,
            ks.cleared,
            ks.applied,
            ks.once_learned,
            ks.open_misconceptions,
        )
        for concept, ks in book.concepts.items()
    }


def open_flags(book: Book) -> set[tuple[UUID, str]]:
    return {key for key, row in book.flags.items() if row.open}


def test_a_rebuild_matches_folding_the_same_events_one_by_one() -> None:
    events = [
        answer(
            1,
            A,
            QUESTIONS[0],
            kind="check_answer",
            passed=True,
            level="apply",
            sure=False,
            keys=KEYS,
        ),
        answer(
            2,
            B,
            QUESTIONS[1],
            kind="check_answer",
            passed=False,
            level="recall",
            sure=True,
            keys=("example",),
        ),
    ]
    book, scores = replay.rebuild(events, RULES, SNAPSHOTS)
    folded = Book()
    total: dict[UUID, int] = {}
    for event in events:
        moved = scoring.step(total, _mastery(event), RULES, NEEDS)
        total.update(moved)
        folded = advance(folded, event, NEEDS, moved)
    assert book == folded
    assert scores == {concept: score for concept, score in total.items() if score}


def test_a_retracted_question_leaves_no_trace_in_the_standings() -> None:
    kept = answer(
        1, A, QUESTIONS[0], kind="check_answer", passed=True, level="recall", sure=False, keys=KEYS
    )
    wrong = answer(
        2, B, QUESTIONS[1], kind="check_answer", passed=True, level="apply", sure=False, keys=KEYS
    )
    retract = Evidence(3, B, "question_retracted", False, question_id=QUESTIONS[1])
    with_retraction, scores_with = replay.rebuild([kept, wrong, retract], RULES, SNAPSHOTS)
    without, scores_without = replay.rebuild([kept], RULES, SNAPSHOTS)
    assert standing(with_retraction) == standing(without)
    assert scores_with == scores_without
    assert B not in scores_with


def test_a_retracted_question_cancels_its_open_flags() -> None:
    flagged = answer(
        1, A, QUESTIONS[2], kind="check_answer", passed=False, level="recall", sure=True, keys=KEYS
    )
    book, _ = replay.rebuild([flagged], RULES, SNAPSHOTS)
    assert open_flags(book) == {(A, "definition"), (A, "example")}
    retract = Evidence(2, A, "question_retracted", False, question_id=QUESTIONS[2])
    after, _ = replay.rebuild([flagged, retract], RULES, SNAPSHOTS)
    assert open_flags(after) == set()
    assert after.concepts.get(A, KnowledgeState()).open_misconceptions == 0


def test_a_retraction_of_one_question_keeps_the_others() -> None:
    other = answer(
        1,
        A,
        QUESTIONS[0],
        kind="check_answer",
        passed=False,
        level="recall",
        sure=True,
        keys=("definition",),
    )
    gone = answer(
        2,
        A,
        QUESTIONS[1],
        kind="check_answer",
        passed=False,
        level="recall",
        sure=True,
        keys=("example",),
    )
    retract = Evidence(3, A, "question_retracted", False, question_id=QUESTIONS[1])
    book, _ = replay.rebuild([other, gone, retract], RULES, SNAPSHOTS)
    assert open_flags(book) == {(A, "definition")}


def test_a_retraction_naming_no_question_is_not_a_cancellation() -> None:
    assert replay.cancelled([Evidence(1, A, "question_retracted", False)]) == frozenset()


def _mastery(event: Evidence) -> scoring.MasteryEvent:
    return scoring.MasteryEvent(
        seq=event.seq,
        concept_id=event.concept_id,
        kind=event.kind,
        passed=event.passed,
        difficulty=event.difficulty,
        graph_version=event.graph_version,
    )


@given(
    st.lists(
        st.tuples(
            st.sampled_from([A, B, C]),
            st.sampled_from(QUESTIONS),
            st.sampled_from(["check_answer", "probe_answer"]),
            st.booleans(),
            st.sampled_from(["recall", "apply", "transfer"]),
            st.booleans(),
            st.sampled_from([("definition",), ("example",), ("definition", "example")]),
        ),
        max_size=12,
    ),
    st.sampled_from(QUESTIONS),
)
def test_retracting_a_question_gives_the_knowledge_of_a_log_without_it(
    rows: list[tuple[UUID, UUID, str, bool, str, bool, tuple[str, ...]]], gone: UUID
) -> None:
    """For any answers and any retracted question: the replay with the retraction equals the
    replay of the log without that question's answers (scores, standings and open flags)."""
    events = [
        answer(
            seq,
            concept,
            question,
            kind=kind,
            passed=passed,
            level=level,
            sure=sure,
            keys=keys,
        )
        for seq, (concept, question, kind, passed, level, sure, keys) in enumerate(rows, start=1)
    ]
    retract = Evidence(len(events) + 1, A, "question_retracted", False, question_id=gone)
    with_retraction, scores_with = replay.rebuild([*events, retract], RULES, SNAPSHOTS)
    without = [e for e in events if e.question_id != gone]
    reference, scores_without = replay.rebuild(without, RULES, SNAPSHOTS)
    assert scores_with == scores_without
    assert standing(with_retraction) == standing(reference)
    assert open_flags(with_retraction) == open_flags(reference)
