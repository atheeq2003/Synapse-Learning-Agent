"""Serving a topic's map as server-sent events (AD-10).

`open` runs inside the request's unit of work: it checks the topic is the caller's and decides
what to send (a live build's Redis Stream, a map from Postgres, or a failure). `frames` is the
async generator the response streams; it opens only short transactions of its own, none while it
waits on Redis, so a slow client holds no database connection.

A cached map never touches the worker or the model. A live build is read from `0-0` or after
`Last-Event-ID`, with the entry id as the SSE `id`, so a reconnect gets no entry twice. When the
build's stream is gone (its hour ran out) the client gets `map.reset` and a snapshot. The build
row is the truth: on every quiet tick the stream checks it, so a terminal event that never
reached Redis still ends the stream.
"""

import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace
from pydantic import ValidationError
from redis.asyncio import Redis

from synapse.errors import NotFoundError
from synapse.graph import builds, extensions, topics
from synapse.graph.core import calibration
from synapse.graph.core.dedup import name_key
from synapse.graph.core.events import (
    FailureCode,
    MapDone,
    MapEdge,
    MapEvent,
    MapFailed,
    MapNode,
    MapPath,
    MapReset,
    MapStates,
    NodeState,
    parse_event,
    stream_key,
)
from synapse.graph.core.personal_map import (
    BaseMap,
    BaseNode,
    Calibration,
    personal_map,
)
from synapse.graph.core.sse import FIRST_ENTRY, comment, frame, parse_last_event_id
from synapse.graph.errors import TopicNotResolvedError
from synapse.graph.service import resolve_concept
from synapse.learning import service as learning
from synapse.platform.db import Database, UnitOfWork
from synapse.platform.signed_in import SignedInCheck
from synapse.platform.telemetry.metrics import record_first_node

log = structlog.get_logger("synapse.graph")
tracer = trace.get_tracer("synapse.graph")

PING_SECONDS: Final = 15.0
# The Redis client used for blocking reads must wait longer than one block.
READ_TIMEOUT_SECONDS: Final = PING_SECONDS + 15.0
BATCH: Final = 100

PlanKind = Literal["snapshot", "live", "failed"]


@dataclass(frozen=True, slots=True)
class Plan:
    """What to send. `snapshot`: the map in Postgres (`reset` first when the client holds an
    older view). `live`: the build's stream from `cursor`. `failed`: one `map.failed`."""

    kind: PlanKind
    user_id: UUID
    cursor: str
    build_id: UUID | None = None
    base_map_id: UUID | None = None
    reset: bool = False
    code: FailureCode = "generation_failed"
    shown_depth: int | None = None  # the topic's calibrated depth; None: not calibrated yet


def _failure_code(value: str | None) -> FailureCode:
    try:
        return MapFailed.model_validate({"code": value}).code
    except ValidationError:
        return "generation_failed"


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


@dataclass(frozen=True, slots=True)
class _Added:
    """What the learner added to a stored map: the view, its concepts, and its edges by name."""

    view: extensions.ExtensionView
    nodes: list[builds.SnapshotNode]
    edges: list[tuple[str, str]]


class _Writer:
    """Turns events into frames and records the first-node metric once per stream."""

    def __init__(self, started: float, clock: Callable[[], float]) -> None:
        self._started = started
        self._clock = clock
        self._first_node_seen = False

    def event(self, event: MapEvent, entry_id: str | None = None) -> str:
        if isinstance(event, MapNode) and not self._first_node_seen:
            self._first_node_seen = True
            record_first_node(self._clock() - self._started)
        return frame(event.type, event.model_dump_json(), entry_id)


