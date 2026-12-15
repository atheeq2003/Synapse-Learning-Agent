"""The tutor specialist: teaches one concept, from what the learner knows, with read-only tools.

The run is about a concept (`agent_runs.concept_id`) and its request is the learner's question. The
concept's context (its name and description, the learner's level, the open misconceptions on its
prerequisites and the learner's memory notes) is quoted data in the prompt, built by the tutor
module. A bounded loop with four read-only tools lets the model look up more: the prerequisites'
states, the open misconceptions, one checked question and the familiar concepts the relate finder
offers.

The model's one JSON answer is parsed into a Pydantic model (`agents/core/tutor.py`). Its question,
if any, must be a checked multiple-choice question of this concept; the tutor module checks that and
stores the exchange as two normal messages in the concept's thread. A refusal stores nothing and
ends the run `refused` with a fixed reason. The run itself writes no evidence and no state: evidence
arrives only when the learner answers the question, through grading.

Model calls are the learner's (charged to the run's hold), as the tutor's replies are.
"""

from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Final, Protocol
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.agents.core import tutor as proposal
from synapse.agents.core.stops import StopReason
from synapse.agents.job import SpecialistContext, SpecialistResult
from synapse.agents.runner import LoopOutcome, tools_by_name
from synapse.agents.tools import Tool
from synapse.errors import DomainError
from synapse.platform.db import UnitOfWork
from synapse.tutor import service as tutor

log = structlog.get_logger("synapse.agents")
tracer = trace.get_tracer("synapse.agents")

PROMPT_ID: Final = "agent_tutor@v1"
TUTOR_TOOLS: Final = (
    "prerequisite_states",
    "open_misconceptions",
    "checked_question",
    "find_relate_candidates",
)
# The codes the tutor module raises for a reply it will not store (see `tutor.service`).
QUESTION_CODE: Final = "question_not_checked"
BUSY_CODE: Final = "stream_in_progress"


class TutorContext(Protocol):
    """What the tutor specialist needs of its run. `SpecialistContext` has all of it."""

    @property
    def request(self) -> str: ...

    @property
    def concept_id(self) -> UUID | None: ...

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


def tutor_specialist() -> Callable[[SpecialistContext], Awaitable[SpecialistResult]]:
    """The specialist as the run job calls it."""

    async def run(ctx: SpecialistContext) -> SpecialistResult:
        return await teach(ctx)

    return run


async def teach(ctx: TutorContext) -> SpecialistResult:
    """One tutor run: the concept context, a bounded loop, a checked reply stored in the thread."""
    with tracer.start_as_current_span("agents.specialist.tutor"):
        concept_id = ctx.concept_id
        if concept_id is None:
            return _refused("concept", proposal.REFUSAL_TEXT["concept"])
        async with ctx.unit_of_work() as uow:
            context = await tutor.agent_context(uow, concept_id, now=ctx.now)
        if context is None:
            return _refused("concept", proposal.REFUSAL_TEXT["concept"])
        blocks = (
            ("concept", f"{context.concept}\n{context.description}"),
            ("level", context.level),
            ("memory", context.memory),
        )
        outcome = await ctx.loop(
            prompt_id=PROMPT_ID, tools=tools_by_name(TUTOR_TOOLS), context=blocks
        )
        if outcome.stop is not StopReason.DONE:
            return SpecialistResult(stop=outcome.stop)
        if outcome.answer is None:  # cancelled at a step: nothing was proposed
            return SpecialistResult(stop=StopReason.DONE, cancelled=outcome.cancelled)
        parsed = proposal.parse(outcome.answer)
        if parsed is None:
            return _refused("schema", proposal.REFUSAL_TEXT["schema"])
        text = proposal.reply_text(parsed)
        try:
            async with ctx.unit_of_work() as uow:
                await tutor.store_agent_exchange(
                    uow,
                    concept_id,
                    question=ctx.request,
                    reply=text,
                    question_id=parsed.question_id,
                    prompt_id=outcome.prompt_id or PROMPT_ID,
                    model=outcome.model or "unknown",
                    now=ctx.now,
                )
        except DomainError as error:
            # Only these two can come from storing a reply; any other is a bug and ends the run.
            if error.code == QUESTION_CODE:
                return _refused("question", proposal.REFUSAL_TEXT["question"])
            if error.code == BUSY_CODE:
                return _refused("busy", proposal.REFUSAL_TEXT["busy"])
            raise
        log.info("agent_tutor_replied", has_question=parsed.question_id is not None)
        return SpecialistResult(stop=StopReason.DONE, answer=text)


def _refused(reason: str, text: str) -> SpecialistResult:
    """A refusal ends the run; the reason is a code and the text a fixed sentence. No user text."""
    log.info("agent_tutor_refused", reason=reason)
    return SpecialistResult(stop=StopReason.REFUSED, answer=text)
