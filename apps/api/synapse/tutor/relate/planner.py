"""The relate plan job: queue it, run the planner graph, store one result.

`request` runs in the request that opens a learner's thread on a concept. It queues one
`relate_plans` row for the learner, the concept, the graph version and the config version, and
only when the learner has enough Learned concepts. `run` runs in the worker. It claims the row with
a lease, checks that a model may be called (the budget and breaker allow it, and one is set up),
runs the graph with no transaction open, and then settles the row in one short transaction.

A plan that cannot use a model ends `plain` with no model call. The tutor reads the row; a missing
row means a normal explanation.
"""

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace
from pydantic import BaseModel

from synapse.budget import service as budget
from synapse.graph import service as graph
from synapse.learning import service as learning
from synapse.platform.db import Database, SchedDatabase, UnitOfWork
from synapse.platform.ids import new_id
from synapse.platform.llm.errors import LlmOutputInvalid
from synapse.platform.llm.gateway import LlmGateway
from synapse.tutor import config as relate_config
from synapse.tutor.core import relate as core
from synapse.tutor.relate import finder, rows
from synapse.tutor.relate import graph as planner_graph
from synapse.tutor.relate.graph import CHOOSE, JUDGE, Called, Plan
from synapse.tutor.relate.schemas import Bridge, Choice, Judge

log = structlog.get_logger("synapse.tutor.relate")
tracer = trace.get_tracer("synapse.tutor")

Outcome = Literal["done", "skipped"]
BRIDGE_PROMPT: Final = "relate_bridge@v1"


class GatewaySteps:
    """The planner's three model steps, each one gateway call for one learner's plan."""

    def __init__(self, gateway: LlmGateway, user_id: UUID) -> None:
        self._gateway = gateway
        self._user_id = user_id

    async def _ask[T: BaseModel](
        self, model: type[T], prompt_id: str, variables: dict[str, str]
    ) -> tuple[T, str, str]:
        result = await self._gateway.structured(model, prompt_id, variables, user_id=self._user_id)
        return result.value, result.result.prompt_id, result.result.model

    async def choose(self, concept: str, offered: Sequence[core.Candidate]) -> Called[UUID]:
        listing = "\n".join(f"{c.concept_id}: {c.name}" for c in offered)
        value, prompt_id, model = await self._ask(
            Choice, CHOOSE, {"concept": concept, "candidates": listing}
        )
        return Called(value.candidate_id, prompt_id, model)

    async def bridge(self, concept: str, anchor: core.Candidate) -> Called[str]:
        value, prompt_id, model = await self._ask(
            Bridge, BRIDGE_PROMPT, {"concept": concept, "anchor": anchor.name}
        )
        return Called(value.text, prompt_id, model)

    async def judge(
        self, concept: str, anchor: core.Candidate, bridge: str
    ) -> Called[core.Rubric | None]:
        try:
            value, prompt_id, model = await self._ask(
                Judge, JUDGE, {"concept": concept, "anchor": anchor.name, "bridge": bridge}
            )
        except LlmOutputInvalid:
            # An unusable rubric is a failed judge: the planner may try the next candidate.
            return Called(None, JUDGE, None)
        return Called(value.rubric(), prompt_id, model)


async def request(
    uow: UnitOfWork,
    concept_id: UUID,
    *,
    now: datetime,
    traceparent: str | None,
    request_id: str | None,
) -> UUID | None:
    """Queue the plan for this learner and concept, if they have enough Learned concepts. Returns
    the new plan's id (the caller sends its message after the commit), or None when no job is
    needed: too few Learned concepts, or a plan for this key already exists."""
    with tracer.start_as_current_span("tutor.relate_request"):
        config = relate_config.get()
        if await finder.learned_count(uow, now=now) < config.min_learned:
            return None
        resolved = await graph.resolve_existing_concept(uow.session, concept_id)
        plan_id = new_id()
        queued = await rows.insert_queued(
            uow.session,
            plan_id=plan_id,
            user_id=uow.scope.user_id,
            concept_id=resolved,
            graph_version=await learning.current_graph_version(uow.session),
            config_version=config.config_version,
            traceparent=traceparent,
            request_id=request_id,
            now=now,
        )
        if not queued:
            return None
        log.info("relate_plan_queued")
        return plan_id


