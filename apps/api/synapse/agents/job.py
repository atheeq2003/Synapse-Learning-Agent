"""The run job: one agent run, from the queue to its end.

The row is the truth. The job claims a queued run (it becomes running and takes a lease), takes
the request text from Redis, asks the router for a route, runs each specialist of the route in
order, and ends the run with one stop reason. Each model call is recorded as it happens (counts,
digests and cost, never text), and the run's events go to its Redis Stream. While the job works
it renews its lease; a worker that dies stops renewing, and the sweeper ends the run as `error`.

A failed run is never retried here or by Celery: it costs money, so the learner starts it again.
"""

import asyncio
import hashlib
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final, cast
from uuid import UUID

import structlog
from opentelemetry import trace
from redis.asyncio import Redis

from synapse.agents import repository, service
from synapse.agents.core import run as rules
from synapse.agents.core.events import (
    AgentPartial,
    AgentResult,
    AgentRoute,
    AgentStep,
    AgentStopped,
    AgentTool,
    SpecialistName,
)
from synapse.agents.core.limits import AgentLimits
from synapse.agents.core.loop import left_for_next_loop
from synapse.agents.core.stops import StopReason
from synapse.agents.runner import LoopOutcome, LoopStep, loop_limits, run_loop
from synapse.agents.stream import RunStream, take_request
from synapse.agents.tools import Tool
from synapse.budget.service import BudgetConfig
from synapse.platform.db import Database, SchedDatabase, UnitOfWork
from synapse.platform.llm.gateway import LlmGateway
from synapse.platform.telemetry import metrics
from synapse.platform.telemetry.errors import report_exception

log = structlog.get_logger("synapse.agents")
tracer = trace.get_tracer("synapse.agents")

SWEEP_BATCH: Final = 100
ROUTE_LIMIT: Final = 3

Outcome = str  # the stop reason's value, or "skipped" when there was nothing to do


@dataclass(frozen=True)
class SpecialistResult:
    """A specialist's end: its stop reason, its answer when it finished, and a partial answer
    when it stopped early and still has one."""

    stop: StopReason
    answer: str | None = None
    partial: str | None = None
    cancelled: bool = False  # the loop stopped at a step because a cancel was asked


class SpecialistContext:
    """What a specialist gets for one run: the request text and a bounded loop bound to this run.

    `loop` runs the specialist's tool loop with its own limits. Each tool call runs in a short
    user-scoped transaction of its own; each model call is recorded on the run as it ends."""

    def __init__(self, *, name: str, request: str, job: "_Job") -> None:
        self.name = name
        self.request = request
        self._job = job

    @property
    def now(self) -> datetime:
        return self._job.deps.clock()

    @property
    def concept_id(self) -> UUID | None:
        """The concept the run is about, or None when it is not about one."""
        return self._job.concept_id

    @property
    def run_id(self) -> UUID:
        return self._job.run_id

    @property
    def plan(self) -> repository.PlanInput | None:
        """The deadline and daily time of a planning run, or None when it gave none."""
        return self._job.plan

    @property
    def held_left_musd(self) -> int:
        """What the run's hold has left to pay for: a specialist's later loop cannot spend more."""
        return max(0, self._job.held_musd - self._job.billed_musd)

    def unit_of_work(self) -> AbstractAsyncContextManager[UnitOfWork]:
        """A short user-scoped unit of work for this run's learner, for reads a specialist makes
        outside a tool call. The caller commits nothing it did not mean to write."""
        return self._job.deps.database.user_tx(self._job.user_id)

    async def loop(
        self,
        *,
        prompt_id: str,
        tools: Sequence[Tool],
        shared: bool = False,
        context: Sequence[tuple[str, str]] = (),
    ) -> LoopOutcome:
        """Run this specialist's loop. `shared` runs its model calls as shared content, through
        the shared gateway (the instance account pays for them, not the learner). `context` is
        more quoted data for the prompt (name and text), after the request. A later loop of the
        same specialist in the run gets only the steps, time and cost the earlier ones left."""
        job = self._job
        gateway = job.deps.gateway
        if shared:
            if job.deps.shared_gateway is None:
                raise RuntimeError("shared model calls need a shared gateway")
            gateway = job.deps.shared_gateway
        left = left_for_next_loop(
            loop_limits(job.deps.limits, self.name),
            steps_spent=job.steps_by_specialist.get(self.name, 0),
            cost_left_musd=self.held_left_musd,
            seconds_elapsed=time.monotonic() - job.started,
        )
        if isinstance(left, StopReason):  # a cap is spent: this loop takes no turn
            return LoopOutcome(stop=left, answer=None, steps=0, tool_calls=0, cost_musd=0)
        return await run_loop(
            gateway=gateway,
            now=job.deps.clock(),
            clock=time.monotonic,
            prompt_id=prompt_id,
            request=self.request,
            context=context,
            tools=tools,
            limits=left,
            open_uow=lambda: job.deps.database.user_tx(job.user_id),
            user_id=job.user_id,
            observe=lambda step: job.observe(self.name, step),
            cancelled=job.stop_requested,
            shared=shared,
        )


