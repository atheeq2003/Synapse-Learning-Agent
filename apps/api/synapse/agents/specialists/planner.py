"""The planner specialist: a study plan for a goal, a deadline and a daily time, from the learner's
own map, what they know and what is due.

The run's inputs are the goal (the request text), the deadline and the daily time. Code computes
everything the plan is checked against: the concepts on the learner's stored maps, their direct
prerequisites, which of them the learner already holds, and the plan day each due review falls on.
These go to the model as quoted data, with three read-only tools for more detail (the base map of a
topic, the states of a concept's prerequisites and the due reviews).

The model answers with one JSON object (`agents/core/plan.py`). Code checks it. A plan that passes
is stored as `proposed` in `study_plans` and changes no state and no review date. A plan that fails
is sent back once, with the problems listed as data; if the second answer fails too, the run ends
`refused` and nothing is stored.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import UTC, date, datetime
from typing import Final, Protocol
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.agents import service
from synapse.agents.core import plan as rules
from synapse.agents.core.stops import StopReason
from synapse.agents.job import SpecialistContext, SpecialistResult
from synapse.agents.repository import PlanInput
from synapse.agents.runner import LoopOutcome, tools_by_name
from synapse.agents.tools import Tool
from synapse.graph import service as graph
from synapse.learning import service as learning
from synapse.platform.db import UnitOfWork

log = structlog.get_logger("synapse.agents")
tracer = trace.get_tracer("synapse.agents")

PROMPT_ID: Final = "agent_planner@v1"
PLANNER_TOOLS: Final = ("read_base_map", "prerequisite_states", "due_reviews")
# One first answer and one more try after its problems are listed.
MAX_ATTEMPTS: Final = 2

REFUSAL_TEXT: Final[dict[str, str]] = {
    "inputs": "A plan needs a deadline from today on and a daily time of 15 to 480 minutes, so "
    "nothing was made.",
    "map": "There is no map of yours to plan from yet. Build a topic first, then ask again.",
    "checks": "The plan did not pass its checks after one more try, so nothing was stored. "
    "Ask again.",
}


class PlannerContext(Protocol):
    """What the planner needs of its run. `SpecialistContext` has all of it."""

    @property
    def request(self) -> str: ...

    @property
    def run_id(self) -> UUID: ...

    @property
    def plan(self) -> PlanInput | None: ...

    @property
    def now(self) -> datetime: ...

    def unit_of_work(self) -> AbstractAsyncContextManager[UnitOfWork]: ...

    async def loop(
        self,
        *,
        prompt_id: str,
        tools: Sequence[Tool],
        shared: bool = False,
        context: Sequence[tuple[str, str]] = (),
    ) -> LoopOutcome: ...


def planner_specialist() -> Callable[[SpecialistContext], Awaitable[SpecialistResult]]:
    """The specialist as the run job calls it."""

    async def run(ctx: SpecialistContext) -> SpecialistResult:
        return await plan(ctx)

    return run


async def plan(ctx: PlannerContext) -> SpecialistResult:
    """One planning run: the learner's map and dues in code, a bounded loop, checks, one retry."""
    with tracer.start_as_current_span("agents.specialist.planner"):
        inputs = ctx.plan
        today = ctx.now.astimezone(UTC).date()
        if inputs is None or inputs.due_on < today:
            return _refused("inputs")
        horizon = rules.horizon_days(today, inputs.due_on)
        async with ctx.unit_of_work() as uow:
            learner = await graph.learner_map(uow)
            states = await learning.states_for(uow, list(learner.names), now=ctx.now)
            due = await learning.review_due_times(uow)
        if not learner.names:
            return _refused("map")
        on_map = frozenset(learner.names)
        held = frozenset(c for c in on_map if str(states.get(c, "unknown")) in rules.HELD_STATES)
        reviews = _review_days(due, on_map, today, horizon)
        check_inputs = rules.PlanInputs(
            horizon=horizon,
            daily_minutes=inputs.daily_minutes,
            on_map=on_map,
            prerequisites=learner.prerequisites,
            held=held,
            reviews=reviews,
        )
        blocks = _blocks(ctx.request, inputs, today, horizon, learner, states, reviews)
        problems: tuple[rules.Problem, ...] = ()
        for attempt in range(1, MAX_ATTEMPTS + 1):
            extra: tuple[tuple[str, str], ...] = ()
            if problems:
                extra = (("problems", "\n".join(rules.describe(problems))),)
            outcome = await ctx.loop(
                prompt_id=PROMPT_ID, tools=tools_by_name(PLANNER_TOOLS), context=(*blocks, *extra)
            )
            if outcome.stop is not StopReason.DONE:
                return SpecialistResult(stop=outcome.stop)
            if outcome.answer is None:  # cancelled at a step: nothing was proposed
                return SpecialistResult(stop=StopReason.DONE, cancelled=outcome.cancelled)
            proposal = rules.parse(outcome.answer)
            problems = (
                (rules.Problem("schema"),)
                if proposal is None
                else rules.check(proposal, check_inputs)
            )
            if proposal is not None and not problems:
                async with ctx.unit_of_work() as uow:
                    await service.store_plan(
                        uow,
                        run_id=ctx.run_id,
                        goal=ctx.request,
                        plan=inputs,
                        start_on=today,
                        proposal=proposal,
                        now=ctx.now,
                    )
                log.info("agent_planner_stored", days=len(proposal.days), attempts=attempt)
                answer = f"A {len(proposal.days)}-day plan is ready to accept."
                return SpecialistResult(stop=StopReason.DONE, answer=answer)
            log.info(
                "agent_planner_rejected",
                attempt=attempt,
                problems=[problem.code for problem in problems],
            )
        return _refused("checks")


