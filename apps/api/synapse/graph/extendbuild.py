"""The extension worker: more levels under one concept of a learner's map.

One `ExtensionBuilder.run(extension_id, user_id)` claims the request, asks the `large` role for the
prerequisites of each new concept (nearest the concept first), keeps what `ExtendState` accepts,
streams every accepted concept and edge to `syn:mapextend:{id}`, then commits.

The commit has two transactions and nothing is held open while the model answers:

- For a shared-key result (the instance key), the new concepts and their prerequisite edges go to
  the shared graph in one content transaction under the graph-write lock, where cycles are checked
  again against the whole graph. An edge the graph refuses is not kept for the learner.
- The learner's rows (what was added, and the status) are written in the learner's own
  transaction, which first checks the worker still holds the request.

A learner-key result writes nothing shared: its concepts and edges stay with
the learner. The gateway charges a shared-key call to the learner's budget.
"""

import asyncio
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.budget.service import BreakerOpenError, BudgetExceededError
from synapse.errors import DomainError, NotFoundError
from synapse.graph import builds, extensions
from synapse.graph.core.build import Prerequisites
from synapse.graph.core.dedup import name_key
from synapse.graph.core.events import (
    DroppedEdge,
    FailureCode,
    MapDone,
    MapEdge,
    MapFailed,
    MapNode,
    MapProgress,
    extension_stream_key,
    fields,
)
from synapse.graph.core.extend import ExtendState
from synapse.graph.mapbuild import BuildDeadlineError, LeaseLostError
from synapse.graph.service import ConceptWriter, add_edge, resolve_concept
from synapse.platform.db import ContentDatabase, Database
from synapse.platform.ids import new_id
from synapse.platform.llm.errors import LlmError
from synapse.platform.llm.gateway import LlmGateway

log = structlog.get_logger("synapse.graph")
tracer = trace.get_tracer("synapse.graph")

PROMPT: Final = "map_extend@v1"
KNOWN_NAMES_SHOWN: Final = 60
STREAM_TTL_SECONDS: Final = 3600

Outcome = Literal["done", "failed", "skipped", "lease_lost"]
KeyKind = Literal["instance", "learner"]


def _failure_code(error: Exception) -> FailureCode:
    if isinstance(error, BreakerOpenError):
        return "breaker_open"
    if isinstance(error, BudgetExceededError):
        return "budget_exceeded"
    return "generation_failed"


class ExtensionStream:
    """One extension's Redis Stream: the events, then the stream expires an hour after the end."""

    def __init__(self, redis: Redis, extension_id: UUID) -> None:
        self._redis = redis
        self._key = extension_stream_key(extension_id)

    async def emit(self, event: MapNode | MapEdge | MapProgress) -> None:
        await self._redis.xadd(self._key, fields(event))  # type: ignore[arg-type]

    async def end(self, event: MapDone | MapFailed) -> None:
        """Append the last event. The row is the truth, so a Redis outage here is logged only."""
        try:
            await self._redis.xadd(self._key, fields(event))  # type: ignore[arg-type]
            await self._redis.expire(self._key, STREAM_TTL_SECONDS)
        except RedisError as error:
            log.warning("extension_stream_end_failed", type=event.type, error=type(error).__name__)


@dataclass(frozen=True, slots=True)
class _Generated:
    state: ExtendState
    key_kind: KeyKind
    prompt_id: str
    model: str
    drops: Counter[str]


@dataclass(frozen=True, slots=True)
class _Loaded:
    """The map the extension grows from, read in the claiming transaction."""

    base_map_id: UUID
    parent_id: UUID
    parent_name: str
    topic: str
    nodes: list[builds.SnapshotNode]
    edges: list[tuple[str, str]]
    depth: int


