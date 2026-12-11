"""The weak-prerequisite check and the path order of the candidates (pure, no database)."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from synapse.learning.core import refresh
from synapse.learning.core.knowledge import KnowledgeState
from synapse.learning.core.scheduling import Card

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
THRESHOLD = 500_000  # 0.5 of the full mastery scale
A = UUID("00000000-0000-4000-8000-00000000000a")
B = UUID("00000000-0000-4000-8000-00000000000b")
C = UUID("00000000-0000-4000-8000-00000000000c")
D = UUID("00000000-0000-4000-8000-00000000000d")


def fading_card() -> Card:
    """A card reviewed 30 days ago with stability 5 days and due 25 days ago: well below 0.9."""
    last = NOW - timedelta(days=30)
    return Card(5.0, 5.0, last + timedelta(days=5), last, last - timedelta(days=1))


def fresh_card() -> Card:
    """A card reviewed a day ago and due in four days: still well above 0.9."""
    last = NOW - timedelta(days=1)
    return Card(5.0, 5.0, last + timedelta(days=5), last, last - timedelta(days=1))


def test_a_fading_learned_prerequisite_is_weak() -> None:
    ks = KnowledgeState(mastery=900_000, applied=True, once_learned=True, card=fading_card())
    assert refresh.is_weak(ks, NOW, THRESHOLD)


def test_a_learned_prerequisite_that_is_still_fresh_is_not_weak() -> None:
    ks = KnowledgeState(mastery=900_000, applied=True, once_learned=True, card=fresh_card())
    assert not refresh.is_weak(ks, NOW, THRESHOLD)


def test_a_learned_once_prerequisite_below_the_mastery_threshold_is_weak() -> None:
    # Learning now (mastery 0.4, above the Unknown floor) after being Learned once, no card.
    ks = KnowledgeState(mastery=400_000, once_learned=True)
    assert refresh.is_weak(ks, NOW, THRESHOLD)


def test_a_prerequisite_never_learned_is_not_weak_even_when_low() -> None:
    assert not refresh.is_weak(KnowledgeState(mastery=400_000), NOW, THRESHOLD)
    assert not refresh.is_weak(KnowledgeState(mastery=100_000), NOW, THRESHOLD)


def test_a_cleared_prerequisite_is_not_weak() -> None:
    ks = KnowledgeState(mastery=900_000, once_learned=True, cleared=True, card=fading_card())
    assert not refresh.is_weak(ks, NOW, THRESHOLD)


def test_the_threshold_is_strict() -> None:
    at = KnowledgeState(mastery=THRESHOLD, once_learned=True)
    below = KnowledgeState(mastery=THRESHOLD - 1, once_learned=True)
    assert not refresh.is_weak(at, NOW, THRESHOLD)
    assert refresh.is_weak(below, NOW, THRESHOLD)


def test_depths_count_the_prerequisite_steps_below_each_concept() -> None:
    # B needs A; C needs B; D needs nothing.
    prerequisites = {B: {A}, C: {B}}
    depths = refresh.path_depths([A, B, C, D], prerequisites)
    assert depths == {A: 0, B: 1, C: 2, D: 0}


def test_the_earliest_candidate_on_the_path_comes_first() -> None:
    # Both are direct prerequisites of C, and B needs A: A comes earlier on the path.
    prerequisites = {C: {A, B}, B: {A}}
    assert refresh.earliest_first([B, A], prerequisites) == [A, B]


def test_unrelated_candidates_are_ordered_by_id_and_duplicates_are_dropped() -> None:
    prerequisites = {C: {A, B}}
    assert refresh.earliest_first([B, A, B], prerequisites) == sorted([A, B], key=str)


def test_a_cyclic_input_terminates_and_keeps_every_candidate() -> None:
    prerequisites = {A: {B}, B: {A}}
    ordered = refresh.earliest_first([A, B], prerequisites)
    assert sorted(ordered, key=str) == sorted([A, B], key=str)
