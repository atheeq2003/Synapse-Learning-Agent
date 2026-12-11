"""The practice streak rules: local days in a zone, and the consecutive count with its time-zone
edges. Pure: the times and days are fixed values."""

from datetime import UTC, date, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from synapse.learning.core import streak

TODAY = date(2026, 12, 11)


def days_back(*offsets: int) -> set[date]:
    return {TODAY - timedelta(days=n) for n in offsets}


# Local days in a zone


def test_a_late_utc_evening_is_the_next_day_in_auckland() -> None:
    # 23:30 UTC on 31 Dec is 12:30 on 1 Jan in Auckland (UTC+13 in summer).
    assert streak.local_day(datetime(2026, 12, 31, 23, 30, tzinfo=UTC), "Pacific/Auckland") == date(
        2027, 1, 1
    )


def test_the_same_instant_is_still_the_previous_day_in_los_angeles() -> None:
    assert streak.local_day(
        datetime(2026, 12, 31, 23, 30, tzinfo=UTC), "America/Los_Angeles"
    ) == date(2026, 12, 31)


def test_a_half_hour_zone_moves_the_day_at_its_own_midnight() -> None:
    # 18:45 UTC is 00:15 on the next day in Kolkata (UTC+5:30).
    assert streak.local_day(datetime(2026, 12, 10, 18, 45, tzinfo=UTC), "Asia/Kolkata") == date(
        2026, 12, 11
    )


def test_an_unknown_zone_reads_as_utc() -> None:
    assert streak.local_day(datetime(2026, 12, 10, 18, 45, tzinfo=UTC), "Nowhere/City") == date(
        2026, 12, 10
    )


# The consecutive count


def test_no_practice_is_a_streak_of_zero() -> None:
    assert streak.count(set(), TODAY) == 0


def test_practice_today_counts_today_and_the_days_before() -> None:
    assert streak.count(days_back(0, 1, 2), TODAY) == 3


def test_before_today_has_practice_the_streak_runs_from_yesterday() -> None:
    # Today is not over yet, so a missing today does not reset the count.
    assert streak.count(days_back(1, 2), TODAY) == 2


def test_a_full_day_with_no_practice_resets_the_streak() -> None:
    # Practised today and three days ago, nothing yesterday: only today counts.
    assert streak.count(days_back(0, 3), TODAY) == 1


def test_a_gap_before_today_only_counts_back_to_the_gap() -> None:
    assert streak.count(days_back(1, 2, 4, 5, 6), TODAY) == 2


def test_only_the_day_before_yesterday_is_a_streak_of_zero_without_yesterday() -> None:
    assert streak.count(days_back(2), TODAY) == 0


def test_days_after_today_do_not_extend_the_count() -> None:
    assert streak.count(days_back(-1, -2), TODAY) == 0


def test_a_long_run_is_counted_in_full() -> None:
    assert streak.count(days_back(*range(400)), TODAY) == 400


def test_the_kinds_that_count_are_the_learners_own_answers() -> None:
    kinds = streak.PRACTICE_KINDS
    assert kinds == {"check_answer", "probe_answer", "review", "explain_back"}
    assert "self_report" not in kinds
    assert "inferred_pass" not in kinds


def test_an_answer_just_before_local_midnight_counts_on_its_own_local_day() -> None:
    # 23:50 local on 10 Dec in Auckland is 10:50 UTC on 10 Dec; 00:10 local on 11 Dec is 11:10 UTC
    # on 10 Dec. Both fall on different local days, so both count toward the streak.
    zone = "Pacific/Auckland"
    late = streak.local_day(datetime(2026, 12, 10, 10, 50, tzinfo=UTC), zone)
    early = streak.local_day(datetime(2026, 12, 10, 11, 10, tzinfo=UTC), zone)
    assert late == date(2026, 12, 10)
    assert early == date(2026, 12, 11)
    assert streak.count({late, early}, early) == 2


@given(
    offsets=st.sets(st.integers(min_value=0, max_value=60), max_size=61),
)
def test_the_count_never_exceeds_the_days_and_is_a_run_from_today(offsets: set[int]) -> None:
    days = days_back(*offsets)
    total = streak.count(days, TODAY)
    assert 0 <= total <= len(days)
    # Every day in the run is practised; the day after the run is not.
    start = TODAY if TODAY in days else TODAY - timedelta(days=1)
    run = {start - timedelta(days=i) for i in range(total)}
    assert run <= days
    assert (start - timedelta(days=total)) not in days


@given(extra=st.integers(min_value=0, max_value=30))
def test_a_run_of_consecutive_days_counts_all_of_them(extra: int) -> None:
    days = days_back(*range(extra + 1))
    assert streak.count(days, TODAY) == extra + 1
