"""The pure rules of a verification."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from synapse.learning.core import verification

NOW = datetime(2026, 12, 4, tzinfo=UTC)
A, B, C = UUID(int=1), UUID(int=2), UUID(int=3)


def test_two_distinct_questions_make_a_verification_ready() -> None:
    assert not verification.ready([])
    assert not verification.ready([A])
    assert not verification.ready([A, A])
    assert verification.ready([A, B])


def test_it_is_complete_only_when_both_asked_questions_are_answered() -> None:
    assert not verification.is_complete([A, B], [A])
    assert not verification.is_complete([A, B], [A, C])
    assert verification.is_complete([A, B], [B, A, C])
    assert not verification.is_complete([], [])


def test_idle_limit() -> None:
    assert not verification.is_idle(NOW - timedelta(minutes=29), NOW)
    assert verification.is_idle(NOW - timedelta(minutes=30), NOW)


def test_chip_words() -> None:
    assert verification.chip("preparing") == "Preparing questions"
    assert verification.chip("verifying") == "Verifying"
    assert verification.chip("done") is None
    assert verification.chip("dropped") is None


def test_the_seed_is_fixed_by_the_id() -> None:
    assert verification.seed_for(A) == verification.seed_for(A)
    assert 0 <= verification.seed_for(UUID(int=2**127)) < 2**31
