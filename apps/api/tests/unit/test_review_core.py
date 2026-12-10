"""The review session's rules: order, cap, left-out reviews, day count and level rotation."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from hypothesis import given
from hypothesis import strategies as st

from synapse.learning.core import reviews as rules
from synapse.learning.core.questions import LEVELS

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def concept(n: int) -> UUID:
    return UUID(int=n)


def due(n: int, hours_overdue: int) -> rules.Due:
    at = NOW - timedelta(hours=hours_overdue)
    return rules.Due(concept(n), at, at - timedelta(days=5))


def test_most_overdue_comes_first() -> None:
    items = [due(1, 2), due(2, 30), due(3, 10)]
    found = rules.plan(items, {concept(1), concept(2), concept(3)})
    assert found.served == (concept(2), concept(3), concept(1))


def test_ties_are_ordered_by_concept_id() -> None:
    same = NOW - timedelta(hours=1)
    items = [rules.Due(concept(9), same, same), rules.Due(concept(4), same, same)]
    found = rules.plan(items, {concept(4), concept(9)})
    assert found.served == (concept(4), concept(9))


def test_the_session_covers_at_most_the_cap_and_counts_every_due_review() -> None:
    items = [due(n, n) for n in range(1, 48)]  # 47 due, all with a question
    found = rules.plan(items, {d.concept_id for d in items})
    assert found.due_total == 47
    assert len(found.served) == rules.SESSION_CAP == 20
    assert found.served == tuple(concept(n) for n in range(47, 27, -1))
    assert found.left_out == 0


def test_a_due_review_with_no_servable_question_is_left_out_and_not_served() -> None:
    items = [due(1, 5), due(2, 4), due(3, 3)]
    found = rules.plan(items, {concept(1), concept(3)})
    assert found.served == (concept(1), concept(3))
    assert found.left_out == 1
    assert found.due_total == 3


def test_leaving_out_frees_a_place_under_the_cap() -> None:
    # Left out reviews do not use up the cap: the twenty servable ones are still served.
    items = [due(n, 100 - n) for n in range(1, 26)]
    servable = {concept(n) for n in range(1, 26) if n % 2 == 0}
    found = rules.plan(items, servable)
    assert len(found.served) == 12
    assert found.left_out == 13


def test_nothing_due_is_an_empty_plan() -> None:
    assert rules.plan([], set()) == rules.Plan(due_total=0, served=(), left_out=0)


def test_days_since_counts_whole_days_and_never_goes_negative() -> None:
    assert rules.days_since(NOW - timedelta(days=12, hours=5), NOW) == 12
    assert rules.days_since(NOW, NOW) == 0
    assert rules.days_since(NOW + timedelta(hours=1), NOW) == 0


def test_the_seed_is_repeatable_and_changes_after_a_review() -> None:
    first = rules.seed_for(concept(7), NOW)
    assert first == rules.seed_for(concept(7), NOW)
    assert first != rules.seed_for(concept(7), NOW + timedelta(days=1))
    assert first != rules.seed_for(concept(8), NOW)


def test_the_level_mix_asks_for_one_question_of_one_level() -> None:
    for seed in range(12):
        mix = rules.level_mix(seed)
        assert sorted(mix) == sorted(LEVELS)
        assert sum(mix.values()) == 1
        assert mix[LEVELS[seed % len(LEVELS)]] == 1


@given(
    overdue=st.lists(st.integers(min_value=0, max_value=5000), max_size=60, unique=True),
    servable_mask=st.lists(st.booleans(), min_size=60, max_size=60),
    cap=st.integers(min_value=0, max_value=25),
)
def test_plan_properties(overdue: list[int], servable_mask: list[bool], cap: int) -> None:
    items = [due(i + 1, hours) for i, hours in enumerate(overdue)]
    servable = {concept(i + 1) for i in range(len(overdue)) if servable_mask[i]}
    found = rules.plan(items, servable, cap=cap)
    ready = [
        d
        for d in sorted(items, key=lambda d: (d.due_at, str(d.concept_id)))
        if d.concept_id in servable
    ]
    assert found.due_total == len(items)
    assert found.left_out == len(items) - len(ready)
    assert len(found.served) <= cap
    assert set(found.served) <= servable
    assert list(found.served) == [d.concept_id for d in ready[:cap]]
