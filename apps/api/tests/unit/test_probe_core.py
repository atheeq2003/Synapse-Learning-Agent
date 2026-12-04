"""Which concepts the frontier probe asks about, and the rules of a probe (FR-8, AD-25)."""

from uuid import UUID

from hypothesis import given
from hypothesis import strategies as st

from synapse.graph.core.probe import (
    MAX_CONCEPTS,
    MIN_CONCEPTS,
    frontier_fraction,
    pick_probe_concepts,
)
from synapse.learning.core import probe as rules


def cid(n: int) -> UUID:
    return UUID(int=n + 1)


def path(size: int) -> list[UUID]:
    return [cid(n) for n in range(size)]


def test_fewer_than_three_eligible_concepts_pick_nothing() -> None:
    assert pick_probe_concepts(path(10), {cid(1), cid(5)}, shown_depth=2, max_depth=3) == []


def test_three_to_five_concepts_most_advanced_first() -> None:
    picked = pick_probe_concepts(path(12), set(path(12)), shown_depth=2, max_depth=3)
    assert len(picked) == MAX_CONCEPTS
    at = {c: i for i, c in enumerate(path(12))}
    assert [at[c] for c in picked] == sorted((at[c] for c in picked), reverse=True)


def test_exactly_three_eligible_concepts_are_all_asked() -> None:
    eligible = {cid(2), cid(6), cid(9)}
    assert set(pick_probe_concepts(path(12), eligible, shown_depth=2, max_depth=3)) == eligible


def test_only_eligible_concepts_on_the_path_are_picked() -> None:
    eligible = {cid(n) for n in range(0, 20, 2)}
    picked = pick_probe_concepts(path(10), eligible, shown_depth=2, max_depth=3)
    assert set(picked) <= eligible & set(path(10))


def test_a_deeper_calibration_puts_the_frontier_earlier_on_the_path() -> None:
    everything = set(path(30))
    at = {c: i for i, c in enumerate(path(30))}
    quick = pick_probe_concepts(path(30), everything, shown_depth=1, max_depth=3)
    thorough = pick_probe_concepts(path(30), everything, shown_depth=3, max_depth=3)
    assert sum(at[c] for c in quick) > sum(at[c] for c in thorough)
    assert frontier_fraction(1, 3) > frontier_fraction(3, 3)


def test_the_choice_does_not_depend_on_the_order_of_the_eligible_set() -> None:
    members = [cid(n) for n in (3, 4, 5, 6, 7, 8, 9)]
    first = pick_probe_concepts(path(12), members, shown_depth=2, max_depth=3)
    again = pick_probe_concepts(path(12), list(reversed(members)), shown_depth=2, max_depth=3)
    assert first == again


@given(
    size=st.integers(0, 40),
    eligible=st.sets(st.integers(0, 45)),
    depth=st.integers(0, 8),
    max_depth=st.integers(0, 6),
)
def test_a_pick_is_empty_or_3_to_5_distinct_eligible_path_concepts(
    size: int, eligible: set[int], depth: int, max_depth: int
) -> None:
    ids = {cid(n) for n in eligible}
    picked = pick_probe_concepts(path(size), ids, shown_depth=depth, max_depth=max_depth)
    assert picked == pick_probe_concepts(path(size), ids, shown_depth=depth, max_depth=max_depth)
    if picked:
        assert MIN_CONCEPTS <= len(picked) <= MAX_CONCEPTS
        assert len(set(picked)) == len(picked)
        assert set(picked) <= ids & set(path(size))
    else:
        assert len(ids & set(path(size))) < MIN_CONCEPTS


def test_a_pass_skips_the_pending_concepts_it_depends_on() -> None:
    assert rules.skipped_after_pass([cid(1), cid(2), cid(5)], {cid(1), cid(2), cid(3)}) == [
        cid(1),
        cid(2),
    ]


def test_a_probe_is_finished_when_nothing_is_pending() -> None:
    assert rules.is_finished(["passed", "skipped", "failed"])
    assert not rules.is_finished(["passed", "pending"])


def test_a_fail_opens_only_the_concepts_below_that_are_still_unknown() -> None:
    assert rules.opened_after_fail({cid(1), cid(2), cid(3)}, {cid(2)}) == sorted(
        [cid(1), cid(3)], key=str
    )


def test_the_offer_needs_three_concepts_with_questions() -> None:
    assert not rules.offer_ready(2)
    assert rules.offer_ready(3)
