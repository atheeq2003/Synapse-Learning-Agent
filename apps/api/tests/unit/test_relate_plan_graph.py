"""The relate planner graph, with scripted steps: every path it can take, the retry limit and
the recursion limit. No database and no model: the steps are fakes."""

import asyncio
from collections.abc import Sequence
from uuid import UUID, uuid4

import pytest

from synapse.platform.llm.errors import LlmOutputInvalid, LlmProviderError
from synapse.tutor.core import relate as core
from synapse.tutor.relate import graph
from synapse.tutor.relate.graph import Called

NAMES = {"Slope": "relate_slope", "Area": "relate_area", "Volume": "relate_volume"}


def cand(name: str, similarity: float = 0.9) -> core.Candidate:
    return core.Candidate(
        concept_id=uuid4(),
        name=name,
        similarity=similarity,
        state="learned",
        proven=True,
        message_id=uuid4(),
    )


class Scripted:
    """Steps that answer from lists: a choice per call (in order), a bridge, and rubrics in order.
    The last answer of each list repeats. Every call is recorded."""

    def __init__(
        self,
        picks: Sequence[UUID | None] = (),
        rubrics: Sequence[core.Rubric | None] = (),
        *,
        fail: type[Exception] | None = None,
    ) -> None:
        self.picks = list(picks)
        self.rubrics = list(rubrics)
        self.fail = fail
        self.calls: list[str] = []

    def _next[T](self, items: list[T]) -> T:
        return items.pop(0) if len(items) > 1 else items[0]

    async def choose(self, concept: str, offered: Sequence[core.Candidate]) -> Called[UUID]:
        self.calls.append("choose")
        if self.fail is not None:
            raise self.fail("fake")
        return Called(self._next(self.picks), "relate_choose@v1", "small-model")

    async def bridge(self, concept: str, anchor: core.Candidate) -> Called[str]:
        self.calls.append("bridge")
        if self.fail is not None:
            raise self.fail("fake")
        return Called(f"Like {anchor.name}, except it adds one step.", "relate_bridge@v1", "big")

    async def judge(
        self, concept: str, anchor: core.Candidate, bridge: str
    ) -> Called[core.Rubric | None]:
        self.calls.append("judge")
        if self.fail is not None:
            raise self.fail("fake")
        return Called(self._next(self.rubrics), "relate_judge@v1", "small-model")


GOOD = core.Rubric(0.9, 0.9, 0.9)
BAD = core.Rubric(0.1, 0.9, 0.9)


def plan(steps: Scripted, candidates: list[core.Candidate], **limits: int) -> graph.Plan:
    async def find() -> list[core.Candidate]:
        return candidates

    options = {"judge_retries": 2, "recursion_limit": 25, **limits}
    return asyncio.run(
        graph.plan(
            steps=steps,
            find=find,
            concept="Derivative",
            judge_threshold=0.7,
            judge_retries=options["judge_retries"],
            recursion_limit=options["recursion_limit"],
        )
    )


def test_a_passed_bridge_becomes_a_relate_plan() -> None:
    slope, area = cand("Slope"), cand("Area", 0.8)
    steps = Scripted(picks=[slope.concept_id], rubrics=[GOOD])

    result = plan(steps, [slope, area])

    assert result.kind == "relate"
    assert result.anchor is not None and result.anchor.concept_id == slope.concept_id
    assert result.bridge == "Like Slope, except it adds one step."
    assert result.model == "big"
    assert result.prompts == {
        "choose": "relate_choose@v1",
        "bridge": "relate_bridge@v1",
        "judge": "relate_judge@v1",
    }
    assert steps.calls == ["choose", "bridge", "judge"]