Specialist = Callable[[SpecialistContext], Awaitable[SpecialistResult]]
Router = Callable[[str], Awaitable[tuple[str, ...]]]


@dataclass(frozen=True)
class RunDeps:
    """What a run job needs. `route` decides the specialists in order (the supervisor, when it is
    built); `specialists` holds the ones the job can run, by their closed names."""

    database: Database
    redis: Redis
    gateway: LlmGateway
    limits: AgentLimits
    budget_config: BudgetConfig | None
    route: Router
    specialists: Mapping[str, Specialist]
    clock: Callable[[], datetime]
    # The gateway for shared content (the instance account pays). Only a specialist that asks for
    # shared calls uses it; it must be built with the budget port.
    shared_gateway: LlmGateway | None = None


@dataclass
class _Ending:
    stop: StopReason
    cancelled: bool = False
    answer: str | None = None
    route: tuple[str, ...] = ()


@dataclass
class _Job:
    deps: RunDeps
    run_id: UUID
    user_id: UUID
    stream: RunStream
    # What the run holds: its cost cap is this amount, so no step spends past what was reserved.
    held_musd: int
    concept_id: UUID | None = None
    plan: repository.PlanInput | None = None
    steps: int = 0
    # What the learner's hold has paid so far (shared content and zero-cost steps excluded).
    billed_musd: int = 0
    # Model turns each specialist has taken in this run, over all its loops.
    steps_by_specialist: dict[str, int] = field(default_factory=dict)
    started: float = field(default_factory=time.monotonic)

    async def stop_requested(self) -> bool:
        async with self.deps.database.user_tx(self.user_id) as uow:
            return await service.stop_requested(uow, self.run_id)

    async def observe(self, specialist: str, step: LoopStep) -> None:
        """Record one model turn: its counts and digests on the run, and the stream events."""
        self.steps += 1
        self.steps_by_specialist[specialist] = self.steps_by_specialist.get(specialist, 0) + 1
        now = self.deps.clock()
        tool = step.tool if step.kind in ("tool", "tool_failed") else None
        argument_digest = _digest(step.arguments) if step.arguments is not None else None
        result_digest = _digest(step.result) if step.result is not None else None
        result_chars = len(step.result) if step.result is not None else 0
        # Shared content is paid by the instance account (the gateway charged it), so the run's
        # hold to the learner is not charged for it.
        billed = 0 if step.shared else step.cost_musd
        self.billed_musd += billed
        async with self.deps.database.user_tx(self.user_id) as uow:
            await service.record_step(
                uow,
                self.run_id,
                step_no=self.steps,
                specialist=specialist,
                tool=tool,
                argument_digest=argument_digest,
                result_digest=result_digest,
                result_chars=result_chars,
                input_tokens=step.input_tokens,
                output_tokens=step.output_tokens,
                cost_musd=billed,
                now=now,
            )
        known = _known(specialist)
        if known is None:
            return
        await self.stream.emit(AgentStep(specialist=known, step=self.steps, cost_musd=billed))
        if tool is not None:
            await self.stream.emit(
                AgentTool(specialist=known, step=self.steps, tool=tool, result_chars=result_chars)
            )


_SPECIALISTS: Final = frozenset({"map", "tutor", "planner"})


async def no_route(request: str) -> tuple[str, ...]:
    """The router until the supervisor is built: no specialist is offered, so every run ends
    `unroutable` (the request text is read and dropped, nothing else runs)."""
    return ()


def _known(name: str) -> SpecialistName | None:
    """The closed specialist name, or None: the events only carry names from the closed list."""
    return cast(SpecialistName, name) if name in _SPECIALISTS else None


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def run_agent(deps: RunDeps, run_id: UUID, user_id: UUID) -> Outcome:
    """Run one queued run to its end. Does nothing when the run is not queued for this learner."""
    now = deps.clock()
    async with deps.database.user_tx(user_id) as uow:
        claimed = await service.claim(uow, run_id, now=now, lease_until=rules.lease_until(now))
    if claimed is None:
        log.info("agent_run_skipped")
        return "skipped"
    job = _Job(
        deps=deps,
        run_id=run_id,
        user_id=user_id,
        stream=RunStream(deps.redis, run_id),
        held_musd=claimed.reserved_musd,
        concept_id=claimed.concept_id,
        plan=claimed.plan,
    )
    log.info("agent_run_started", run_id=str(run_id))
    with tracer.start_as_current_span("agents.run"):
        renewer = asyncio.create_task(_keep_lease(deps, run_id, user_id))
        try:
            ending = await _run(job, cancel_asked=claimed.cancel_requested)
        except Exception as error:
            log.error("agent_run_error", run_id=str(run_id), error_type=type(error).__name__)
            report_exception(error)
            ending = _Ending(StopReason.ERROR)
        finally:
            renewer.cancel()
    await _end(job, ending)
    return ending.stop.value


