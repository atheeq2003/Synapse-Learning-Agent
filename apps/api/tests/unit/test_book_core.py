"""Replay of the evidence log: a rebuild gives the same knowledge as the live writes, and a
retraction gives the knowledge of a log without the retracted question's answers."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from hypothesis import given
from hypothesis import strategies as st

from synapse.learning.core import book as replay
from synapse.learning.core import mastery as scoring
from synapse.learning.core.knowledge import (
    FADING,
    LEARNED,
    LEARNING,
    Book,
    Evidence,
    KnowledgeState,
    advance,
    effective_state,
)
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


# --- Review cards: the replay folds reviews into the cards ---------------------------------


T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
DAY = timedelta(days=1)
REVIEW_Q = UUID(int=104)


def stamped(
    seq: int,
    concept: UUID,
    *,
    kind: str = "check_answer",
    passed: bool = True,
    at: datetime,
    question: UUID = QUESTIONS[0],
) -> Evidence:
    return Evidence(
        seq=seq,
        concept_id=concept,
        kind=kind,
        passed=passed,
        level="apply",
        question_id=question,
        recorded_at=at,
    )


def timed_by_event(concept: UUID, event: Evidence) -> datetime:
    assert event.recorded_at is not None
    return event.recorded_at


def learned_b(at: list[datetime]) -> list[Evidence]:
    """Three applied passes on B (mastery 0.5, 0.75, 0.875): B turns Learned at the third."""
    return [stamped(i + 1, B, at=when) for i, when in enumerate(at)]


def test_a_concept_that_turns_learned_gets_a_card_timed_by_that_event() -> None:
    times = [T0, T0 + DAY, T0 + 2 * DAY]
    book, _ = replay.rebuild(learned_b(times), RULES, SNAPSHOTS, start_of=timed_by_event)
    card = book.concepts[B].card
    assert card is not None
    assert card.started_at == times[2]
    assert book.concepts[A].card is None  # A is not Learned here: it has no card


def test_without_a_start_rule_a_replay_makes_no_cards() -> None:
    book, _ = replay.rebuild(learned_b([T0, T0 + DAY, T0 + 2 * DAY]), RULES, SNAPSHOTS)
    assert book.concepts[B].once_learned
    assert book.concepts[B].card is None


def test_a_pass_on_a_faded_concept_makes_it_learned_again() -> None:
    times = [T0, T0 + DAY, T0 + 2 * DAY]
    later = T0 + 90 * DAY
    events = [*learned_b(times), stamped(4, B, kind="review", at=later, question=REVIEW_Q)]
    before_review, _ = replay.rebuild(events[:3], RULES, SNAPSHOTS, start_of=timed_by_event)
    faded = before_review.concepts[B]
    assert effective_state(faded, later) == FADING
    after_review, _ = replay.rebuild(events, RULES, SNAPSHOTS, start_of=timed_by_event)
    assert effective_state(after_review.concepts[B], later) == LEARNED


def test_a_fail_is_a_strong_negative_event_and_a_lapse_of_the_card() -> None:
    times = [T0, T0 + DAY, T0 + 2 * DAY]
    later = T0 + 10 * DAY
    before, _ = replay.rebuild(learned_b(times), RULES, SNAPSHOTS, start_of=timed_by_event)
    failed_events = [*learned_b(times), stamped(4, B, kind="review", passed=False, at=later)]
    after, _ = replay.rebuild(failed_events, RULES, SNAPSHOTS, start_of=timed_by_event)
    old, new = before.concepts[B], after.concepts[B]
    assert new.mastery < old.mastery
    assert new.card is not None and old.card is not None
    assert new.card.stability_days < old.card.stability_days
    assert new.card.due_at == later + DAY
    assert effective_state(new, later) == LEARNING


def test_a_review_of_a_concept_without_a_card_moves_mastery_only() -> None:
    event = stamped(1, C, kind="review", at=T0)
    book, scores = replay.rebuild([event], RULES, SNAPSHOTS, start_of=timed_by_event)
    assert book.concepts[C].card is None
    assert scores[C] > 0


def test_a_review_before_the_card_started_is_not_applied() -> None:
    times = [T0, T0 + DAY, T0 + 2 * DAY]
    early_review = stamped(4, B, kind="review", at=T0 + DAY + timedelta(seconds=1))
    late_start = T0 + 30 * DAY

    def start_later(concept: UUID, event: Evidence) -> datetime:
        return late_start

    book, _ = replay.rebuild(
        [*learned_b(times), early_review], RULES, SNAPSHOTS, start_of=start_later
    )
    card = book.concepts[B].card
    assert card is not None
    assert card.started_at == late_start
    assert card.last_review == late_start


def test_a_review_recorded_before_the_last_one_is_timed_at_the_last_one() -> None:
    times = [T0, T0 + DAY, T0 + 2 * DAY]
    first = stamped(4, B, kind="review", at=T0 + 9 * DAY)
    stepped_back = stamped(5, B, kind="review", at=T0 + 8 * DAY)
    book, _ = replay.rebuild(
        [*learned_b(times), first, stepped_back], RULES, SNAPSHOTS, start_of=timed_by_event
    )
    card = book.concepts[B].card
    assert card is not None
    assert card.last_review == T0 + 9 * DAY


def test_retracting_the_question_of_a_review_undoes_its_card_change() -> None:
    times = [T0, T0 + DAY, T0 + 2 * DAY]
    review_at = T0 + 20 * DAY
    with_review = [*learned_b(times), stamped(4, B, kind="review", passed=False, at=review_at)]
    retract = Evidence(
        seq=5, concept_id=B, kind="question_retracted", passed=False, question_id=REVIEW_Q
    )
    marked = [
        *learned_b(times),
        stamped(4, B, kind="review", passed=False, at=review_at, question=REVIEW_Q),
        retract,
    ]
    plain, _ = replay.rebuild(learned_b(times), RULES, SNAPSHOTS, start_of=timed_by_event)
    undone, _ = replay.rebuild(marked, RULES, SNAPSHOTS, start_of=timed_by_event)
    reviewed, _ = replay.rebuild(with_review, RULES, SNAPSHOTS, start_of=timed_by_event)
    assert undone.concepts[B].card == plain.concepts[B].card
    assert reviewed.concepts[B].card != plain.concepts[B].card