def test_a_failed_judge_retries_with_the_next_candidate_then_relates() -> None:
    slope, area = cand("Slope"), cand("Area", 0.8)
    steps = Scripted(picks=[slope.concept_id, area.concept_id], rubrics=[BAD, GOOD])

    result = plan(steps, [slope, area])

    assert result.kind == "relate"
    assert result.anchor is not None and result.anchor.concept_id == area.concept_id
    assert steps.calls == ["choose", "bridge", "judge", "choose", "bridge", "judge"]


def test_a_judge_that_keeps_failing_ends_plain_after_two_retries() -> None:
    slope, area, volume = cand("Slope"), cand("Area", 0.8), cand("Volume", 0.75)
    steps = Scripted(picks=[slope.concept_id, area.concept_id, volume.concept_id], rubrics=[BAD])

    result = plan(steps, [slope, area, volume])

    assert (result.kind, result.reason) == ("plain", "judge_rejected")
    assert result.anchor is None and result.bridge is None
    # One attempt, then two retries: three choices, three bridges, three judgements.
    assert steps.calls.count("choose") == 3
    assert steps.calls.count("judge") == 3


def test_no_candidates_ends_plain_without_any_model_call() -> None:
    steps = Scripted(picks=[uuid4()], rubrics=[GOOD])

    result = plan(steps, [])

    assert (result.kind, result.reason) == ("plain", "no_candidates")
    assert steps.calls == []


def test_a_pick_outside_the_offer_is_rejected_by_code() -> None:
    slope = cand("Slope")
    steps = Scripted(picks=[uuid4()], rubrics=[GOOD])

    result = plan(steps, [slope])

    assert (result.kind, result.reason) == ("plain", "pick_rejected")
    assert steps.calls == ["choose"]


def test_a_judge_answer_that_does_not_parse_counts_as_a_failed_judge() -> None:
    slope, area = cand("Slope"), cand("Area", 0.8)
    steps = Scripted(picks=[slope.concept_id, area.concept_id], rubrics=[None, GOOD])

    result = plan(steps, [slope, area])

    assert result.kind == "relate"
    assert result.anchor is not None and result.anchor.concept_id == area.concept_id


def test_a_model_that_cannot_be_called_ends_plain_at_once() -> None:
    slope = cand("Slope")
    steps = Scripted(picks=[slope.concept_id], rubrics=[GOOD], fail=LlmProviderError)

    result = plan(steps, [slope])

    assert (result.kind, result.reason) == ("plain", "model_unavailable")
    assert steps.calls == ["choose"]


def test_a_model_answer_that_does_not_parse_ends_plain_with_its_own_reason() -> None:
    slope = cand("Slope")
    steps = Scripted(picks=[slope.concept_id], rubrics=[GOOD], fail=LlmOutputInvalid)

    result = plan(steps, [slope])

    assert (result.kind, result.reason) == ("plain", "model_output_invalid")
    assert steps.calls == ["choose"]


def test_a_run_past_the_recursion_limit_ends_plain() -> None:
    slope, area, volume = cand("Slope"), cand("Area", 0.8), cand("Volume", 0.75)
    steps = Scripted(picks=[slope.concept_id, area.concept_id, volume.concept_id], rubrics=[BAD])

    result = plan(steps, [slope, area, volume], recursion_limit=6)

    assert (result.kind, result.reason) == ("plain", "recursion_limit")


def test_the_graph_keeps_no_state_between_runs() -> None:
    slope = cand("Slope")
    first = plan(Scripted(picks=[slope.concept_id], rubrics=[GOOD]), [slope])
    second = plan(Scripted(picks=[slope.concept_id], rubrics=[BAD]), [slope])
    assert first.kind == "relate"
    assert (second.kind, second.reason) == ("plain", "judge_rejected")


@pytest.mark.parametrize("name", sorted(NAMES))
def test_a_single_candidate_is_offered_and_chosen_by_code(name: str) -> None:
    only = cand(name)
    result = plan(Scripted(picks=[only.concept_id], rubrics=[GOOD]), [only])
    assert result.anchor is not None and result.anchor.name == name
