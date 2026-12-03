"""The base-map build worker (AD-10): generate, check, stream, commit once, fenced by a lease.

One `MapBuilder.run(build_id)` takes a `running` build row, expands the topic level by level with
the `large` role, and sends every accepted node and edge to the Redis Stream as it is accepted.
No transaction is open while the model answers or a stream write waits. The commit is one
transaction under the graph-write lock that first checks the worker still owns an unexpired
lease, so a worker that slept through its lease stores nothing. Concepts are created just before
(through `ConceptWriter`, which needs the model); the base map, its nodes and edges only inside
the commit. `sweep_expired` fails builds whose lease ran out.
"""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace
from redis.asyncio import Redis
from redis.exceptions import RedisError

from synapse.budget.service import BreakerOpenError, BudgetExceededError
from synapse.errors import DomainError
from synapse.graph import builds
from synapse.graph.core.build import BuildState, Prerequisites
from synapse.graph.core.events import (
    DroppedEdge,
    FailureCode,
    MapDone,
    MapEdge,
    MapEvent,
    MapFailed,
    MapNode,
    MapProgress,
    fields,
    stream_key,
)
from synapse.graph.core.policy import POLICY_VERSION
from synapse.graph.service import ConceptWriter, add_edge, resolve_concept
from synapse.platform.db import ContentDatabase, SchedDatabase
from synapse.platform.ids import new_id
from synapse.platform.llm.errors import LlmError
from synapse.platform.llm.gateway import LlmGateway

log = structlog.get_logger("synapse.graph")
tracer = trace.get_tracer("synapse.graph")

PROMPT: Final = "map_prerequisites@v1"
LEASE_SECONDS: Final = 30.0
RENEW_SECONDS: Final = 10.0
STREAM_TTL_SECONDS: Final = 3600
KNOWN_NAMES_SHOWN: Final = 60
SWEEP_BATCH: Final = 100
DEADLINE_SECONDS: Final = 600.0
# A build handed back for a retry keeps its slot this long, so the sweeper does not fail it
# while the retry backs off.
RETRY_GRACE: Final = timedelta(minutes=5)

Outcome = Literal["done", "failed", "skipped", "lease_lost"]


class LeaseLostError(Exception):
    """The worker no longer owns the build's lease, so it must store nothing."""


class BuildDeadlineError(Exception):
    """The build ran past its deadline (a stuck model or stream call holds the topic's slot)."""


@dataclass(frozen=True, slots=True)
class MapCommitted:
    """What an after-commit hook is told about a new base map."""

    build_id: UUID
    base_map_id: UUID
    root_concept_id: UUID
    nodes: int
    edges: int


AfterCommit = Callable[[MapCommitted], Awaitable[None]]


class BuildStream:
    """One build's Redis Stream: append events, then let the stream expire an hour after the end."""

    def __init__(self, redis: Redis, build_id: UUID) -> None:
        self._redis = redis
        self._key = stream_key(build_id)

    async def emit(self, event: MapEvent) -> None:
        await self._redis.xadd(self._key, fields(event))  # type: ignore[arg-type]

    async def end(self, event: MapDone | MapFailed) -> None:
        """Append the last event. The database row is the truth, so a Redis outage here is logged
        and not raised: it must not undo a commit, turn a finished build into a retry, or stop a
        sweep half way."""
        try:
            await self.emit(event)
            await self._redis.expire(self._key, STREAM_TTL_SECONDS)
        except RedisError as error:
            log.warning("map_stream_end_failed", type=event.type, error=type(error).__name__)


@dataclass(frozen=True, slots=True)
class _Generated:
    state: BuildState
    prompt_id: str
    model: str
    drops: Counter[str]


def _failure_code(error: Exception) -> FailureCode:
    if isinstance(error, BreakerOpenError):
        return "breaker_open"
    if isinstance(error, BudgetExceededError):
        return "budget_exceeded"
    return "generation_failed"


