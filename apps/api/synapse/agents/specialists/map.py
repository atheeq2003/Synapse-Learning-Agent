"""The map specialist: explores a topic with read-only tools and proposes a map.

A cached map ends the run `done` with no model call. Otherwise the topic goes through the topic
policy, the daily new-map allowance is claimed, and a bounded loop (four map tools only) lets the
model explore. Its one JSON answer is parsed into a Pydantic model and checked in code
(`agents/core/proposal.py`). Only a proposal that passes is stored, through the graph module's
base-map write that the map build worker uses. Any refusal ends the run `refused` with a fixed
reason; nothing of a refused proposal is stored.

The tools never write. The model's model calls are shared content, charged to the instance account.
Ports (cache, policy, store) are passed in, so the checks can be tested without a database.
"""

from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal, Protocol

import structlog
from opentelemetry import trace
from pydantic import ValidationError

from synapse.agents.core import proposal
from synapse.agents.core.stops import StopReason
from synapse.agents.job import SpecialistContext, SpecialistResult
from synapse.agents.runner import LoopOutcome, tools_by_name
from synapse.agents.tools import Tool
from synapse.budget import service as budget
from synapse.budget.service import BudgetConfig
from synapse.errors import DomainError
from synapse.graph import service as graph
from synapse.graph.service import CachedMap, ConceptWriter, StoredProposal, WrittenMap
from synapse.platform.db import ContentDatabase, UnitOfWork
from synapse.platform.llm.gateway import LlmGateway

log = structlog.get_logger("synapse.agents")
tracer = trace.get_tracer("synapse.agents")

PROMPT_ID: Final = "agent_map@v1"
ALLOWANCE_CODE: Final = "map_allowance_exceeded"
MAP_TOOLS: Final = ("search_concepts", "read_edges", "read_base_map", "check_cycle")
NAMES_SHOWN: Final = 60
PolicyVerdict = Literal["ok", "refused", "unavailable"]


class MapContext(Protocol):
    """What the map specialist needs of its run. `SpecialistContext` has all of it."""

    @property
    def request(self) -> str: ...

    @property
    def now(self) -> datetime: ...

    def unit_of_work(self) -> AbstractAsyncContextManager[UnitOfWork]: ...

    async def loop(
        self, *, prompt_id: str, tools: Sequence[Tool], shared: bool = False
    ) -> LoopOutcome: ...


@dataclass(frozen=True)
class MapPorts:
    """The reads and the one write the specialist makes outside its loop. Each is a function of
    the graph module (or a fake in tests)."""

    cached: Callable[[UnitOfWork, str], Awaitable[CachedMap | None]]
    policy: Callable[[str], Awaitable[PolicyVerdict]]
    store: Callable[[str, proposal.CheckedMap, str, str], Awaitable[StoredProposal]]
    after_commit: Sequence[Callable[[WrittenMap], Awaitable[None]]] = ()


@dataclass(frozen=True)
class MapSettings:
    """The map's limits: the node cap and depth from `Settings`, and the budget config when the
    instance runs budgets (None on self-host, where there is no allowance)."""

    max_nodes: int
    max_depth: int
    budget_config: BudgetConfig | None


def live_ports(
    *,
    content_db: ContentDatabase,
    concepts: ConceptWriter,
    gateway: LlmGateway,
    clock: Callable[[], datetime],
    after_commit: Sequence[Callable[[WrittenMap], Awaitable[None]]] = (),
) -> MapPorts:
    """The ports the worker's process uses. `gateway` is the one with the budget port (shared
    content), `concepts` is the worker's concept writer, `after_commit` the worker's hooks."""

    async def policy(topic: str) -> PolicyVerdict:
        return await graph.topic_policy_verdict(topic, gateway)

    async def store(
        topic: str, checked: proposal.CheckedMap, prompt_id: str, model: str
    ) -> StoredProposal:
        return await graph.store_proposed_map(
            content_db=content_db,
            concepts=concepts,
            root_name=topic,
            nodes=[(node.name, node.description, node.depth) for node in checked.nodes],
            links=checked.links,
            prompt_id=prompt_id,
            model=model,
            clock=clock,
        )

    return MapPorts(
        cached=graph.cached_map_for, policy=policy, store=store, after_commit=after_commit
    )


