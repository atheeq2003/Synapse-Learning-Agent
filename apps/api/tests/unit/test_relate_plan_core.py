"""The relate planner's routing rules: every edge of the graph is one of these pure functions."""

from uuid import UUID, uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from synapse.tutor.core import relate as core

A, B, C = uuid4(), uuid4(), uuid4()
SCORE = st.floats(min_value=0.0, max_value=1.0, allow_nan=False)


def cand(concept_id: UUID, name: str = "Anchor") -> core.Candidate:
    return core.Candidate(
        concept_id=concept_id,
        name=name,
        similarity=0.9,
        state="learned",
        proven=True,
        message_id=uuid4(),
    )


@pytest.mark.parametrize(
    ("offered", "expected"),
    [([], "plain"), ([cand(A)], "choose")],
)
def test_candidates_route_to_choose_only_when_there_are_some(
    offered: list[core.Candidate], expected: str
) -> None:
    assert core.after_candidates(offered) == expected


def test_a_pick_counts_only_when_it_was_offered() -> None:
    assert core.picked(A, [A, B])
    assert not core.picked(C, [A, B])
    assert not core.picked(None, [A, B])
    assert not core.picked(A, [])


@given(chosen=st.uuids(), offered=st.lists(st.uuids(), max_size=6))
def test_code_never_accepts_an_id_outside_the_offer(chosen: UUID, offered: list[UUID]) -> None:
    assert core.picked(chosen, offered) == (chosen in offered)


def test_choose_routes_to_bridge_or_plain() -> None:
    assert core.after_choose(True) == "bridge"
    assert core.after_choose(False) == "plain"


def test_bridge_routes_to_judge_or_plain() -> None:
    assert core.after_bridge(True) == "judge"
    assert core.after_bridge(False) == "plain"


def test_judge_that_could_not_be_called_ends_plain() -> None:
    assert core.after_judge(True) == "decide"
    assert core.after_judge(False) == "plain"


def test_every_rubric_line_must_reach_the_threshold() -> None:
    assert core.passes(core.Rubric(0.7, 0.9, 0.8), 0.7)
    assert not core.passes(core.Rubric(0.7, 0.9, 0.69), 0.7)
    assert not core.passes(core.Rubric(0.2, 1.0, 1.0), 0.7)


def test_a_missing_rubric_never_passes() -> None:
    assert not core.passes(None, 0.0)


def test_the_judge_threshold_must_be_a_fraction() -> None:
    with pytest.raises(ValueError):
        core.passes(core.Rubric(1.0, 1.0, 1.0), 1.5)


def test_a_failed_candidate_leaves_the_pool() -> None:
    assert core.without([A, B, C], B) == [A, C]
    assert core.without([A], B) == [A]


def test_a_passed_bridge_is_related() -> None:
    assert core.after_decide(passed=True, failures=0, max_retries=2, pool_size=0) == "relate"


@pytest.mark.parametrize(
    ("failures", "pool", "expected"),
    [
        (1, 2, "choose"),  # first failure, candidates left: retry
        (2, 1, "choose"),  # second failure: the second retry
        (3, 5, "plain"),  # third failure: no retries left
        (1, 0, "plain"),  # nothing left to try
    ],
)
def test_a_failed_judge_retries_at_most_twice_while_candidates_are_left(
    failures: int, pool: int, expected: str
) -> None:
    got = core.after_decide(passed=False, failures=failures, max_retries=2, pool_size=pool)
    assert got == expected


@given(
    passed=st.booleans(),
    failures=st.integers(min_value=0, max_value=6),
    pool_size=st.integers(min_value=0, max_value=6),
)
def test_only_a_pass_relates_and_a_plan_never_retries_past_the_limit(
    passed: bool, failures: int, pool_size: int
) -> None:
    step = core.after_decide(passed=passed, failures=failures, max_retries=2, pool_size=pool_size)
    assert (step == "relate") == passed
    if step == "choose":
        assert failures <= 2 and pool_size > 0


def test_the_gate_needs_a_gateway_and_spare_budget() -> None:
    assert core.may_call_model(llm_configured=True, capacity_available=True)
    assert not core.may_call_model(llm_configured=True, capacity_available=False)
    assert not core.may_call_model(llm_configured=False, capacity_available=True)


@given(rubric=st.builds(core.Rubric, SCORE, SCORE, SCORE), threshold=SCORE)
def test_a_rubric_passes_exactly_when_its_lowest_line_reaches_the_threshold(
    rubric: core.Rubric, threshold: float
) -> None:
    lowest = min(rubric.correct, rubric.relevant, rubric.uses_anchor)
    assert core.passes(rubric, threshold) == (lowest >= threshold)


def test_offer_lists_every_eligible_candidate_most_similar_first() -> None:
    near = core.Candidate(A, "Slope", 0.95, "learned", True, uuid4())
    less = core.Candidate(B, "Derivative", 0.8, "fading", True, uuid4())
    offered = core.offer([less, near], threshold=0.5, min_learned=3, learned_count=3)
    assert [c.concept_id for c in offered] == [A, B]


def test_offer_breaks_a_tie_by_name_so_the_order_never_depends_on_input() -> None:
    slope = core.Candidate(A, "Slope", 0.9, "learned", True, uuid4())
    derivative = core.Candidate(B, "Derivative", 0.9, "learned", True, uuid4())
    offered = core.offer([slope, derivative], threshold=0.5, min_learned=0, learned_count=0)
    assert [c.concept_id for c in offered] == [B, A]


def test_offer_is_empty_below_the_learned_minimum() -> None:
    assert core.offer([cand(A)], threshold=0.5, min_learned=3, learned_count=2) == []


def test_an_anchor_needs_the_reply_it_was_learned_in() -> None:
    no_reply = core.Candidate(A, "Slope", 0.9, "learned", True, None)
    with pytest.raises(ValueError):
        core.anchor_of(no_reply)
