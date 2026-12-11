"""The relate planner graph: candidates → choose → bridge → judge → decide.

This is the only module that imports `langgraph` (import-linter). The graph holds no state between
runs and has no checkpointer: `planner.run` calls `plan` inside one background job whose row is the
truth. Nodes do the work and call models only through the `Steps` the caller gives them (the
gateway in production, a fake in tests). Every edge is a pure function in `tutor.core.relate`.
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Final, Literal, Protocol, TypedDict, cast
from uuid import UUID

from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from opentelemetry import trace

from synapse.budget.service import BreakerOpenError, BudgetExceededError
from synapse.platform.llm.errors import LlmError, LlmOutputInvalid
from synapse.tutor.core import relate as core

tracer = trace.get_tracer("synapse.tutor")

# Failures that mean "the model cannot be used now": the plan ends plain and no other call is made.
CANNOT_CALL: Final = (LlmError, BudgetExceededError, BreakerOpenError)

CHOOSE: Final = "relate_choose@v1"
BRIDGE: Final = "relate_bridge@v1"
JUDGE: Final = "relate_judge@v1"


@dataclass(frozen=True, slots=True)
class Called[T]:
    """One model answer: the parsed value, the prompt id and the model that answered. For a judge
    answer that did not parse, `value` is None and the model is None."""

    value: T | None
    prompt_id: str
    model: str | None


class Steps(Protocol):
    async def choose(self, concept: str, offered: Sequence[core.Candidate]) -> Called[UUID]: ...

    async def bridge(self, concept: str, anchor: core.Candidate) -> Called[str]: ...

    async def judge(
        self, concept: str, anchor: core.Candidate, bridge: str
    ) -> Called[core.Rubric | None]: ...


type Find = Callable[[], Awaitable[list[core.Candidate]]]
type CompiledGraph = CompiledStateGraph[PlanState, None, PlanState, PlanState]


class PlanState(TypedDict, total=False):
    concept: str
    offered: list[core.Candidate]  # eligible candidates, best first
    pool: list[UUID]  # the ids still to try
    failures: int  # judge rejections so far
    chosen: UUID | None
    anchor: core.Candidate | None
    bridge: str | None
    judged: bool
    rubric: core.Rubric | None
    passed: bool
    prompts: dict[str, str]
    model: str | None
    reason: str | None


@dataclass(frozen=True, slots=True)
class Plan:
    """What the graph decided. `anchor` is set for a relate plan; otherwise `reason` says why the
    plan is plain."""

    anchor: core.Candidate | None
    bridge: str | None
    prompts: dict[str, str]
    model: str | None
    reason: core.PlainReason | None

    @property
    def kind(self) -> Literal["relate", "plain"]:
        return "relate" if self.anchor is not None else "plain"


def _anchor(state: PlanState) -> core.Candidate:
    """The chosen candidate. The choose node sets it before any node that needs it runs."""
    return cast(core.Candidate, state["anchor"])


def _bridge(state: PlanState) -> str:
    """The drafted bridge. The bridge node sets it before the judge runs."""
    return cast(str, state["bridge"])


def build(*, steps: Steps, find: Find, judge_threshold: float, judge_retries: int) -> CompiledGraph:
    """Compile the planner graph. The thresholds come from config; `find` is the candidates node
    (the relate finder, in code)."""

    async def candidates(state: PlanState) -> dict[str, object]:
        with tracer.start_as_current_span("relate.candidates"):
            offered = await find()
        if not offered:
            return {"offered": [], "pool": [], "failures": 0, "reason": "no_candidates"}
        return {
            "offered": offered,
            "pool": [candidate.concept_id for candidate in offered],
            "failures": 0,
            "reason": None,
        }

    async def choose(state: PlanState) -> dict[str, object]:
        pool = state["pool"]
        offered = [c for c in state["offered"] if c.concept_id in pool]
        with tracer.start_as_current_span("relate.choose"):
            try:
                called = await steps.choose(state["concept"], offered)
            except LlmOutputInvalid:
                return {"chosen": None, "reason": "model_output_invalid"}
            except CANNOT_CALL:
                return {"chosen": None, "reason": "model_unavailable"}
        prompts = {**state.get("prompts", {}), "choose": called.prompt_id}
        if not core.picked(called.value, pool):  # code rejects an id that was not offered
            return {"chosen": None, "prompts": prompts, "reason": "pick_rejected"}
        anchor = next(c for c in offered if c.concept_id == called.value)
        return {"chosen": called.value, "anchor": anchor, "prompts": prompts, "reason": None}

    async def bridge(state: PlanState) -> dict[str, object]:
        with tracer.start_as_current_span("relate.bridge"):
            try:
                called = await steps.bridge(state["concept"], _anchor(state))
            except LlmOutputInvalid:
                return {"bridge": None, "reason": "model_output_invalid"}
            except CANNOT_CALL:
                return {"bridge": None, "reason": "model_unavailable"}
        return {
            "bridge": called.value,
            "model": called.model,
            "prompts": {**state.get("prompts", {}), "bridge": called.prompt_id},
            "reason": None,
        }

    async def judge(state: PlanState) -> dict[str, object]:
        with tracer.start_as_current_span("relate.judge"):
            try:
                called = await steps.judge(state["concept"], _anchor(state), _bridge(state))
            except CANNOT_CALL:
                return {"judged": False, "reason": "model_unavailable"}
        return {
            "judged": True,
            "rubric": called.value,
            "prompts": {**state.get("prompts", {}), "judge": called.prompt_id},
            "reason": None,
        }

    async def decide(state: PlanState) -> dict[str, object]:
        with tracer.start_as_current_span("relate.decide"):
            passed = core.passes(state.get("rubric"), judge_threshold)
            if passed:
                return {"passed": True}
            return {
                "passed": False,
                "failures": state["failures"] + 1,
                "pool": core.without(state["pool"], cast(UUID, state["chosen"])),
                "rubric": None,
            }

    def after_candidates(state: PlanState) -> str:
        return core.after_candidates(state["offered"])

    def after_choose(state: PlanState) -> str:
        return core.after_choose(state.get("chosen") is not None)

    def after_bridge(state: PlanState) -> str:
        return core.after_bridge(state.get("bridge") is not None)

    def after_judge(state: PlanState) -> str:
        return core.after_judge(state.get("judged", False))

    def after_decide(state: PlanState) -> str:
        return core.after_decide(
            passed=state["passed"],
            failures=state["failures"],
            max_retries=judge_retries,
            pool_size=len(state["pool"]),
        )

    graph = StateGraph(PlanState)
    graph.add_node("candidates", candidates)
    graph.add_node("choose", choose)
    graph.add_node("bridge", bridge)
    graph.add_node("judge", judge)
    graph.add_node("decide", decide)
    graph.add_edge(START, "candidates")
    graph.add_conditional_edges("candidates", after_candidates, {"choose": "choose", "plain": END})
    graph.add_conditional_edges("choose", after_choose, {"bridge": "bridge", "plain": END})
    graph.add_conditional_edges("bridge", after_bridge, {"judge": "judge", "plain": END})
    graph.add_conditional_edges("judge", after_judge, {"decide": "decide", "plain": END})
    graph.add_conditional_edges(
        "decide", after_decide, {"relate": END, "choose": "choose", "plain": END}
    )
    return graph.compile()


async def plan(
    *,
    steps: Steps,
    find: Find,
    concept: str,
    judge_threshold: float,
    judge_retries: int,
    recursion_limit: int,
) -> Plan:
    """Run the planner for one concept and return what it decided. A run that would exceed the
    recursion limit ends plain with reason `recursion_limit`."""
    with tracer.start_as_current_span("relate.graph"):
        compiled = build(
            steps=steps, find=find, judge_threshold=judge_threshold, judge_retries=judge_retries
        )
        start: PlanState = {"concept": concept, "prompts": {}, "failures": 0}
        try:
            final = cast(
                PlanState,
                await compiled.ainvoke(start, config={"recursion_limit": recursion_limit}),
            )
        except GraphRecursionError:
            return Plan(None, None, {}, None, "recursion_limit")
    if final.get("passed") and final.get("anchor") is not None:
        return Plan(final["anchor"], final["bridge"], final["prompts"], final["model"], None)
    # Every plain end sets a reason, except a judge that rejected the last candidate.
    reason = cast(core.PlainReason, final.get("reason") or "judge_rejected")
    return Plan(None, None, final.get("prompts", {}), None, reason)
