"""The concept state rules."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from synapse.learning.core.knowledge import (
    FADING,
    LEARNED,
    LEARNING,
    UNKNOWN,
    Book,
    Evidence,
    KnowledgeState,
    advance,
    effective_state,
    prerequisite_closure,
    retrievability,
)
from synapse.learning.core.misconceptions import FlagRow
from synapse.learning.core.scheduling import first_card

NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)
A, B, C = UUID(int=1), UUID(int=2), UUID(int=3)
Q1, Q2 = UUID(int=101), UUID(int=102)
# B needs A, C needs B (A is the root of the chain).
NEEDS: dict[UUID, set[UUID]] = {B: {A}, C: {B}}

SOLID = KnowledgeState(mastery=900_000, applied=True)


def ks(base: KnowledgeState = SOLID, **changes: object) -> KnowledgeState:
    return replace(base, **changes)  # type: ignore[arg-type]


def event(
    seq: int,
    concept: UUID = B,
    kind: str = "check_answer",
    *,
    passed: bool = True,
    level: str | None = "apply",
    sure: bool = False,
    key_point_ids: tuple[str, ...] = (),
    question_id: UUID | None = Q1,
) -> Evidence:
    return Evidence(
        seq=seq,
        concept_id=concept,
        kind=kind,
        passed=passed,
        level=level,
        sure=sure,
        key_point_ids=key_point_ids,
        question_id=question_id,
    )


def book_of(*events: Evidence) -> Book:
    book = Book()
    for ev in events:
        book = advance(book, ev, NEEDS, {})
    return book


# --- The rules, first match wins -------------------------------------------------------------


def test_rule_1_a_clear_is_unknown_even_when_everything_else_says_learned() -> None:
    assert effective_state(ks(cleared=True), NOW) == UNKNOWN


def test_rule_2_mastery_below_0_3_is_unknown() -> None:
    assert effective_state(ks(mastery=299_999), NOW) == UNKNOWN
    assert effective_state(ks(mastery=300_000, applied=False), NOW) == LEARNING


def test_rule_2_comes_before_fading() -> None:
    faded = ks(once_learned=True, card=first_card(NOW - timedelta(days=60)))
    assert effective_state(faded, NOW) == FADING
    assert effective_state(ks(faded, mastery=100_000), NOW) == UNKNOWN


def test_rule_3_a_once_learned_concept_fades_below_0_9_retrievability() -> None:
    decayed = ks(once_learned=True, card=first_card(NOW - timedelta(days=30)))
    recall = retrievability(decayed, NOW)
    assert recall is not None
    assert recall < 0.9
    assert effective_state(decayed, NOW) == FADING


def test_rule_3_needs_a_once_learned_concept() -> None:
    decayed = ks(once_learned=False, card=first_card(NOW - timedelta(days=30)))
    assert effective_state(decayed, NOW) == LEARNED


def test_rule_3_needs_a_review_card() -> None:
    assert effective_state(ks(once_learned=True), NOW) == LEARNED
    assert retrievability(ks(once_learned=True), NOW) is None


def test_rule_3_does_not_fade_a_card_made_now() -> None:
    fresh = ks(once_learned=True, card=first_card(NOW))
    assert retrievability(fresh, NOW) == pytest.approx(1.0)
    assert effective_state(fresh, NOW) == LEARNED


def test_a_card_is_about_0_9_when_due_and_falls_after_that() -> None:
    card = first_card(NOW)
    at_due = retrievability(ks(card=card), card.due_at)
    assert at_due is not None
    assert at_due == pytest.approx(0.9, abs=0.02)
    later = retrievability(ks(card=card), card.due_at + timedelta(days=5))
    assert later is not None
    assert later < at_due


def test_rule_4_learned_needs_mastery_0_8_an_applied_pass_and_no_open_flag() -> None:
    assert effective_state(SOLID, NOW) == LEARNED
    assert effective_state(ks(mastery=800_000), NOW) == LEARNED
    assert effective_state(ks(mastery=799_999), NOW) == LEARNING
    assert effective_state(ks(applied=False), NOW) == LEARNING
    assert effective_state(ks(open_misconceptions=1), NOW) == LEARNING


def test_rule_5_is_learning_otherwise() -> None:
    assert effective_state(KnowledgeState(mastery=500_000), NOW) == LEARNING
    assert effective_state(KnowledgeState(), NOW) == UNKNOWN


def test_a_knowledge_state_checks_its_own_ranges() -> None:
    with pytest.raises(ValueError):
        KnowledgeState(mastery=1_000_001)
    with pytest.raises(ValueError):
        KnowledgeState(open_misconceptions=-1)


# --- Transitions: how one event moves the inputs ----------------------------------------------


def test_a_passing_answer_at_apply_marks_the_concept_applied() -> None:
    applied = book_of(event(1, B, level="apply"))
    assert applied.concepts[B].applied is True


def test_a_recall_answer_does_not_mark_applied() -> None:
    assert book_of(event(1, B, level="recall")).concepts.get(B, KnowledgeState()).applied is False


def test_a_failed_answer_changes_no_standing() -> None:
    book = book_of(event(1, B, level="apply", passed=False))
    assert book.concepts.get(B, KnowledgeState()) == KnowledgeState()


def test_an_inferred_pass_marks_applied_without_a_level() -> None:
    book = book_of(event(1, A, kind="inferred_pass", level=None))
    assert book.concepts[A].applied is True


def test_i_dont_know_this_clears_its_concept_until_a_later_pass() -> None:
    cleared = book_of(event(1, B, kind="self_report", passed=False, level=None))
    assert effective_state(cleared.concepts[B], NOW) == UNKNOWN

    back = advance(cleared, event(2, B, level="recall"), NEEDS, {})
    assert back.concepts[B].cleared is False


def test_a_later_pass_of_a_dependent_restores_a_cleared_prerequisite() -> None:
    cleared = book_of(event(1, A, kind="self_report", passed=False, level=None))
    assert cleared.concepts[A].cleared is True
    restored = advance(cleared, event(2, C, level="recall"), NEEDS, {})
    assert restored.concepts[A].cleared is False
    assert restored.concepts[B].cleared is False


def test_i_know_this_changes_no_state() -> None:
    before = book_of(event(1, B, level="recall"))
    after = advance(before, event(2, B, kind="self_report", passed=True, level=None), NEEDS, {})
    assert after == before


def test_a_pass_proves_its_prerequisites_only_as_inferred_passes_mark_them_applied() -> None:
    proven = book_of(event(1, C, level="apply"))
    assert proven.concepts.get(A, KnowledgeState()).applied is False
    assert proven.concepts[C].applied is True


def test_mastery_moves_come_from_the_caller_and_are_stored() -> None:
    book = advance(Book(), event(1, B), NEEDS, {B: 640_000, A: 200_000})
    assert book.concepts[B].mastery == 640_000
    assert book.concepts[A].mastery == 200_000


def test_learned_is_kept_once_reached_so_a_later_drop_can_fade() -> None:
    learned = book_of(event(1, B, level="apply"))
    learned = advance(learned, event(2, B, level="apply"), NEEDS, {B: 900_000})
    assert learned.concepts[B].once_learned is True
    dropped = advance(learned, event(3, B, kind="check_answer", passed=False), NEEDS, {B: 100_000})
    assert dropped.concepts[B].once_learned is True
    assert effective_state(dropped.concepts[B], NOW) == UNKNOWN


def test_a_concept_is_not_learned_until_its_mastery_reaches_the_bar() -> None:
    book = advance(Book(), event(1, B, level="apply"), NEEDS, {B: 700_000})
    assert book.concepts[B].once_learned is False
    assert effective_state(book.concepts[B], NOW) == LEARNING


def test_a_sure_wrong_answer_opens_a_flag_that_keeps_a_learned_concept_learning() -> None:
    learned = advance(Book(), event(1, B, level="apply"), NEEDS, {B: 900_000})
    assert effective_state(learned.concepts[B], NOW) == LEARNED
    flagged = advance(
        learned,
        event(2, B, passed=False, sure=True, key_point_ids=("definition",)),
        NEEDS,
        {},
    )
    assert flagged.concepts[B].open_misconceptions == 1
    assert effective_state(flagged.concepts[B], NOW) == LEARNING


def test_a_correct_answer_on_the_key_point_closes_the_flag_and_learned_returns() -> None:
    flagged = book_of(
        event(1, B, level="apply"),
        event(2, B, passed=False, sure=True, key_point_ids=("definition",)),
    )
    closed = advance(
        flagged,
        event(3, B, level="apply", key_point_ids=("definition",)),
        NEEDS,
        {B: 900_000},
    )
    assert closed.concepts[B].open_misconceptions == 0
    assert effective_state(closed.concepts[B], NOW) == LEARNED


def test_a_retraction_event_changes_no_standing_itself() -> None:
    book = book_of(event(1, B, level="apply"))
    assert advance(book, Evidence(2, B, "question_retracted", False), NEEDS, {}) == book


def test_the_closure_of_a_concept_is_its_transitive_prerequisites() -> None:
    assert prerequisite_closure(C, NEEDS) == {A, B}
    assert prerequisite_closure(A, NEEDS) == frozenset()
    assert prerequisite_closure(C, {A: {C}, C: {A}}) == {A}


def test_flags_are_stored_as_rows_of_the_book() -> None:
    book = book_of(event(1, B, passed=False, sure=True, key_point_ids=("k",), question_id=Q2))
    assert book.flags == {(B, "k"): FlagRow(True, 1, Q2)}
