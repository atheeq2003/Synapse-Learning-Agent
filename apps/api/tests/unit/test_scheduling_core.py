"""A new review card starts at the time given and is first due days later."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from synapse.learning.core.scheduling import Card, first_card, retrievability, review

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


# --- Reviews: the FSRS step with fixed times ---------------------------------------------------

DAY = timedelta(days=1)


def test_a_card_records_when_it_started_and_is_first_due_after_that() -> None:
    card = first_card(AT)
    assert card.started_at == AT
    assert card.due_at > card.last_review


def test_a_pass_on_a_card_lengthens_its_stability_and_pushes_it_out() -> None:
    card = first_card(AT)
    later = card.due_at
    passed = review(card, True, later)
    assert passed.stability_days > card.stability_days
    assert passed.last_review == later
    assert passed.due_at - later > card.due_at - AT
    assert passed.started_at == AT


def test_a_fail_is_an_fsrs_lapse_that_shortens_the_card() -> None:
    card = first_card(AT)
    later = card.due_at
    lapsed = review(card, False, later)
    assert lapsed.stability_days < card.stability_days
    assert lapsed.difficulty > card.difficulty
    assert lapsed.due_at == later + DAY
    assert lapsed.started_at == AT


def test_the_same_reviews_always_give_the_same_card() -> None:
    card = first_card(AT)
    first = review(review(card, True, AT + 3 * DAY), False, AT + 9 * DAY)
    second = review(review(card, True, AT + 3 * DAY), False, AT + 9 * DAY)
    assert first == second


def test_a_review_before_the_last_one_is_refused() -> None:
    card = first_card(AT)
    with pytest.raises(ValueError):
        review(card, True, AT - DAY)


def test_retrievability_falls_as_the_card_ages_and_is_one_when_made_now() -> None:
    card = first_card(AT)
    assert retrievability(card, AT) == pytest.approx(1.0)
    assert retrievability(card, AT + 2 * DAY) > retrievability(card, AT + 20 * DAY)


def test_a_card_must_be_due_after_its_review_and_started_before_it() -> None:
    with pytest.raises(ValueError):
        Card(1.0, 5.0, AT, AT + DAY, AT)
    with pytest.raises(ValueError):
        Card(1.0, 5.0, AT + DAY, AT, AT + DAY)
    with pytest.raises(ValueError):
        Card(0.0, 5.0, AT + DAY, AT, AT)
