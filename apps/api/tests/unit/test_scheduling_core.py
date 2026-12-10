"""A new review card starts at the time given and is first due days later."""

from datetime import UTC, datetime, timedelta, timezone

from synapse.learning.core.scheduling import first_card

AT = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def test_a_first_card_starts_at_the_time_given_and_is_not_due_that_day() -> None:
    card = first_card(AT)
    assert card.last_review == AT
    assert card.due_at - AT >= timedelta(days=1)
    assert card.stability_days > 0
    assert 1 <= card.difficulty <= 10


def test_the_same_time_always_gives_the_same_card() -> None:
    assert first_card(AT) == first_card(AT)


def test_a_time_in_another_zone_is_the_same_instant() -> None:
    elsewhere = AT.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert first_card(elsewhere) == first_card(AT)
