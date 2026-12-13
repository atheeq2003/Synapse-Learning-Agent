"""Agreement between the relate judge and human ratings: the metric on hand-made pairs, the target
rule, and properties that must hold for any pairs."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from synapse.tutor.core.relate_agreement import TARGET, Agreement, compare, judge_agreement


def test_matching_verdicts_agree() -> None:
    result = judge_agreement([(True, True), (False, False)])
    assert (result.agree, result.total) == (2, 2)
    assert result.rate == 1.0
    assert (result.false_passes, result.false_fails) == (0, 0)


def test_a_pass_on_a_bridge_a_person_rejected_is_a_false_pass() -> None:
    result = judge_agreement([(True, False)])
    assert (result.agree, result.total, result.false_passes, result.false_fails) == (0, 1, 1, 0)


def test_a_fail_on_a_bridge_a_person_accepted_is_a_false_fail() -> None:
    result = judge_agreement([(False, True)])
    assert (result.agree, result.total, result.false_passes, result.false_fails) == (0, 1, 0, 1)


def test_rate_is_the_share_of_rated_cases_that_agree() -> None:
    pairs = [(True, True), (True, True), (True, False), (False, True)]
    result = judge_agreement(pairs)
    assert (result.agree, result.total) == (2, 4)
    assert result.rate == pytest.approx(0.5)


def test_no_rated_case_has_no_rate_and_no_verdict() -> None:
    result = judge_agreement([])
    assert result.rate is None
    assert result.meets() is None


def test_the_target_is_80_percent_and_is_inclusive() -> None:
    assert TARGET == 0.80
    at_target = judge_agreement([(True, True)] * 4 + [(True, False)])
    assert at_target.rate == pytest.approx(0.8)
    assert at_target.meets() is True
    below = judge_agreement([(True, True)] * 3 + [(True, False)] * 2)
    assert below.meets() is False


def test_a_custom_target_is_used_when_given() -> None:
    result = Agreement(agree=7, total=10, false_passes=2, false_fails=1)
    assert result.meets(0.7) is True
    assert result.meets(0.8) is False


pairs_strategy = st.lists(st.tuples(st.booleans(), st.booleans()), max_size=60)


@given(pairs_strategy)
def test_the_counts_always_add_up(pairs: list[tuple[bool, bool]]) -> None:
    result = judge_agreement(pairs)
    assert result.total == len(pairs)
    assert result.agree + result.false_passes + result.false_fails == result.total
    assert 0 <= result.agree <= result.total


@given(pairs_strategy)
def test_the_rate_is_a_share_between_zero_and_one(pairs: list[tuple[bool, bool]]) -> None:
    rate = judge_agreement(pairs).rate
    if pairs:
        assert rate is not None and 0.0 <= rate <= 1.0
    else:
        assert rate is None


@given(pairs_strategy)
def test_the_order_of_cases_does_not_change_the_result(pairs: list[tuple[bool, bool]]) -> None:
    assert judge_agreement(pairs) == judge_agreement(list(reversed(pairs)))


@given(pairs_strategy)
def test_flipping_every_verdict_turns_agreements_into_mismatches(
    pairs: list[tuple[bool, bool]],
) -> None:
    flipped = judge_agreement([(not judged, human) for judged, human in pairs])
    plain = judge_agreement(pairs)
    assert flipped.agree == plain.total - plain.agree
    assert flipped.false_passes + flipped.false_fails == plain.agree


def test_a_change_with_no_rate_on_either_side_is_pending() -> None:
    assert compare(None, 0.9).status == "pending"
    assert compare(0.9, None).status == "pending"
    assert compare(None, None).status == "pending"
    assert compare(None, None).passed is True


def test_a_tie_holds_and_an_improvement_holds() -> None:
    assert compare(0.75, 0.75).status == "held"
    assert compare(0.75, 0.83).status == "held"
    assert compare(0.75, 0.83).passed is True


def test_a_lower_rate_is_a_drop_and_fails() -> None:
    change = compare(0.83, 0.75)
    assert change.status == "dropped"
    assert change.passed is False
    assert (change.before, change.after) == (0.83, 0.75)


@given(st.floats(min_value=0, max_value=1), st.floats(min_value=0, max_value=1))
def test_a_change_passes_exactly_when_the_new_rate_is_not_lower(
    before: float, after: float
) -> None:
    change = compare(before, after)
    assert change.passed == (after + 1e-9 >= before)
    assert compare(after, after).status == "held"
