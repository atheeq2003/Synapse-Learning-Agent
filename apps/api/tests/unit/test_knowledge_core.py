"""The Known rule at `config_version: 0` and its replay (AD-3)."""

from datetime import UTC, datetime
from uuid import UUID

from hypothesis import given
from hypothesis import strategies as st

from synapse.learning.core.knowledge import (
    KNOWN,
    PASSING_KINDS,
    UNKNOWN,
    Evidence,
    effective_state,
    prerequisite_closure,
    replay,
    step,
)

SIZE = 8
NOW = datetime(2026, 12, 4, tzinfo=UTC)


def cid(n: int) -> UUID:
    return UUID(int=n + 1)


def chain() -> dict[UUID, set[UUID]]:
    """c3 needs c2, c2 needs c1, c1 needs c0 (concept -> its direct prerequisites)."""
    return {cid(3): {cid(2)}, cid(2): {cid(1)}, cid(1): {cid(0)}}


def test_a_passed_concept_and_everything_behind_it_is_known() -> None:
    known = step(frozenset(), Evidence(1, cid(2), "check_answer", True), chain())
    assert known == {cid(2), cid(1), cid(0)}


def test_a_probe_pass_counts_and_a_failed_answer_does_not() -> None:
    assert step(frozenset(), Evidence(1, cid(1), "probe_answer", True), chain()) == {cid(1), cid(0)}
    assert step(frozenset(), Evidence(1, cid(1), "check_answer", False), chain()) == frozenset()


def test_an_unrelated_kind_does_not_make_a_concept_known() -> None:
    assert step(frozenset(), Evidence(1, cid(1), "chat_signal", True), chain()) == frozenset()


def test_dependents_stay_unknown() -> None:
    known = step(frozenset(), Evidence(1, cid(1), "check_answer", True), chain())
    assert cid(2) not in known
    assert cid(3) not in known


def test_closure_survives_a_cycle() -> None:
    cyclic = {cid(0): {cid(1)}, cid(1): {cid(0)}}
    assert prerequisite_closure(cid(0), cyclic) == {cid(1)}


def test_effective_state_is_unknown_without_a_row() -> None:
    assert effective_state(None, NOW) == UNKNOWN
    assert effective_state(KNOWN, NOW) == KNOWN


@st.composite
def histories(draw: st.DrawFn) -> tuple[dict[UUID, set[UUID]], list[Evidence]]:
    """A random DAG (edges only from a lower to a higher index) and some events on it."""
    prerequisites: dict[UUID, set[UUID]] = {}
    for dst in range(SIZE):
        for src in range(dst):
            if draw(st.booleans()):
                prerequisites.setdefault(cid(dst), set()).add(cid(src))
    events = [
        Evidence(
            seq,
            cid(draw(st.integers(0, SIZE - 1))),
            draw(
                st.sampled_from(
                    ["check_answer", "probe_answer", "inferred_pass", "chat_signal", "memory_edit"]
                )
            ),
            draw(st.booleans()),
        )
        for seq in range(1, draw(st.integers(0, 10)) + 1)
    ]
    return prerequisites, events


@given(histories())
def test_replay_gives_what_recording_one_by_one_stored(
    history: tuple[dict[UUID, set[UUID]], list[Evidence]],
) -> None:
    prerequisites, events = history
    stored: frozenset[UUID] = frozenset()
    for event in events:  # what record_evidence does: add, or clear the one concept
        stored = step(stored, event, prerequisites)
    assert replay(reversed(events), prerequisites) == stored  # replay sorts by seq


@given(histories())
def test_known_is_closed_under_prerequisites_and_only_passes_add(
    history: tuple[dict[UUID, set[UUID]], list[Evidence]],
) -> None:
    prerequisites, events = history
    known = replay(events, prerequisites)
    for concept in known:
        assert prerequisite_closure(concept, prerequisites) <= known
    passed = {e.concept_id for e in events if e.passed and e.kind in PASSING_KINDS}
    assert passed <= known
    assert known <= {c for p in passed for c in {p, *prerequisite_closure(p, prerequisites)}}


def test_a_positive_self_report_changes_nothing() -> None:
    assert step(frozenset(), Evidence(1, cid(1), "self_report", True), chain()) == frozenset()
    assert step(frozenset({cid(1)}), Evidence(2, cid(1), "self_report", True), chain()) == {cid(1)}


def test_i_dont_know_this_clears_only_its_concept_and_a_later_pass_restores_it() -> None:
    events = [
        Evidence(1, cid(2), "check_answer", True),
        Evidence(2, cid(1), "self_report", False),
    ]
    assert replay(events, chain()) == {cid(2), cid(0)}
    again = [*events, Evidence(3, cid(2), "check_answer", True)]
    assert replay(again, chain()) == {cid(2), cid(1), cid(0)}


def test_clearing_a_concept_that_was_never_known_is_a_no_op() -> None:
    assert replay([Evidence(1, cid(3), "self_report", False)], chain()) == frozenset()


def test_an_inferred_pass_counts_like_a_pass_and_a_failed_one_does_not() -> None:
    assert step(frozenset(), Evidence(1, cid(1), "inferred_pass", True), chain()) == {
        cid(1),
        cid(0),
    }
    assert step(frozenset(), Evidence(1, cid(1), "inferred_pass", False), chain()) == frozenset()


def test_a_probe_pass_with_its_explicit_inferred_rows_replays_to_the_same_known_set() -> None:
    events = [
        Evidence(1, cid(3), "probe_answer", True),
        Evidence(2, cid(0), "inferred_pass", True),
        Evidence(3, cid(1), "inferred_pass", True),
        Evidence(4, cid(2), "inferred_pass", True),
    ]
    assert replay(events, chain()) == {cid(0), cid(1), cid(2), cid(3)}


def test_a_memory_edit_never_changes_the_known_set() -> None:
    known = frozenset({cid(0), cid(1)})
    assert step(known, Evidence(3, cid(1), "memory_edit", False), chain()) == known
    assert step(frozenset(), Evidence(1, cid(1), "memory_edit", False), chain()) == frozenset()
