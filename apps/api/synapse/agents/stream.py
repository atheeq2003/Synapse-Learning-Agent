"""A run's Redis Stream: the writer the job uses, the request text handoff, and the
server-sent reader the route streams.

The run row is the truth. The stream is what the learner watches as it happens. A reader that
connects late reads from the start; a reconnect sends `Last-Event-ID` and gets only what came
after it. When the stream has gone (its hour ran out), the reader sends a snapshot built from the
row: the route, the answer and the stop, without entry ids. A run that ended is never waited for.
"""

import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, cast
from uuid import UUID

import structlog
from opentelemetry import trace
from pydantic import ValidationError
from redis.asyncio import Redis

from synapse.agents import service
from synapse.agents.core import run as rules
from synapse.agents.core.events import (
    FIRST_ENTRY,
    AgentEvent,
    AgentResult,
    AgentRoute,
    AgentStopped,
    SpecialistName,
    comment,
    encode,
    frame,
    parse_event,
    parse_last_event_id,
    request_key,
    stream_key,
)
from synapse.agents.core.stops import StopReason
from synapse.agents.repository import RunRow
from synapse.platform.db import Database, UnitOfWork
from synapse.platform.signed_in import SignedInCheck

log = structlog.get_logger("synapse.agents")
tracer = trace.get_tracer("synapse.agents")

PING_SECONDS: Final = 15.0
READ_TIMEOUT_SECONDS: Final = PING_SECONDS + 15.0  # a blocking read outlasts one ping
BATCH: Final = 100
MAX_ENTRIES: Final = 1000  # approximate cap on one run's stream length


def _text(value: object) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


class RunStream:
    """The writer: one run's events, appended to its stream in order."""

    def __init__(self, redis: Redis, run_id: UUID) -> None:
        self._redis = redis
        self._key = stream_key(run_id)

    async def emit(self, event: AgentEvent) -> str:
        entry = await self._redis.xadd(
            self._key,
            {"type": event.type, "data": encode(event)},
            maxlen=MAX_ENTRIES,
            approximate=True,
        )
        return _text(entry)

    async def end(self) -> None:
        """Keep the stream for an hour after the run ends, then let Redis drop it."""
        await self._redis.expire(self._key, rules.STREAM_TTL_SECONDS)


async def put_request(redis: Redis, run_id: UUID, text: str) -> None:
    """Hold the request text until the worker takes it. It is never written to the database: the
    worker reads it once, and it expires on its own if no worker does."""
    await redis.set(request_key(run_id), text, ex=rules.REQUEST_TTL_SECONDS)


async def take_request(redis: Redis, run_id: UUID) -> str | None:
    """The request text, removed from Redis as it is read. None when it expired or was taken."""
    value = await redis.getdel(request_key(run_id))
    return None if value is None else _text(value)


def snapshot_events(row: RunRow) -> list[AgentEvent]:
    """What a reader sends from the row alone: the route, the answer and, once ended, the stop."""
    events: list[AgentEvent] = []
    route = rules.route_from_text(row.route) if row.route != rules.ROUTE_PENDING else None
    if route is not None:
        events.append(AgentRoute(route=list(route)))
    if row.answer is not None and route and row.answer_specialist is not None:
        specialist = cast(SpecialistName, row.answer_specialist)
        events.append(AgentResult(specialist=specialist, text=row.answer))
    if row.status == service.FINISHED and row.stop_reason is not None:
        unroutable = row.stop_reason == StopReason.UNROUTABLE.value
        events.append(
            AgentStopped(
                stop_reason=StopReason(row.stop_reason),
                cancelled=row.cancelled,
                steps=row.steps,
                message=row.answer if unroutable else None,
            )
        )
    return events


@dataclass(frozen=True, slots=True)
class Plan:
    """What to send. `snapshot`: the row only, no entry ids. `drain`: the stream as it is now, then
    stop. `live`: the stream as it grows, until the stop or until the row says the run ended."""

    kind: str
    run_id: UUID
    cursor: str
    user_id: UUID
    row: RunRow
    resumed: bool  # the client sent `Last-Event-ID`