async def latest(uow: UnitOfWork, concept_id: UUID) -> rows.Latest | None:
    """The caller's latest finished plan for a concept, or None (the tutor then explains as
    normal). Only the caller's own rows are read."""
    resolved = await graph.resolve_existing_concept(uow.session, concept_id)
    return await rows.latest(uow.session, uow.scope.user_id, resolved)


async def run(
    *,
    sched_db: SchedDatabase,
    database: Database,
    gateway: LlmGateway | None,
    plan_id: UUID,
    now: datetime,
) -> Outcome:
    """Run one plan row. Safe to run again: a row that is done, or held by a live lease, is
    `skipped`. An unexpected failure puts the row back to queued and is raised for the task's own
    retry. A model that cannot be used ends the plan plain; it is never retried here."""
    with tracer.start_as_current_span("tutor.relate_plan"):
        async with sched_db.system_tx() as system:
            user_id = await rows.owner_of(system.session, plan_id)
        if user_id is None:
            return "skipped"
        config = relate_config.get()
        stale_before = now - timedelta(seconds=config.lease_seconds)
        async with database.user_tx(user_id) as uow:
            claimed = await rows.claim(
                uow.session, user_id, plan_id, now=now, stale_before=stale_before
            )
            if claimed is None:
                return "skipped"
            words = await graph.concept_words(uow.session, claimed.concept_id)
            capacity = await budget.llm_capacity(uow, now=now, config=budget.default_config())
        name = words[0] if words else ""
        try:
            result = await _plan(
                database=database,
                gateway=gateway,
                user_id=user_id,
                concept_id=claimed.concept_id,
                name=name,
                capacity_available=capacity.available,
                config=config,
                now=now,
            )
            async with database.user_tx(user_id) as uow:
                settled = await rows.settle(
                    uow.session, user_id, plan_id, _settlement(result), now=now
                )
        except BaseException:
            async with database.user_tx(user_id) as uow:
                await rows.release(uow.session, user_id, plan_id, now=now)
            raise
        if not settled:  # a memory reset removed the row while the plan ran
            return "skipped"
        log.info("relate_plan_done", kind=result.kind, reason=result.reason)
        return "done"


async def _plan(
    *,
    database: Database,
    gateway: LlmGateway | None,
    user_id: UUID,
    concept_id: UUID,
    name: str,
    capacity_available: bool,
    config: relate_config.RelateConfig,
    now: datetime,
) -> Plan:
    usable = core.may_call_model(
        llm_configured=gateway is not None, capacity_available=capacity_available
    )
    if not usable:
        reason: core.PlainReason = "budget_spent" if gateway is not None else "model_unavailable"
        return Plan(None, None, {}, None, reason)
    assert gateway is not None  # noqa: S101 - usable implies a gateway

    async def find() -> list[core.Candidate]:
        async with database.user_tx(user_id) as uow:
            return await finder.offered(uow, concept_id, now=now)

    return await planner_graph.plan(
        steps=GatewaySteps(gateway, user_id),
        find=find,
        concept=name,
        judge_threshold=config.judge_threshold,
        judge_retries=config.judge_retries,
        recursion_limit=config.recursion_limit,
    )


def _settlement(result: Plan) -> rows.Settlement:
    prompts = json.dumps(result.prompts, sort_keys=True)
    anchor = result.anchor
    if anchor is not None and result.bridge is not None:
        return rows.Settlement(
            kind="relate",
            anchor_concept_id=anchor.concept_id,
            source_message_id=anchor.message_id,
            bridge_text=result.bridge,
            prompt_versions=prompts,
            model=result.model,
            reason=None,
        )
    return rows.Settlement(
        kind="plain",
        anchor_concept_id=None,
        source_message_id=None,
        bridge_text=None,
        prompt_versions=prompts,
        model=None,
        reason=result.reason,
    )