def map_specialist(
    ports: MapPorts, settings: MapSettings
) -> Callable[[SpecialistContext], Awaitable[SpecialistResult]]:
    """The specialist as the run job calls it."""

    async def run(ctx: SpecialistContext) -> SpecialistResult:
        return await explore_map(ctx, ports=ports, settings=settings)

    return run


async def explore_map(
    ctx: MapContext, *, ports: MapPorts, settings: MapSettings
) -> SpecialistResult:
    """One map run: cached, refused, or explored, checked and stored (or refused)."""
    with tracer.start_as_current_span("agents.specialist.map"):
        topic = proposal.clean(ctx.request)
        if not topic or len(topic) > proposal.MAX_NAME_CHARS:
            return _refused("topic", proposal.TOPIC_REFUSAL)
        async with ctx.unit_of_work() as uow:
            cached = await ports.cached(uow, topic)
        if cached is not None:
            log.info("agent_map_cached", concepts=len(cached.concept_names))
            return SpecialistResult(stop=StopReason.DONE, answer=_cached_answer(cached))
        verdict = await ports.policy(topic)
        if verdict == "refused":
            return _refused("policy", proposal.POLICY_REFUSAL)
        if verdict == "unavailable":
            log.warning("agent_map_policy_unavailable")
            return SpecialistResult(stop=StopReason.ERROR)
        if settings.budget_config is not None:
            try:
                async with ctx.unit_of_work() as uow:
                    await budget.claim_new_map(uow, now=ctx.now, config=settings.budget_config)
            except DomainError as error:
                # This call's only domain error is the allowance; any other is a bug.
                if error.code != ALLOWANCE_CODE:
                    raise
                return _refused("allowance", proposal.ALLOWANCE_REFUSAL)
        outcome = await ctx.loop(prompt_id=PROMPT_ID, tools=tools_by_name(MAP_TOOLS), shared=True)
        if outcome.stop is not StopReason.DONE:
            return SpecialistResult(stop=outcome.stop)
        if outcome.answer is None:  # cancelled at a step: nothing was proposed
            return SpecialistResult(stop=StopReason.DONE, cancelled=outcome.cancelled)
        try:
            parsed = proposal.MapProposal.model_validate_json(outcome.answer)
        except ValidationError:
            return _refused("schema", proposal.REFUSAL_TEXT["schema"])
        checked = proposal.check_proposal(
            parsed, topic=topic, max_nodes=settings.max_nodes, max_depth=settings.max_depth
        )
        if isinstance(checked, str):
            return _refused(checked, proposal.REFUSAL_TEXT[checked])
        stored = await ports.store(
            topic, checked, outcome.prompt_id or PROMPT_ID, outcome.model or "unknown"
        )
        if stored.written is None:
            match stored.refused:
                case "stored":
                    # A concurrent run stored this topic's map first: the learner gets that map.
                    async with ctx.unit_of_work() as uow:
                        cached_now = await ports.cached(uow, topic)
                    if cached_now is not None:
                        return SpecialistResult(
                            stop=StopReason.DONE, answer=_cached_answer(cached_now)
                        )
                    return _refused("schema", proposal.REFUSAL_TEXT["schema"])
                case "duplicate" | "cycle" as reason:
                    return _refused(reason, proposal.REFUSAL_TEXT[reason])
                case _:
                    return _refused("schema", proposal.REFUSAL_TEXT["schema"])
        for hook in ports.after_commit:
            try:
                await hook(stored.written)
            except Exception as error:  # a hook must never undo a stored map
                log.warning("agent_map_after_commit_failed", error_type=type(error).__name__)
        log.info("agent_map_stored", concepts=len(checked.nodes), links=len(checked.links))
        return SpecialistResult(stop=StopReason.DONE, answer=_stored_answer(checked))


def _refused(reason: str, text: str) -> SpecialistResult:
    """A refusal ends the run; the reason is a code and the text a fixed sentence. No user text."""
    log.info("agent_map_refused", reason=reason)
    return SpecialistResult(stop=StopReason.REFUSED, answer=text)


def _cached_answer(cached: CachedMap) -> str:
    names = ", ".join(cached.concept_names[:NAMES_SHOWN])
    return f"This topic's map is already stored: {len(cached.concept_names)} concepts. {names}"


def _stored_answer(checked: proposal.CheckedMap) -> str:
    names = ", ".join(node.name for node in checked.nodes[:NAMES_SHOWN])
    return (
        f"A new map was checked and stored: {len(checked.nodes)} concepts and "
        f"{len(checked.links)} prerequisite links. {names}"
    )