async def _run(job: _Job, *, cancel_asked: bool) -> _Ending:
    deps = job.deps
    if cancel_asked:
        return _Ending(StopReason.DONE, cancelled=True)
    request = await take_request(deps.redis, job.run_id)
    if request is None:  # the text expired or never arrived: nothing to run
        return _Ending(StopReason.ERROR)
    route = tuple(await deps.route(request))
    if len(route) > ROUTE_LIMIT or any(_known(name) is None for name in route):
        return _Ending(StopReason.ERROR)
    async with deps.database.user_tx(job.user_id) as uow:
        await service.set_route(uow, job.run_id, route, deps.clock())
    await job.stream.emit(AgentRoute(route=list(route)))
    if not route:
        return _Ending(StopReason.UNROUTABLE)
    answer: str | None = None
    cancelled = False
    for name in route:
        specialist = deps.specialists.get(name)
        if specialist is None:  # a route names a specialist this build does not run
            return _Ending(StopReason.ERROR, route=route)
        context = SpecialistContext(name=name, request=request, job=job)
        result = await specialist(context)
        known = _known(name)
        if known is None:
            return _Ending(StopReason.ERROR, route=route)
        if result.partial is not None:
            partial = result.partial[: rules.ANSWER_CHARS]
            await job.stream.emit(AgentPartial(specialist=known, text=partial))
        if result.stop is not StopReason.DONE:
            # A refusal keeps its fixed reason text as the answer the learner reads.
            return _Ending(result.stop, answer=result.answer, route=route)
        cancelled = cancelled or result.cancelled
        if result.answer is not None:
            # Bounded here: the event and the row both hold at most ANSWER_CHARS.
            answer = result.answer[: rules.ANSWER_CHARS]
            await job.stream.emit(AgentResult(specialist=known, text=answer))
    return _Ending(StopReason.DONE, cancelled=cancelled, answer=answer, route=route)


async def _end(job: _Job, ending: _Ending) -> None:
    """Write the end and settle the hold. Announce it only when this job made the change: a run
    the sweeper or a reset already ended was announced by whoever ended it."""
    now = job.deps.clock()
    async with job.deps.database.user_tx(job.user_id) as uow:
        finished = await service.finish_run(
            uow,
            job.run_id,
            stop=ending.stop,
            cancelled=ending.cancelled,
            answer=ending.answer,
            now=now,
            budget_config=job.deps.budget_config,
        )
    if finished is None:
        return
    metrics.record_agent_run(route=rules.route_text(ending.route), stop=ending.stop.value)
    metrics.add_agent_steps(finished.steps)
    metrics.record_agent_cost(finished.cost_musd)
    await job.stream.emit(
        AgentStopped(stop_reason=ending.stop, cancelled=ending.cancelled, steps=finished.steps)
    )
    await job.stream.end()
    log.info("agent_run_stopped", stop_reason=ending.stop.value, cancelled=ending.cancelled)


async def _keep_lease(deps: RunDeps, run_id: UUID, user_id: UUID) -> None:
    """Renew the run's lease while the job works. Ends when the run is no longer running."""
    while True:
        await asyncio.sleep(rules.RENEW_SECONDS)
        now = deps.clock()
        try:
            async with deps.database.user_tx(user_id) as uow:
                alive = await service.renew(
                    uow, run_id, now=now, lease_until=rules.lease_until(now)
                )
        except Exception as error:  # a renewal that fails is retried at the next tick
            log.warning("agent_lease_renew_failed", error_type=type(error).__name__)
            continue
        if not alive:
            return


async def sweep_expired(
    *,
    sched_db: SchedDatabase,
    database: Database,
    redis: Redis,
    budget_config: BudgetConfig | None,
    now: datetime,
    limit: int = SWEEP_BATCH,
) -> int:
    """End every queued or running run whose lease ran out: `error`, its hold settled, and
    `agent.stopped` on its stream. The scheduler role only finds the ids ; the write runs in
    the owner's scope, and only if the lease is still expired when the write runs."""
    with tracer.start_as_current_span("agents.sweep"):
        async with sched_db.system_tx() as system:
            due = await repository.expired(system.session, now=now, limit=limit)
        ended = 0
        for run_id, user_id in due:
            async with database.user_tx(user_id) as uow:
                finished = await service.finish_run(
                    uow,
                    run_id,
                    stop=StopReason.ERROR,
                    cancelled=False,
                    answer=None,
                    now=now,
                    budget_config=budget_config,
                    only_expired=True,
                )
            if finished is None:
                continue
            ended += 1
            stream = RunStream(redis, run_id)
            await stream.emit(
                AgentStopped(stop_reason=StopReason.ERROR, cancelled=False, steps=finished.steps)
            )
            await stream.end()
            metrics.record_agent_run(route=rules.route_text(()), stop=StopReason.ERROR.value)
            log.info("agent_run_expired", run_id=str(run_id))
        return ended