class MapStreamer:
    def __init__(
        self,
        database: Database,
        redis: Redis,
        *,
        ping_seconds: float = PING_SECONDS,
        clock: Callable[[], float] = time.perf_counter,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        max_depth: int = 3,
    ) -> None:
        self._database = database
        self._redis = redis
        self._now = now
        self._max_depth = max_depth
        self._ping = ping_seconds
        self._clock = clock

    async def open(
        self, uow: UnitOfWork, *, topic_id: UUID, last_event_id: str | None = None
    ) -> Plan:
        """Decide what to send. Raises `NotFoundError` for a topic that is not the caller's and
        `TopicNotResolvedError` for one still waiting for a meaning."""
        user_id = uow.scope.user_id
        with tracer.start_as_current_span("graph.map_stream.open"):
            topic = await topics.get(uow.session, topic_id, user_id)
            if topic is None:
                raise NotFoundError
            if topic.concept_id is None:
                raise TopicNotResolvedError
            concept_id = await resolve_concept(uow.session, topic.concept_id)
            last_id = parse_last_event_id(last_event_id)
            latest = await builds.latest_build(uow.session, concept_id)
            base_map_id = await builds.find_base_map(uow.session, concept_id)
            cursor = last_id or FIRST_ENTRY
            if latest is not None and latest.status == "running":
                return Plan(
                    "live", user_id, cursor, build_id=latest.id, shown_depth=topic.shown_depth
                )
            if base_map_id is None:
                code = _failure_code(latest.error_code) if latest is not None else "not_started"
                return Plan("failed", user_id, cursor, code=code)
            if (
                last_id is not None
                and latest is not None
                and latest.base_map_id == base_map_id
                and await self._redis.exists(stream_key(latest.id))
            ):
                # The client saw part of this build and its entries are still there: finish it.
                return Plan(
                    "live", user_id, cursor, build_id=latest.id, shown_depth=topic.shown_depth
                )
            return Plan(
                "snapshot",
                user_id,
                cursor,
                base_map_id=base_map_id,
                reset=last_id is not None,
                shown_depth=topic.shown_depth,
            )

    async def frames(
        self, plan: Plan, *, started: float, signed_in: SignedInCheck
    ) -> AsyncIterator[str]:
        """The response body. The first thing out is a comment, before any lookup. A live build
        ends when the caller's session stops working, not only when the build does."""
        writer = _Writer(started, self._clock)
        yield comment("connected")
        if plan.kind == "failed":
            yield writer.event(MapFailed(code=plan.code))
        elif plan.kind == "snapshot" and plan.base_map_id is not None:
            async for chunk in self._snapshot(plan, plan.base_map_id, writer, reset=plan.reset):
                yield chunk
        elif plan.kind == "live" and plan.build_id is not None:
            async for chunk in self._live(plan, plan.build_id, writer, signed_in):
                yield chunk

    async def _snapshot(
        self, plan: Plan, base_map_id: UUID, writer: _Writer, *, reset: bool
    ) -> AsyncIterator[str]:
        with tracer.start_as_current_span("graph.map_stream.snapshot"):
            async with self._database.user_tx(plan.user_id) as uow:
                nodes, edges, added = await self._gather(uow, plan, base_map_id)
                personal = await self._personal(uow, plan, base_map_id, nodes, edges, added)
        nodes = [*nodes, *added.nodes]
        edges = [*edges, *added.edges]
        if reset:
            yield writer.event(MapReset())
        for node in nodes:
            yield writer.event(
                MapNode(
                    ref=name_key(node.name),
                    name=node.name,
                    description=node.description,
                    depth=node.depth,
                )
            )
        for src, dst in edges:
            yield writer.event(MapEdge(src=name_key(src), dst=name_key(dst)))
        for event in personal or ():
            yield writer.event(event)
        yield writer.event(
            MapDone(base_map_id=base_map_id, nodes=len(nodes), edges=len(edges), dropped_edges=[])
        )

    async def _gather(
        self, uow: UnitOfWork, plan: Plan, base_map_id: UUID
    ) -> tuple[list[builds.SnapshotNode], list[tuple[str, str]], _Added]:
        """The stored map, and what this learner added to it by asking for more depth.
        The additions are the learner's own rows; the map itself is shared."""
        nodes = await builds.snapshot_nodes(uow.session, base_map_id)
        edges = await builds.snapshot_edges(uow.session, base_map_id)
        view = await extensions.view(uow.session, plan.user_id, base_map_id)
        added_nodes = extensions.snapshot_nodes(view)
        names = {n.id: n.name for n in [*nodes, *added_nodes]}
        added_edges = [
            (names[src], names[dst]) for src, dst in view.edges if src in names and dst in names
        ]
        return nodes, edges, _Added(view, added_nodes, added_edges)

    async def _personal(
        self,
        uow: UnitOfWork,
        plan: Plan,
        base_map_id: UUID,
        nodes: list[builds.SnapshotNode],
        edges: list[tuple[str, str]],
        added: _Added,
    ) -> tuple[MapStates, MapPath] | None:
        """The personal view, or None when it cannot be made: the map still streams and ends with
        `map.done`. A savepoint keeps a failed query from poisoning the caller's transaction."""
        try:
            async with uow.session.begin_nested():
                return await self._personal_view(uow, plan, base_map_id, nodes, edges, added)
        except Exception:
            log.exception("map_stream_personal_failed", base_map_id=str(base_map_id))
            return None

    async def _personal_view(
        self,
        uow: UnitOfWork,
        plan: Plan,
        base_map_id: UUID,
        base_nodes: list[builds.SnapshotNode],
        base_edges: list[tuple[str, str]],
        added: _Added,
    ) -> tuple[MapStates, MapPath] | None:
        """The learner's view of a stored map: states, what is hidden, and the learning path.
        The rules are `graph.core.personal_map`; this only gathers its inputs. No model call."""
        with tracer.start_as_current_span("graph.map_stream.personal_map"):
            root_id = await builds.base_map_root(uow.session, base_map_id)
            if root_id is None:  # the id on `map.done` names no stored map: send no view
                log.warning("map_stream_personal_skipped", base_map_id=str(base_map_id))
                return None
            now = self._now()
            nodes = [*base_nodes, *added.nodes]
            states = await learning.states_for(uow, [n.id for n in nodes], now=now)
            flagged = await learning.open_misconceptions(uow, [n.id for n in nodes])
            scores = await learning.scores_for(uow, [n.id for n in nodes], now=now)
            by_name = {n.name: n.id for n in nodes}
            depth = (
                plan.shown_depth
                if plan.shown_depth is not None
                else calibration.default_depth(self._max_depth)
            )
            view = personal_map(
                BaseMap(
                    root_id,
                    [BaseNode(n.id, n.depth, n.position) for n in base_nodes],
                    [
                        (by_name[a], by_name[b])
                        for a, b in base_edges
                        if a in by_name and b in by_name
                    ],
                ),
                added.view.as_private(),
                states,
                Calibration(depth),
                now,
            )
        ref = {n.id: name_key(n.name) for n in nodes}
        return (
            MapStates(
                nodes=[
                    NodeState(
                        ref=ref[v.id],
                        concept_id=v.id,
                        state=v.state,
                        visible=v.visible,
                        revealable=v.revealable,
                        misconception=v.id in flagged,
                        score=scores.get(v.id),
                    )
                    for v in view.nodes
                ],
                known_hidden=view.known_hidden,
            ),
            MapPath(order=[ref[i] for i in view.path]),
        )

    async def _live(
        self, plan: Plan, build_id: UUID, writer: _Writer, signed_in: SignedInCheck
    ) -> AsyncIterator[str]:
        key = stream_key(build_id)
        cursor = plan.cursor
        while True:
            if not await signed_in():
                log.info("map_stream_closed", reason="signed_out")
                return
            batch, cursor = await self._read(key, cursor, block_ms=max(1, int(self._ping * 1000)))
            if not batch:
                yield comment("ping")
                ended = await self._ended(plan.user_id, build_id)
                if ended is None:
                    continue
                batch, cursor = await self._read(key, cursor, block_ms=None)
                if not batch:
                    async for chunk in self._from_row(plan, ended, writer):
                        yield chunk
                    return
            for entry_id, event in batch:
                if isinstance(event, MapDone):
                    # The map is stored now, so the learner's view can be computed from it.
                    async for chunk in self._personal_frames(plan, event.base_map_id, writer):
                        yield chunk
                yield writer.event(event, entry_id)
                if isinstance(event, MapDone | MapFailed):
                    return

    async def _personal_frames(
        self, plan: Plan, base_map_id: UUID, writer: _Writer
    ) -> AsyncIterator[str]:
        async with self._database.user_tx(plan.user_id) as uow:
            nodes, edges, added = await self._gather(uow, plan, base_map_id)
            personal = await self._personal(uow, plan, base_map_id, nodes, edges, added)
        for event in personal or ():
            yield writer.event(event)

    async def _read(
        self, key: str, cursor: str, *, block_ms: int | None
    ) -> tuple[list[tuple[str, MapEvent]], str]:
        """The parsed entries after `cursor` and the id of the last entry seen. An entry that does
        not parse is skipped but still moves the cursor, so it is never read twice."""
        found = await self._redis.xread({key: cursor}, count=BATCH, block=block_ms)
        batch: list[tuple[str, MapEvent]] = []
        for _, entries in found or ():
            for entry_id, data in entries:
                cursor = _text(entry_id)
                body = data.get(b"data", data.get("data"))  # bytes unless the client decodes
                try:
                    batch.append((cursor, parse_event(_text(body))))
                except (ValidationError, TypeError):
                    log.warning("map_stream_entry_skipped", entry_id=cursor)
        return batch, cursor

    async def _ended(self, user_id: UUID, build_id: UUID) -> builds.BuildState | None:
        """The build's row once it is no longer running, else None."""
        async with self._database.user_tx(user_id) as uow:
            state = await builds.build_state(uow.session, build_id)
        return None if state is None or state.status == "running" else state

    async def _from_row(
        self, plan: Plan, state: builds.BuildState, writer: _Writer
    ) -> AsyncIterator[str]:
        log.info("map_stream_from_row", build_id=str(state.id), status=state.status)
        if state.status == "done" and state.base_map_id is not None:
            async for chunk in self._snapshot(plan, state.base_map_id, writer, reset=True):
                yield chunk
        else:
            yield writer.event(MapFailed(code=_failure_code(state.error_code)))
