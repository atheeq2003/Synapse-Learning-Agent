"""Review cards, scheduled with FSRS. Pure: the review time is always passed in.

Fuzzing is off, so the same input gives the same dates. There are no short learning steps: a
new card is first due days later, never the same day.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

import fsrs

_SCHEDULER = fsrs.Scheduler(learning_steps=(), relearning_steps=(), enable_fuzzing=False)


@dataclass(frozen=True, slots=True)
class Card:
    """What is stored of one learner's card for one concept."""

    stability_days: float
    difficulty: float
    due_at: datetime
    last_review: datetime


def first_card(at: datetime) -> Card:
    """The card of a concept whose reviews start at `at`, as if it was recalled well then."""
    at = at.astimezone(UTC)
    # The id and due date are given so the library reads no clock; neither is stored.
    blank = fsrs.Card(card_id=1, due=at)
    card, _ = _SCHEDULER.review_card(blank, fsrs.Rating.Good, at)
    if card.stability is None or card.difficulty is None:  # pragma: no cover - set by a review
        raise RuntimeError("a reviewed card has a stability and a difficulty")
    return Card(card.stability, card.difficulty, card.due, at)
