import random
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from synapse.budget.core import rules
from synapse.budget.core.rules import Balance, Knobs

KNOBS = Knobs(output_cap_tokens=2048, reservation_seconds=900, chars_per_token=3)


def test_month_is_the_utc_calendar_month() -> None:
    assert rules.month_start(datetime(2026, 12, 31, 23, 59, tzinfo=UTC)) == date(2026, 12, 1)
    assert rules.next_reset(date(2026, 12, 1)) == date(2027, 1, 1)
    assert rules.next_reset(date(2026, 2, 1)) == date(2026, 3, 1)
    assert rules.next_reset(date(2026, 1, 1)) == date(2026, 2, 1)


def test_roll_zeroes_spend_in_a_new_month_but_keeps_open_holds() -> None:
    old = Balance(date(2026, 11, 1), settled=300, reserved=50)
    assert rules.roll(old, date(2026, 12, 1)) == Balance(date(2026, 12, 1), 0, 50)
    assert rules.roll(old, date(2026, 11, 1)) is old


def test_estimate_holds_expected_output_not_the_ceiling() -> None:
    # 300 chars -> 100 input tokens at $3/M; 500 expected output tokens at $15/M.
    small = rules.estimate(
        input_chars=300,
        expected_output_tokens=500,
        input_per_mtok=3_000_000,
        output_per_mtok=15_000_000,
        knobs=KNOBS,
    )
    assert small == 300 + 7_500
    ceiling = rules.estimate(
        input_chars=300,
        expected_output_tokens=8_000,
        input_per_mtok=3_000_000,
        output_per_mtok=15_000_000,
        knobs=KNOBS,
    )
    assert ceiling == 300 + 2048 * 15  # capped at 2048 output tokens


def test_estimate_rounds_up_and_a_free_model_costs_nothing() -> None:
    assert (
        rules.estimate(
            input_chars=1,
            expected_output_tokens=1,
            input_per_mtok=1,
            output_per_mtok=1,
            knobs=KNOBS,
        )
        == 1
    )
    assert (
        rules.estimate(
            input_chars=900,
            expected_output_tokens=900,
            input_per_mtok=0,
            output_per_mtok=0,
            knobs=KNOBS,
        )
        == 0
    )


def test_decide_allows_exactly_what_is_left() -> None:
    balance = Balance(date(2026, 12, 1), settled=400, reserved=50)
    assert rules.decide(balance, 500, 50).allowed
    assert not rules.decide(balance, 500, 51).allowed
    assert rules.decide(Balance(date(2026, 12, 1), 600, 0), 500, 0).remaining == 0


def test_settle_replaces_the_estimate_with_the_actual_cost() -> None:
    held = rules.after_reserve(Balance(date(2026, 12, 1), 100, 0), 80)
    assert rules.after_settle(held, reserved=80, actual=65, still_held=True) == Balance(
        date(2026, 12, 1), 165, 0
    )


def test_settle_after_the_sweeper_released_only_adds_the_spend() -> None:
    after_release = rules.after_release(Balance(date(2026, 12, 1), 100, 80), reserved=80)
    assert rules.after_settle(after_release, reserved=80, actual=65, still_held=False) == Balance(
        date(2026, 12, 1), 165, 0
    )


def test_release_never_goes_below_zero() -> None:
    assert rules.after_release(Balance(date(2026, 12, 1), 0, 10), reserved=80).reserved == 0


def test_a_reservation_expires_after_its_lifetime() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    assert rules.expires_at(now, KNOBS) - now == timedelta(seconds=KNOBS.reservation_seconds)


@pytest.mark.parametrize("seed", range(20))
def test_reserved_plus_settled_never_passes_the_limit_when_costs_match_estimates(
    seed: int,
) -> None:
    rng = random.Random(seed)  # noqa: S311 - a seeded test sequence
    limit = 1_000
    balance = Balance(date(2026, 12, 1), 0, 0)
    open_holds: list[int] = []
    for _ in range(200):
        action = rng.choice(("reserve", "settle", "release"))
        if action == "reserve":
            amount = rng.randint(0, 300)
            if rules.decide(balance, limit, amount).allowed:
                balance = rules.after_reserve(balance, amount)
                open_holds.append(amount)
        elif open_holds:
            held = open_holds.pop(rng.randrange(len(open_holds)))
            if action == "settle":
                balance = rules.after_settle(
                    balance, reserved=held, actual=rng.randint(0, held), still_held=True
                )
            else:
                balance = rules.after_release(balance, reserved=held)
        assert balance.used <= limit
        assert balance.reserved == sum(open_holds)


def test_the_breaker_opens_at_the_limit_and_counts_holds() -> None:
    assert not rules.breaker_open(settled=5, reserved=4, limit=10)
    assert rules.breaker_open(settled=5, reserved=5, limit=10)  # reaching it opens it
    assert rules.breaker_open(settled=11, reserved=0, limit=10)
    assert rules.breaker_open(settled=0, reserved=10, limit=10)  # a hold counts


def test_the_utc_day_boundary() -> None:
    late = datetime(2026, 12, 3, 23, 59, 59, tzinfo=UTC)
    assert rules.day_start(late) == date(2026, 12, 3)
    assert rules.next_day(rules.day_start(late)) == datetime(2026, 12, 4, tzinfo=UTC)
    assert rules.day_start(late + timedelta(seconds=1)) == date(2026, 12, 4)
    # A time in another zone is read as its UTC day.
    plus_five = timezone(timedelta(hours=5))
    assert rules.day_start(datetime(2026, 12, 4, 3, 0, tzinfo=plus_five)) == date(2026, 12, 3)
    assert rules.next_day(date(2026, 12, 31)) == datetime(2027, 1, 1, tzinfo=UTC)
    assert rules.next_day(date(2028, 2, 28)) == datetime(2028, 2, 29, tzinfo=UTC)


@pytest.mark.parametrize(
    ("used", "soft_cap", "expected"),
    [
        (0, None, False),  # no soft cap: never reduced
        (10**12, None, False),
        (299_999, 300_000, False),
        (300_000, 300_000, True),  # reaching the cap enters reduced mode
        (400_000, 300_000, True),
    ],
)
def test_reduced_mode_starts_at_the_soft_cap(
    used: int, soft_cap: int | None, expected: bool
) -> None:
    assert rules.past_soft_cap(used=used, soft_cap=soft_cap) is expected
