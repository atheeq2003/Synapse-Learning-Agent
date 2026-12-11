"""The relate anchor rules: who is eligible, the threshold, the Learned count and the choice."""

from uuid import NAMESPACE_URL, UUID, uuid5

import pytest

from synapse.tutor.core.relate import Candidate, choose, eligible

MESSAGE = UUID("00000000-0000-4000-8000-000000000001")


def cand(
    name: str,
    *,
    similarity: float = 0.9,
    state: str = "learned",
    proven: bool = True,
    message_id: UUID | None = MESSAGE,
    concept_id: UUID | None = None,
) -> Candidate:
    return Candidate(
        concept_id=concept_id or uuid5(NAMESPACE_URL, name),
        name=name,
        similarity=similarity,
        state=state,
        proven=proven,
        message_id=message_id,
    )


@pytest.mark.parametrize("state", ["learned", "fading"])
def test_learned_or_fading_with_own_pass_and_reply_is_eligible(state: str) -> None:
    assert eligible(cand("Limits", state=state))


@pytest.mark.parametrize("state", ["unknown", "learning"])
def test_other_states_are_never_eligible(state: str) -> None:
    assert not eligible(cand("Limits", state=state))


def test_a_concept_known_only_from_a_probe_or_inference_is_not_eligible() -> None:
    assert not eligible(cand("Limits", proven=False))


def test_a_concept_without_a_finished_tutor_reply_is_not_eligible() -> None:
    assert not eligible(cand("Limits", message_id=None))


def test_the_most_similar_eligible_candidate_is_chosen() -> None:
    anchor = choose(
        [cand("Slope", similarity=0.8), cand("Derivative", similarity=0.95), cand("Area")],
        threshold=0.7,
        min_learned=3,
        learned_count=3,
    )
    assert anchor is not None
    assert (anchor.name, anchor.similarity, anchor.message_id) == ("Derivative", 0.95, MESSAGE)


def test_an_ineligible_candidate_never_wins_even_when_most_similar() -> None:
    anchor = choose(
        [cand("Closest", similarity=0.99, proven=False), cand("Second", similarity=0.8)],
        threshold=0.7,
        min_learned=3,
        learned_count=3,
    )
    assert anchor is not None and anchor.name == "Second"


def test_the_threshold_is_inclusive() -> None:
    at = choose([cand("Edge", similarity=0.7)], threshold=0.7, min_learned=3, learned_count=3)
    just_below = choose(
        [cand("Edge", similarity=0.6999)], threshold=0.7, min_learned=3, learned_count=3
    )
    assert at is not None and just_below is None


def test_no_candidate_at_the_threshold_gives_no_anchor() -> None:
    assert (
        choose([cand("Far", similarity=0.4)], threshold=0.7, min_learned=3, learned_count=5) is None
    )


def test_fewer_than_the_minimum_learned_gives_no_anchor_even_with_a_perfect_match() -> None:
    perfect = [cand("Same", similarity=1.0)]
    assert choose(perfect, threshold=0.7, min_learned=3, learned_count=2) is None
    assert choose(perfect, threshold=0.7, min_learned=3, learned_count=0) is None


def test_exactly_the_minimum_learned_is_enough() -> None:
    assert (
        choose([cand("Same", similarity=1.0)], threshold=0.7, min_learned=3, learned_count=3)
        is not None
    )


def test_no_candidates_gives_no_anchor() -> None:
    assert choose([], threshold=0.7, min_learned=3, learned_count=10) is None


def test_ties_are_broken_by_name_then_id_whatever_the_order() -> None:
    low = cand("beta", similarity=0.9, concept_id=UUID(int=1))
    high = cand("Alpha", similarity=0.9, concept_id=UUID(int=2))
    forward = choose([low, high], threshold=0.7, min_learned=3, learned_count=3)
    backward = choose([high, low], threshold=0.7, min_learned=3, learned_count=3)
    assert forward == backward
    assert forward is not None and forward.name == "Alpha"


def test_a_threshold_outside_zero_to_one_is_refused() -> None:
    with pytest.raises(ValueError):
        choose([], threshold=1.5, min_learned=3, learned_count=3)