class MapBuilder:
    def __init__(
        self,
        *,
        content_db: ContentDatabase,
        redis: Redis,
        gateway: LlmGateway,
        concepts: ConceptWriter,
        clock: Callable[[], datetime],
        max_depth: int,
        max_nodes: int,
        after_commit: Sequence[AfterCommit] = (),
        lease_seconds: float = LEASE_SECONDS,
        renew_seconds: float = RENEW_SECONDS,
        deadline_seconds: float = DEADLINE_SECONDS,
        transient: tuple[type[Exception], ...] = (),
    ) -> None:
        self._content_db = content_db
        self._redis = redis
        self._gateway = gateway
        self._concepts = concepts
        self._clock = clock
        self._max_depth = max_depth
        self._max_nodes = max_nodes
        self._after_commit = list(after_commit)
        self._lease = timedelta(seconds=lease_seconds)
        self._renew_every = renew_seconds
        self._deadline = deadline_seconds
        self._transient = transient

    def on_commit(self, hook: AfterCommit) -> None:
        """Later stories register what should happen when a new base map has been committed."""
        self._after_commit.append(hook)

    async def run(self, build_id: UUID) -> Outcome:
        """Do one build. Does nothing when the row is done, failed or held by a live lease.

        A passing infrastructure error (`transient`) hands the row back and re-raises, so the
        task's retry can take it; any other unexpected error fails the build and re-raises.
        """
        token = new_id()
        with tracer.start_as_current_span("map_build.run"):
            now = self._clock()
            async with self._content_db.content_tx() as uow:
                claimed = await builds.claim(uow.session, build_id, token, now + self._lease, now)
            if claimed is None:
                log.info("map_build_skipped", build_id=str(build_id))
                return "skipped"
            stream = BuildStream(self._redis, build_id)
            try:
                committed = await self._guarded(build_id, token, claimed, stream)
            except LeaseLostError:
                log.warning("map_build_lease_lost", build_id=str(build_id))
                return "lease_lost"
            except (LlmError, DomainError, BuildDeadlineError) as error:
                await self._fail(build_id, token, _failure_code(error), stream)
                log.warning("map_build_failed", build_id=str(build_id), error=type(error).__name__)
                return "failed"
            except self._transient as error:
                await self._release(build_id, token)
                log.warning(
                    "map_build_released", build_id=str(build_id), error=type(error).__name__
                )
                raise
            except Exception:
                await self._fail(build_id, token, "generation_failed", stream)
                raise
            await self._after(committed)
            return "done"

    async def _guarded(
        self, build_id: UUID, token: UUID, claimed: builds.Claimed, stream: BuildStream
    ) -> MapCommitted:
        """Run the build while a second task renews the lease; stop the build if renewal fails.

        A renewal that fails with an error re-raises that error (a passing database error is not
        a lost lease); a lease that is simply gone raises `LeaseLostError`; a build still running
        at its deadline raises `BuildDeadlineError`.
        """
        renewer = asyncio.create_task(self._keep_lease(build_id, token))
        work = asyncio.create_task(self._build(build_id, token, claimed, stream))
        try:
            done, _ = await asyncio.wait(
                {work, renewer}, timeout=self._deadline, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                raise BuildDeadlineError
            if work not in done:
                if (error := renewer.exception()) is not None:
                    raise error
                raise LeaseLostError
            return work.result()
        finally:
            for task in (work, renewer):
                task.cancel()
            await asyncio.gather(work, renewer, return_exceptions=True)

    async def _keep_lease(self, build_id: UUID, token: UUID) -> None:
        """Push the lease out every `renew_seconds`; return (so the build stops) if it is lost."""
        while True:
            await asyncio.sleep(self._renew_every)
            now = self._clock()
            async with self._content_db.content_tx() as uow:
                if not await builds.renew(uow.session, build_id, token, now + self._lease, now):
                    return

    async def _build(
        self, build_id: UUID, token: UUID, claimed: builds.Claimed, stream: BuildStream
    ) -> MapCommitted:
        with tracer.start_as_current_span("map_build.generate"):
            generated = await self._generate(claimed.name, stream)
        with tracer.start_as_current_span("map_build.commit"):
            return await self._commit(build_id, token, claimed, generated, stream)

    async def _generate(self, root_name: str, stream: BuildStream) -> _Generated:
        state = BuildState(root_name, self._max_depth, self._max_nodes)
        root = state.root
        await stream.emit(MapNode(ref=root.key, name=root.name, description="", depth=0))
        prompt_id = model = ""
        drops: Counter[str] = Counter()
        while not state.full and (concept := state.next_to_expand()) is not None:
            known = [n.name for n in list(state.nodes.values())[:KNOWN_NAMES_SHOWN]]
            answer = await self._gateway.structured(
                Prerequisites,
                PROMPT,
                {
                    "topic": root_name,
                    "concept": concept.name,
                    "known": "\n".join(known),
                },
                shared=True,
            )
            prompt_id, model = answer.result.prompt_id, answer.result.model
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
        if not prompt_id:
            # The cap left no room to ask anything; the record still names the prompt in use.
            prompt_id, model = PROMPT, "none"
        return _Generated(state, prompt_id, model, drops)

    async def _commit(
        self,
        build_id: UUID,
        token: UUID,
        claimed: builds.Claimed,
        generated: _Generated,
        stream: BuildStream,
    ) -> MapCommitted:
        state = generated.state
        ids: dict[str, UUID] = {state.root.key: claimed.concept_id}
        for node in state.nodes.values():
            if node.key not in ids:
                ref = await self._concepts.ensure_concept(
                    node.name,
                    node.description,
                    prompt_id=generated.prompt_id,
                    model=generated.model,
                )
                ids[node.key] = ref.id
        names = {node.key: node.name for node in state.nodes.values()}
        now = self._clock()
        async with self._content_db.content_tx() as uow:
            await uow.lock_graph()
            if not await builds.hold(uow.session, build_id, token, now):
                raise LeaseLostError
            resolved = {key: await resolve_concept(uow.session, cid) for key, cid in ids.items()}
            base_map_id = new_id()
            await builds.insert_base_map(
                uow.session,
                base_map_id=base_map_id,
                root=resolved[state.root.key],
                prompt_id=generated.prompt_id,
                model=generated.model,
                policy_version=POLICY_VERSION,
                now=now,
            )
            stored: set[UUID] = set()
            for node in state.nodes.values():
                concept_id = resolved[node.key]
                if concept_id in stored:  # two names resolved to one concept
                    continue
                await builds.insert_node(
                    uow.session,
                    base_map_id=base_map_id,
                    concept_id=concept_id,
                    depth=node.depth,
                    position=len(stored),
                )
                stored.add(concept_id)
            dropped = list(state.dropped_edges)
            added = 0
            for src, dst in state.edges:
                outcome = await add_edge(
                    uow,
                    src=resolved[src],
                    dst=resolved[dst],
                    edge_type="prerequisite_of",
                    now=now,
                )
                if outcome == "dropped_cycle":
                    dropped.append((src, dst))
                    generated.drops["cycle"] += 1
                elif outcome == "dropped_self":  # two names resolved to one concept
                    generated.drops["self"] += 1
                elif outcome == "added":
                    added += 1
            await builds.mark_done(uow.session, build_id, base_map_id, now)
        committed = MapCommitted(
            build_id, base_map_id, resolved[state.root.key], len(stored), added
        )
        await stream.end(
            MapDone(
                base_map_id=base_map_id,
                nodes=committed.nodes,
                edges=committed.edges,
                dropped_edges=[
                    DroppedEdge(src=names[s], dst=names[d], reason="cycle") for s, d in dropped
                ],
            )
        )
        log.info(
            "map_build_done",
            build_id=str(build_id),
            nodes=committed.nodes,
            edges=committed.edges,
            dropped=len(dropped),
            drops=dict(generated.drops),
        )
        return committed

    async def _fail(
        self,
        build_id: UUID,
        token: UUID,
        code: FailureCode,
        stream: BuildStream,
    ) -> None:
        async with self._content_db.content_tx() as uow:
            changed = await builds.mark_failed(uow.session, build_id, token, code, self._clock())
        if changed:
            await stream.end(MapFailed(code=code))

    async def _release(self, build_id: UUID, token: UUID) -> None:
        async with self._content_db.content_tx() as uow:
            await builds.release(uow.session, build_id, token, self._clock() + RETRY_GRACE)

    async def _after(self, committed: MapCommitted) -> None:
        for hook in self._after_commit:
            try:
                await hook(committed)
            except Exception as error:  # a hook must never undo or fail a committed map
                log.warning(
                    "map_after_commit_failed",
                    build_id=str(committed.build_id),
                    error=type(error).__name__,
                )


async def sweep_expired(
    *,
    sched_db: SchedDatabase,
    content_db: ContentDatabase,
    redis: Redis,
    now: datetime,
    limit: int = SWEEP_BATCH,
) -> int:
    """Fail every running build whose lease ran out. Returns how many were failed.

    The scheduler role only finds the ids (AD-22); the content role does the write, and only if
    the row is still expired and running, so a worker that renewed in time is never failed.
    """
    with tracer.start_as_current_span("map_build.sweep"):
        async with sched_db.system_tx() as system:
            ids = await builds.expired_ids(system.session, now, limit)
        failed = 0
        for build_id in ids:
            async with content_db.content_tx() as uow:
                changed = await builds.fail_expired(uow.session, build_id, now)
            if changed:
                await BuildStream(redis, build_id).end(MapFailed(code="lease_expired"))
                failed += 1
                log.info("map_build_expired", build_id=str(build_id))
    return failed


__all__ = ["BuildDeadlineError", "LeaseLostError", "MapBuilder", "MapCommitted", "sweep_expired"]
