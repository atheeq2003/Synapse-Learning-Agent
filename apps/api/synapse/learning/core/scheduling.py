"""Review cards, scheduled with FSRS. Pure: the review time is always passed in.

Fuzzing is off, so the same input gives the same dates. There are no short learning steps: a
new card is first due days later, never the same day. A pass is rated Good and a fail Again; an
Again on a card that was reviewed is an FSRS lapse (the stability falls and the card is due the
next day).

Every card is stored with the time it started, so a replay can fold the reviews onto the same
card that the live writes made.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

import fsrs

_SCHEDULER = fsrs.Scheduler(learning_steps=(), relearning_steps=(), enable_fuzzing=False)


@dataclass(frozen=True, slots=True)
class Card:
    """What is stored of one learner's card for one concept. `started_at` is when the card was
    first made; `last_review` equals it until the first review."""

    stability_days: float
    difficulty: float
    due_at: datetime
    last_review: datetime
    started_at: datetime

    def __post_init__(self) -> None:
        if self.stability_days <= 0:
            raise ValueError("a card's stability is above zero")
        if not self.started_at <= self.last_review <= self.due_at:
            raise ValueError("a card starts before its last review and is due after it")


def _library_card(card: Card) -> fsrs.Card:
    """The library's card for a stored one. The id is fixed, and the state is Review: a card that
    is stored has been reviewed (or graduated from its first review)."""
    return fsrs.Card(
        card_id=1,
        state=fsrs.State.Review,
        stability=card.stability_days,
        difficulty=card.difficulty,
        due=card.due_at,
        last_review=card.last_review,
    )


def _stored(card: fsrs.Card, started_at: datetime) -> Card:
    if card.stability is None or card.difficulty is None or card.last_review is None:
        raise RuntimeError("a reviewed card has a stability, a difficulty and a last review")
    return Card(card.stability, card.difficulty, card.due, card.last_review, started_at)


def first_card(at: datetime) -> Card:
    """The card of a concept that is Learned at `at`, as if it was recalled well then."""
    at = at.astimezone(UTC)
    # The id and due date are given so the library reads no clock; neither is stored.
    blank = fsrs.Card(card_id=1, due=at)
    card, _ = _SCHEDULER.review_card(blank, fsrs.Rating.Good, at)
    return _stored(card, at)


def review(card: Card, passed: bool, at: datetime) -> Card:
    """The card after a review at `at`: Good on a pass, Again on a fail (an FSRS lapse). A review
    earlier than the card's last review is refused: a replay folds reviews in time order."""
    at = at.astimezone(UTC)
    if at < card.last_review:
        raise ValueError("a review is not before the card's last review")
    rating = fsrs.Rating.Good if passed else fsrs.Rating.Again
    updated, _ = _SCHEDULER.review_card(_library_card(card), rating, at)
    return _stored(updated, card.started_at)


def retrievability(card: Card, at: datetime) -> float:
    """The library's forgetting curve for the card at `at` (0 to 1; 0.9 when the card is due)."""
    return float(_SCHEDULER.get_card_retrievability(_library_card(card), at.astimezone(UTC)))
