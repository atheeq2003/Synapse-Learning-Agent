"""The worker's plain async handlers and the stream's last write, with no database."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
import structlog
from redis.exceptions import ConnectionError as RedisConnectionError

from synapse.graph.core.events import MapFailed
from synapse.graph.mapbuild import BuildStream
from synapse.platform.jobs import REQUEST_ID
from synapse.worker import handlers

pytestmark = pytest.mark.anyio


class SpyBuilder:
    def __init__(self) -> None:
        self.seen: dict[str, Any] = {}

    async def run(self, build_id: Any) -> str:
        self.seen = dict(structlog.contextvars.get_contextvars())
        return "done"


async def test_the_request_id_is_bound_while_the_build_runs_and_cleared_after() -> None:
    spy = SpyBuilder()
    outcome = await handlers.handle_map_build(spy, uuid4(), {REQUEST_ID: "req-42"})  # type: ignore[arg-type]
    assert outcome == "done"
    assert spy.seen[REQUEST_ID] == "req-42"
    assert REQUEST_ID not in structlog.contextvars.get_contextvars()


async def test_a_message_without_a_request_id_binds_nothing() -> None:
    spy = SpyBuilder()
    await handlers.handle_map_build(spy, uuid4(), None)  # type: ignore[arg-type]
    assert REQUEST_ID not in spy.seen


class DownRedis:
    async def xadd(self, *args: Any, **kwargs: Any) -> None:
        raise RedisConnectionError("down")

    async def expire(self, *args: Any, **kwargs: Any) -> None:
        raise RedisConnectionError("down")


async def test_the_last_stream_write_never_raises_when_redis_is_down() -> None:
    stream = BuildStream(DownRedis(), uuid4())  # type: ignore[arg-type]
    await stream.end(MapFailed(code="lease_expired"))


class SpyFiller:
    def __init__(self) -> None:
        self.seen: dict[str, Any] = {}

    async def run(self, fill_id: Any) -> str:
        self.seen = dict(structlog.contextvars.get_contextvars())
        return "done"


async def test_the_request_id_is_bound_while_the_fill_runs_and_cleared_after() -> None:
    spy = SpyFiller()
    outcome = await handlers.handle_question_fill(spy, uuid4(), {REQUEST_ID: "req-7"})  # type: ignore[arg-type]
    assert outcome == "done"
    assert spy.seen[REQUEST_ID] == "req-7"
    assert REQUEST_ID not in structlog.contextvars.get_contextvars()


async def test_the_deletion_handler_binds_the_request_id_and_returns_the_outcome() -> None:
    seen: dict[str, Any] = {}
    asked: list[Any] = []

    async def delete(user_id: Any, now: Any) -> str:
        seen.update(structlog.contextvars.get_contextvars())
        asked.append((user_id, now))
        return "deleted"

    user_id, now = uuid4(), datetime(2026, 12, 5, tzinfo=UTC)
    outcome = await handlers.handle_deletion(delete, user_id, now, {REQUEST_ID: "req-7"})  # type: ignore[arg-type]
    assert outcome == "deleted"
    assert asked == [(user_id, now)]
    assert seen[REQUEST_ID] == "req-7"
    assert REQUEST_ID not in structlog.contextvars.get_contextvars()


async def test_an_extraction_runs_with_the_request_id_of_the_last_writer_bound() -> None:
    seen: dict[str, Any] = {}

    async def extract(extraction_id: Any, now: datetime) -> str:
        seen.update(structlog.contextvars.get_contextvars())
        return "done"

    outcome = await handlers.handle_extraction(
        extract,  # type: ignore[arg-type]
        uuid4(),
        datetime(2026, 12, 5, tzinfo=UTC),
        {REQUEST_ID: "req-writer"},
    )
    assert outcome == "done"
    assert seen[REQUEST_ID] == "req-writer"
    assert REQUEST_ID not in structlog.contextvars.get_contextvars()