def _review_days(
    due: dict[UUID, datetime], on_map: frozenset[UUID], today: date, horizon: int
) -> dict[UUID, int]:
    """Each review on the map that falls due within the plan, with the plan day it falls on."""
    days: dict[UUID, int] = {}
    for concept, due_at in due.items():
        if concept not in on_map:
            continue
        day = rules.review_day(today, due_at.astimezone(UTC).date())
        if day <= horizon:
            days[concept] = day
    return days


def _blocks(
    goal: str,
    inputs: PlanInput,
    today: date,
    horizon: int,
    learner: graph.LearnerMap,
    states: Mapping[UUID, object],
    reviews: dict[UUID, int],
) -> tuple[tuple[str, str], ...]:
    """The quoted data the model plans from. Lists are capped; the tools reach the rest."""
    concepts = sorted(learner.names, key=str)[: rules.MAX_CONTEXT_CONCEPTS]
    lines = []
    for concept in concepts:
        needs = ", ".join(sorted(str(p) for p in learner.prerequisites.get(concept, ())))
        state = str(states.get(concept, "unknown"))
        lines.append(f"{concept} | {learner.names[concept]} | {state} | needs: {needs or '-'}")
    due_lines = [
        f"{concept} | {learner.names[concept]} | review on plan day {day}"
        for concept, day in sorted(reviews.items(), key=lambda pair: (pair[1], str(pair[0])))
        if concept in learner.names
    ]
    return (
        ("goal", goal),
        (
            "dates",
            f"Day 1 is {today.isoformat()}. The deadline is {inputs.due_on.isoformat()}. "
            f"Plan at most {horizon} days.",
        ),
        ("daily_time", f"{inputs.daily_minutes} minutes a day."),
        ("map", "\n".join(lines)),
        ("reviews", "\n".join(due_lines) or "No review is due in these days."),
    )


def _refused(reason: str) -> SpecialistResult:
    """A refusal ends the run with a fixed sentence. The reason is a code, never the goal's text."""
    log.info("agent_planner_refused", reason=reason)
    return SpecialistResult(stop=StopReason.REFUSED, answer=REFUSAL_TEXT[reason])
