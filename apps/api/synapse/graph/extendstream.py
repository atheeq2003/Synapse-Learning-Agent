"""Serving an extension's progress as server-sent events.

`open` runs in the request's unit of work: it checks the topic and the extension are the caller's
and that the extension belongs to the topic's map. `frames` is the response body. While the worker
runs, its events come from the Redis Stream `syn:mapextend:{id}`. On every quiet tick the row is
read again, so a request whose worker has gone (its lease ran out) ends with `map.failed`, and an
extension that finished without its last event still ends. The client reloads the topic's map
when `map.done` arrives; the stored nodes and edges come from there.
"""

import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import structlog
from opentelemetry import trace
from pydantic import ValidationError
from redis.asyncio import Redis

from synapse.errors import NotFoundError
from synapse.graph import builds, extensions, topics
from synapse.graph.core.events import (
    FailureCode,
    MapDone,
    MapEvent,
    MapFailed,
    extension_stream_key,
    parse_event,
)
from synapse.graph.core.sse import FIRST_ENTRY, comment, frame, parse_last_event_id
from synapse.graph.errors import TopicNotResolvedError
from synapse.graph.service import resolve_concept
from synapse.platform.db import Database, UnitOfWork
from synapse.platform.signed_in import SignedInCheck

log = structlog.get_logger("synapse.graph")
tracer = trace.get_tracer("synapse.graph")

PING_SECONDS: Final = 15.0
READ_TIMEOUT_SECONDS: Final = PING_SECONDS + 15.0
BATCH: Final = 100


@dataclass(frozen=True, slots=True)
class Plan:
    user_id: UUID
    extension_id: UUID
    cursor: str


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


class ExtensionStreamer:
    def __init__(
        self,
        database: Database,
        redis: Redis,
        *,
        ping_seconds: float = PING_SECONDS,
        clock: Callable[[], float] = time.perf_counter,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._database = database
        self._redis = redis
        self._ping = ping_seconds
        self._clock = clock
        self._now = now

    async def open(
        self,
        uow: UnitOfWork,
        *,
        topic_id: UUID,
        extension_id: UUID,
        last_event_id: str | None = None,
    ) -> Plan:
        """Check the caller owns the topic and the extension, and that the extension is on the
        topic's own map. Raises `NotFoundError` otherwise."""
        with tracer.start_as_current_span("graph.extension_stream.open"):
            topic = await topics.get(uow.session, topic_id, uow.scope.user_id)
            if topic is None:
                raise NotFoundError
            if topic.concept_id is None:
                raise TopicNotResolvedError
            base_map_id = await builds.find_base_map(
                uow.session, await resolve_concept(uow.session, topic.concept_id)
            )
            row = await extensions.row(uow.session, extension_id)
            if row is None or base_map_id is None or row.base_map_id != base_map_id:
                raise NotFoundError
            last = parse_last_event_id(last_event_id)
            return Plan(uow.scope.user_id, extension_id, last or FIRST_ENTRY)

    async def frames(
        self, plan: Plan, *, started: float, signed_in: SignedInCheck
    ) -> AsyncIterator[str]:
        """The response body. The first thing out is a comment, before any lookup."""
        yield comment("connected")
        async for chunk in self._run(plan, signed_in):
            yield chunk

    async def _run(self, plan: Plan, signed_in: SignedInCheck) -> AsyncIterator[str]:
        key = extension_stream_key(plan.extension_id)
        cursor = plan.cursor
        while True:
            if not await signed_in():
                log.info("extension_stream_closed", reason="signed_out")
                return
            batch, cursor = await self._read(key, cursor, block_ms=max(1, int(self._ping * 1000)))
            if batch:
                for entry_id, event in batch:
                    yield frame(event.type, event.model_dump_json(), entry_id)
                    if isinstance(event, MapDone | MapFailed):
                        return
                continue
            yield comment("ping")
            state = await self._row(plan)
            if state is None or state.status == "failed":
                yield await self._final(plan, state, failed_code=None)
                return
            if state.status == "done":
                # The last event may not have reached Redis: send the end from the row.
                batch, cursor = await self._read(key, cursor, block_ms=None)
                if not batch:
                    yield await self._final(plan, state, failed_code=None)
                    return
                for entry_id, event in batch:
                    yield frame(event.type, event.model_dump_json(), entry_id)
                    if isinstance(event, MapDone | MapFailed):
                        return
                continue
            if state.lease_until < self._now():
                # Nobody is working on it any more and it will never finish.
                log.warning("extension_stream_lease_expired", extension_id=str(plan.extension_id))
                yield await self._final(plan, state, failed_code="lease_expired")
                return

    async def _final(
        self,
        plan: Plan,
        state: extensions.ExtensionRow | None,
        *,
        failed_code: FailureCode | None,
    ) -> str:
        """The last frame, from the row: `map.done` for a finished extension, else `map.failed`."""
        event: MapEvent
        if state is not None and state.status == "done" and failed_code is None:
            async with self._database.user_tx(plan.user_id) as uow:
                nodes, edges = await extensions.counts(uow.session, plan.extension_id)
            event = MapDone(
                base_map_id=state.base_map_id, nodes=nodes, edges=edges, dropped_edges=[]
            )
        else:
            code: FailureCode = failed_code or "generation_failed"
            if failed_code is None and state is not None and state.error_code is not None:
                code = _failure_code(state.error_code)
            event = MapFailed(code=code)
        return frame(event.type, event.model_dump_json(), None)

    async def _row(self, plan: Plan) -> extensions.ExtensionRow | None:
        async with self._database.user_tx(plan.user_id) as uow:
            return await extensions.row(uow.session, plan.extension_id)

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
                body = data.get(b"data", data.get("data"))
                try:
                    batch.append((cursor, parse_event(_text(body))))
                except (ValidationError, TypeError):
                    log.warning("extension_stream_entry_skipped", entry_id=cursor)
        return batch, cursor


def _failure_code(value: str) -> FailureCode:
    try:
        return MapFailed.model_validate({"code": value}).code
    except ValidationError:
        return "generation_failed"
