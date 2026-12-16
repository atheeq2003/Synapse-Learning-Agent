"""The 2% reconciliation of traced cost against settled spend: the boundary, the rounding floor,
missing users and the worst ratio."""

from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from synapse.budget.core.reconcile import (
    ROUNDING_FLOOR_MUSD,
    TOLERANCE,
    allowed_difference,
    matches,
    reconcile,
)


def test_two_percent_above_and_below_is_the_boundary() -> None:
    assert matches(1_000_000, 1_020_000)
    assert matches(1_000_000, 980_000)
    assert not matches(1_000_000, 1_020_001)
    assert not matches(1_000_000, 979_999)


def test_a_small_account_is_judged_within_the_rounding_floor() -> None:
    # 2% of 100 micro-USD is 2, but the traced side rounds to whole micro-USD per call, so the
    # floor of 10 micro-USD applies.
    assert allowed_difference(100) == Fraction(ROUNDING_FLOOR_MUSD)
    assert matches(100, 90)
    assert matches(100, 110)
    assert not matches(100, 111)


def test_no_spend_matches_only_a_trace_within_the_floor() -> None:
    assert matches(0, 0)
    assert matches(0, ROUNDING_FLOOR_MUSD)
    assert not matches(0, ROUNDING_FLOOR_MUSD + 1)


def test_negative_amounts_are_refused() -> None:
    with pytest.raises(ValueError):
        matches(-1, 0)
    with pytest.raises(ValueError):
        matches(0, -1)


def test_the_tolerance_is_two_percent() -> None:
    assert Fraction(2, 100) == TOLERANCE


@given(
    settled=st.integers(min_value=0, max_value=10**9),
    difference=st.integers(min_value=-(3 * 10**7), max_value=3 * 10**7),
)
def test_a_difference_matches_exactly_when_it_is_within_the_allowance(
    settled: int, difference: int
) -> None:
    traced = max(settled + difference, 0)
    actual = traced - settled
    assert matches(settled, traced) == (abs(actual) <= allowed_difference(settled))


def test_reconcile_names_only_the_users_outside_the_tolerance_sorted() -> None:
    settled = {"b-ref": 1_000_000, "a-ref": 500_000, "c-ref": 200}
    traced = {"b-ref": 1_500_000, "a-ref": 505_000, "c-ref": 200}
    result = reconcile(settled, traced)
    assert result.users == 3
    assert result.mismatched == ("b-ref",)
    assert not result.ok


def test_a_user_missing_on_one_side_counts_as_zero() -> None:
    result = reconcile({"a": 1_000}, {"b": 1_000})
    assert result.users == 2
    assert result.mismatched == ("a", "b")


def test_the_worst_ratio_ignores_users_without_settled_spend() -> None:
    result = reconcile({"a": 1_000_000, "z": 0}, {"a": 1_100_000, "z": 500})
    assert result.worst_ratio == pytest.approx(0.1)


def test_an_empty_report_is_ok_with_no_users() -> None:
    result = reconcile({}, {})
    assert result.ok
    assert result.users == 0
    assert result.worst_ratio == 0.0