class AgentStreamer:
    def __init__(
        self,
        database: Database,
        redis: Redis,
        *,
        ping_seconds: float = PING_SECONDS,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._database = database
        self._redis = redis
        self._ping = ping_seconds
        self._now = now
        self._clock = clock

    async def open(
        self, uow: UnitOfWork, *, run_id: UUID, last_event_id: str | None = None
    ) -> Plan:
        """Decide what to send. Raises `NotFoundError` for a run that is not the caller's."""
        with tracer.start_as_current_span("agents.stream.open"):
            row = await service.state(uow, run_id)
            last = parse_last_event_id(last_event_id)
            has_stream = bool(await self._redis.exists(stream_key(run_id)))
            ended = row.status == service.FINISHED
            cursor = last or FIRST_ENTRY
            user_id = uow.scope.user_id
            if ended and not has_stream:
                return Plan("snapshot", run_id, cursor, user_id, row, resumed=last is not None)
            kind = "drain" if ended else "live"
            return Plan(kind, run_id, cursor, user_id, row, resumed=last is not None)

    async def frames(self, plan: Plan, *, signed_in: SignedInCheck) -> AsyncIterator[str]:
        """The response body. The first line out is a comment, before any read. A live stream ends
        when the caller's session stops working, not only when the run does."""
        yield comment("connected")
        if plan.kind == "snapshot":
            for event in snapshot_events(plan.row):
                yield frame(event.type, encode(event))
            return
        stopped, cursor = False, plan.cursor
        if plan.kind == "drain":
            batch, cursor = await self._read(plan.run_id, cursor, block_ms=None)
            for entry_id, event in batch:
                yield frame(event.type, encode(event), entry_id)
                stopped = stopped or isinstance(event, AgentStopped)
            if not stopped and not plan.resumed:
                for event in snapshot_events(plan.row):
                    if isinstance(event, AgentStopped):
                        yield frame(event.type, encode(event))
            return
        while True:
            if not await signed_in():
                log.info("agent_stream_closed", reason="signed_out")
                return
            batch, cursor = await self._read(
                plan.run_id, cursor, block_ms=max(1, int(self._ping * 1000))
            )
            if not batch:
                yield comment("ping")
                if await self._ended(plan.user_id, plan.run_id):
                    # The row says the run ended: send what the stream still holds, then stop.
                    rest, cursor = await self._read(plan.run_id, cursor, block_ms=None)
                    for entry_id, event in rest:
                        yield frame(event.type, encode(event), entry_id)
                        stopped = stopped or isinstance(event, AgentStopped)
                    if not stopped and not plan.resumed:
                        row = await self._row(plan.user_id, plan.run_id)
                        for event in snapshot_events(row):
                            if isinstance(event, AgentStopped):
                                yield frame(event.type, encode(event))
                    return
                continue
            for entry_id, event in batch:
                yield frame(event.type, encode(event), entry_id)
                if isinstance(event, AgentStopped):
                    return

    async def _read(
        self, run_id: UUID, cursor: str, *, block_ms: int | None
    ) -> tuple[list[tuple[str, AgentEvent]], str]:
        """The parsed entries after `cursor` and the last id read. An entry that does not parse is
        skipped but still moves the cursor, so it is never read twice."""
        found = await self._redis.xread({stream_key(run_id): cursor}, count=BATCH, block=block_ms)
        batch: list[tuple[str, AgentEvent]] = []
        for _, entries in found or ():
            for entry_id, data in entries:
                cursor = _text(entry_id)
                body = data.get(b"data", data.get("data"))
                try:
                    batch.append((cursor, parse_event(_text(body))))
                except (ValidationError, TypeError):
                    log.warning("agent_stream_entry_skipped")
        return batch, cursor

    async def _ended(self, user_id: UUID, run_id: UUID) -> bool:
        return (await self._row(user_id, run_id)).status == service.FINISHED

    async def _row(self, user_id: UUID, run_id: UUID) -> RunRow:
        async with self._database.user_tx(user_id) as uow:
            return await service.state(uow, run_id)
