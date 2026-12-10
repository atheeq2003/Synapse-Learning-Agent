from hypothesis import given
from hypothesis import strategies as st

from synapse.graph.core.progress import StateCounts, count_states


def test_only_learned_counts_as_learned() -> None:
    assert count_states(["learned", "unknown", "learned"]) == StateCounts(2, 0, 0, 1)
    assert count_states(["known"]) == StateCounts(0, 0, 0, 1)


def test_every_state_has_its_own_count() -> None:
    counts = count_states(["learned", "fading", "learning", "unknown"])
    assert counts == StateCounts(1, 1, 1, 1)
    assert counts.total == 4


def test_an_unknown_word_counts_as_unknown() -> None:
    assert count_states(["mastered", ""]) == StateCounts(0, 0, 0, 2)


def test_no_concepts_count_zero() -> None:
    assert count_states([]) == StateCounts(0, 0, 0, 0)


@given(st.lists(st.sampled_from(["unknown", "learned", "fading", "learning", "x"])))
def test_counts_add_up_to_the_concepts_given(states: list[str]) -> None:
    assert count_states(states).total == len(states)