class ExtensionBuilder:
    def __init__(
        self,
        *,
        database: Database,
        content_db: ContentDatabase,
        redis: Redis,
        gateway: LlmGateway,
        concepts: ConceptWriter,
        clock: Callable[[], datetime],
        max_nodes: int,
        deadline_seconds: float,
        transient: tuple[type[Exception], ...] = (),
    ) -> None:
        self._database = database
        self._content_db = content_db
        self._redis = redis
        self._gateway = gateway
        self._concepts = concepts
        self._clock = clock
        self._max_nodes = max_nodes
        self._deadline = deadline_seconds
        self._transient = transient

    async def run(self, extension_id: UUID, user_id: UUID) -> Outcome:
        """Do one extension. Does nothing when it is not running or another worker holds it."""
        token = new_id()
        with tracer.start_as_current_span("map_extend.run"):
            now = self._clock()
            async with self._database.user_tx(user_id) as uow:
                claim = await extensions.claim(
                    uow.session,
                    extension_id=extension_id,
                    token=token,
                    lease_until=now + timedelta(seconds=self._deadline),
                    now=now,
                )
                loaded = None if claim is None else await self._load(uow.session, claim)
            if loaded is None:
                log.info("extension_skipped", extension_id=str(extension_id))
                return "skipped"
            stream = ExtensionStream(self._redis, extension_id)
            try:
                await self._guarded(extension_id, user_id, token, loaded, stream)
            except LeaseLostError:
                log.warning("extension_lease_lost", extension_id=str(extension_id))
                return "lease_lost"
            except (LlmError, DomainError, BuildDeadlineError) as error:
                await self._fail(extension_id, user_id, token, _failure_code(error), stream)
                log.warning(
                    "extension_failed", extension_id=str(extension_id), error=type(error).__name__
                )
                return "failed"
            except self._transient as error:
                await self._release(extension_id, user_id, token)
                log.warning(
                    "extension_released", extension_id=str(extension_id), error=type(error).__name__
                )
                raise
            except Exception:
                await self._fail(extension_id, user_id, token, "generation_failed", stream)
                raise
            return "done"

    async def _load(self, session: AsyncSession, claim: extensions.Claim) -> _Loaded:
        """The base map's nodes and edges, and the concept the claim names on it."""
        nodes = await builds.snapshot_nodes(session, claim.base_map_id)
        parent = next((n for n in nodes if n.id == claim.parent_concept_id), None)
        if parent is None:
            raise NotFoundError
        root = next((n for n in nodes if n.depth == 0), None)
        edges = await builds.snapshot_edges(session, claim.base_map_id)
        return _Loaded(
            base_map_id=claim.base_map_id,
            parent_id=claim.parent_concept_id,
            parent_name=parent.name,
            topic=root.name if root is not None else parent.name,
            nodes=nodes,
            edges=edges,
            depth=claim.depth,
        )

    async def _guarded(
        self,
        extension_id: UUID,
        user_id: UUID,
        token: UUID,
        loaded: _Loaded,
        stream: ExtensionStream,
    ) -> None:
        """Generate and commit within the deadline; a build past it fails."""
        try:
            async with asyncio.timeout(self._deadline):
                with tracer.start_as_current_span("map_extend.generate"):
                    generated = await self._generate(loaded, user_id, stream)
                with tracer.start_as_current_span("map_extend.commit"):
                    await self._commit(extension_id, user_id, token, loaded, generated, stream)
        except TimeoutError as error:
            raise BuildDeadlineError from error

    async def _generate(
        self, loaded: _Loaded, user_id: UUID, stream: ExtensionStream
    ) -> _Generated:
        known = {name_key(n.name): (n.name, n.depth) for n in loaded.nodes}
        known_edges = [(name_key(a), name_key(b)) for a, b in loaded.edges]
        state = ExtendState(
            concept_key=name_key(loaded.parent_name),
            steps=loaded.depth,
            max_nodes=self._max_nodes,
            known=known,
            known_edges=known_edges,
        )
        key_kind: KeyKind | None = None
        prompt_id = model = ""
        drops: Counter[str] = Counter()
        while (concept := state.next_to_expand()) is not None:
            shown = [name for name, _ in known.values()] + [n.name for n in state.nodes.values()]
            answer = await self._gateway.structured(
                Prerequisites,
                PROMPT,
                {
                    "topic": loaded.topic,
                    "concept": concept.name,
                    "known": "\n".join(shown[:KNOWN_NAMES_SHOWN]),
                },
                role="large",
                user_id=user_id,
            )
            prompt_id, model = answer.result.prompt_id, answer.result.model
            # One call on the learner's own key makes the whole extension private: a later
            # instance-key call must never push a learner's concepts into the shared graph.
            if answer.result.learner_key:
                key_kind = "learner"
            elif key_kind is None:
                key_kind = "instance"
            for item in answer.value.prerequisites:
                offer = state.offer(concept.key, item.name, item.description)
                if offer.dropped is not None:
                    drops[offer.dropped] += 1
                if offer.node is not None:
                    node = offer.node
                    await stream.emit(
                        MapNode(
                            ref=node.key,
                            name=node.name,
                            description=node.description,
                            depth=node.depth,
                        )
                    )
                if offer.edge is not None:
                    await stream.emit(MapEdge(src=offer.edge[0], dst=offer.edge[1]))
            await stream.emit(MapProgress(nodes=len(state.nodes), edges=len(state.edges)))
        log.info(
            "extension_generated",
            new_concepts=len(state.nodes),
            edges=len(state.edges),
            drops=dict(drops),
        )
        return _Generated(state, key_kind or "instance", prompt_id, model, drops)

    async def _commit(
        self,
        extension_id: UUID,
        user_id: UUID,
        token: UUID,
        loaded: _Loaded,
        generated: _Generated,
        stream: ExtensionStream,
    ) -> None:
        state = generated.state
        shared = generated.key_kind == "instance"
        # Where each concept sits in the learner's view: the shared concept id, or for a
        # learner-key concept a private id that only this learner's rows use.
        where = {name_key(n.name): n.id for n in loaded.nodes}
        if shared:
            for node in state.nodes.values():
                ref = await self._concepts.ensure_concept(
                    node.name,
                    node.description,
                    prompt_id=generated.prompt_id,
                    model=generated.model,
                )
                where[node.key] = ref.id
        else:
            for node in state.nodes.values():
                where[node.key] = new_id()

        refused: list[tuple[str, str]] = []
        if shared:
            now = self._clock()
            async with self._content_db.content_tx() as uow:
                await uow.lock_graph()
                resolved = {
                    key: await resolve_concept(uow.session, cid) for key, cid in where.items()
                }
                for src, dst in state.edges:
                    outcome = await add_edge(
                        uow,
                        src=resolved[src],
                        dst=resolved[dst],
                        edge_type="prerequisite_of",
                        now=now,
                    )
                    if outcome == "dropped_cycle":
                        refused.append((src, dst))
                where = resolved

        kept = [edge for edge in state.edges if edge not in refused]
        names = {name_key(n.name): n.name for n in loaded.nodes}
        names.update({node.key: node.name for node in state.nodes.values()})
        now = self._clock()
        async with self._database.user_tx(user_id) as uow:
            if not await extensions.held(uow.session, extension_id, token):
                raise LeaseLostError
            for position, node in enumerate(state.nodes.values()):
                await extensions.insert_node(
                    uow.session,
                    extension_id=extension_id,
                    user_id=user_id,
                    node_id=where[node.key],
                    concept_id=where[node.key] if shared else None,
                    name=node.name,
                    description=node.description,
                    depth=node.depth,
                    position=position,
                )
            for src, dst in kept:
                await extensions.insert_edge(
                    uow.session,
                    extension_id=extension_id,
                    user_id=user_id,
                    src=where[src],
                    dst=where[dst],
                )
            finished = await extensions.finish(
                uow.session,
                extension_id=extension_id,
                token=token,
                status="done",
                key_kind=generated.key_kind,
                prompt_id=generated.prompt_id or None,
                model=generated.model or None,
                error_code=None,
                now=now,
            )
            if not finished:
                raise LeaseLostError
        dropped = [*state.dropped_edges, *refused]
        await stream.end(
            MapDone(
                base_map_id=loaded.base_map_id,
                nodes=len(state.nodes),
                edges=len(kept),
                dropped_edges=[
                    DroppedEdge(src=names[s], dst=names[d], reason="cycle") for s, d in dropped
                ],
            )
        )
        log.info(
            "extension_done",
            extension_id=str(extension_id),
            key_kind=generated.key_kind,
            nodes=len(state.nodes),
            edges=len(kept),
            dropped=len(dropped),
        )

    async def _fail(
        self,
        extension_id: UUID,
        user_id: UUID,
        token: UUID,
        code: FailureCode,
        stream: ExtensionStream,
    ) -> None:
        async with self._database.user_tx(user_id) as uow:
            changed = await extensions.finish(
                uow.session,
                extension_id=extension_id,
                token=token,
                status="failed",
                key_kind=None,
                prompt_id=None,
                model=None,
                error_code=code,
                now=self._clock(),
            )
        if changed:
            await stream.end(MapFailed(code=code))

    async def _release(self, extension_id: UUID, user_id: UUID, token: UUID) -> None:
        async with self._database.user_tx(user_id) as uow:
            await extensions.release(uow.session, extension_id, token, self._clock())
