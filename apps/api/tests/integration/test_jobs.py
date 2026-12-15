"""Celery plumbing: the messages sent, and worker spans joining the request's trace."""

import json
import threading
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from celery import Celery, Task
from celery.contrib.testing.worker import start_worker
from opentelemetry import trace
from redis import Redis as SyncRedis
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from structlog.contextvars import bind_contextvars, clear_contextvars

from synapse.graph.mapbuild import MapBuilder
from synapse.platform.db import ContentDatabase
from synapse.platform.jobs import (
    AGENT_QUEUE,
    AGENT_RUN_TASK,
    DEFAULT_QUEUE,
    MAP_BUILD_TASK,
    MAP_QUEUE,
    TRACEPARENT,
    build_celery,
    send,
    trace_headers,
)
from synapse.worker.handlers import handle_map_build
from tests.integration.conftest import Stack
from tests.telemetry import memory_spans

pytestmark = [pytest.mark.integration]

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
TRACEPARENT_VALUE = f"00-{TRACE_ID}-b7ad6b7169203331-01"


@pytest.fixture
def celery_app(stack: Stack) -> Iterator[Celery]:
    app = build_celery(stack.settings())
    broker = SyncRedis.from_url(stack.redis_url)
    broker.delete(MAP_QUEUE, DEFAULT_QUEUE)
    yield app
    broker.delete(MAP_QUEUE, DEFAULT_QUEUE)
    broker.close()
    app.close()


def queued(stack: Stack, queue: str) -> list[dict[str, Any]]:
    broker = SyncRedis.from_url(stack.redis_url)
    try:
        return [json.loads(raw) for raw in broker.lrange(queue, 0, -1)]  # type: ignore[union-attr]
    finally:
        broker.close()


def test_the_app_is_configured_for_late_acks_and_two_queues(celery_app: Celery) -> None:
    conf = celery_app.conf
    assert conf.task_acks_late is True
    assert conf.task_reject_on_worker_lost is True
    assert conf.worker_prefetch_multiplier == 1
    assert conf.task_routes == {
        MAP_BUILD_TASK: {"queue": MAP_QUEUE},
        AGENT_RUN_TASK: {"queue": AGENT_QUEUE},
    }
    assert conf.task_default_queue == DEFAULT_QUEUE
    assert sorted(entry["task"] for entry in conf.beat_schedule.values()) == [
        "synapse.audit.purge",
        "synapse.sweep",
    ]


def test_a_message_carries_only_the_row_id_and_the_trace_headers(
    stack: Stack, celery_app: Celery
) -> None:
    row_id = uuid4()
    send(
        celery_app,
        MAP_BUILD_TASK,
        row_id,
        queue=MAP_QUEUE,
        traceparent=TRACEPARENT_VALUE,
        request_id="req-9",
    )
    (message,) = queued(stack, MAP_QUEUE)
    assert message["headers"]["task"] == MAP_BUILD_TASK
    assert message["headers"][TRACEPARENT] == TRACEPARENT_VALUE
    assert message["headers"]["request_id"] == "req-9"
    assert message["headers"]["argsrepr"] == repr([str(row_id)])
    assert queued(stack, DEFAULT_QUEUE) == []


def test_trace_headers_hold_the_current_trace_and_request_id(stack: Stack) -> None:
    memory_spans(stack.settings())  # sets up the tracer provider
    tracer = trace.get_tracer("test")
    clear_contextvars()
    bind_contextvars(request_id="req-1")
    try:
        with tracer.start_as_current_span("request") as span:
            headers = trace_headers()
            trace_id = f"{span.get_span_context().trace_id:032x}"
    finally:
        clear_contextvars()
    assert headers["request_id"] == "req-1"
    assert headers[TRACEPARENT].split("-")[1] == trace_id


def test_a_running_worker_sees_the_trace_header_on_the_task(
    stack: Stack, celery_app: Celery
) -> None:
    seen: list[str | None] = []
    done = threading.Event()

    @celery_app.task(bind=True, name="synapse.test.probe")  # type: ignore[untyped-decorator]
    def probe(self: Task, row_id: str) -> None:
        seen.append(getattr(self.request, TRACEPARENT, None))
        done.set()

    celery_app.conf.task_routes = {"synapse.test.probe": {"queue": MAP_QUEUE}}
    with start_worker(
        celery_app, queues=[MAP_QUEUE], pool="solo", perform_ping_check=False, shutdown_timeout=30
    ):
        send(
            celery_app,
            "synapse.test.probe",
            uuid4(),
            queue=MAP_QUEUE,
            traceparent=TRACEPARENT_VALUE,
            request_id=None,
        )
        assert done.wait(timeout=30)
    assert seen == [TRACEPARENT_VALUE]


class _Probe:
    """Stands in for a MapBuilder: records the trace the handler made current."""

    def __init__(self) -> None:
        self.trace_ids: list[int] = []

    async def run(self, build_id: UUID) -> str:
        self.trace_ids.append(trace.get_current_span().get_span_context().trace_id)
        return "done"


@pytest.fixture
async def content(stack: Stack) -> AsyncIterator[ContentDatabase]:
    database = ContentDatabase(stack.content_url)
    yield database
    await database.dispose()


@pytest.mark.anyio
async def test_worker_spans_join_the_trace_of_the_request_that_made_the_job(stack: Stack) -> None:
    spans = memory_spans(stack.settings())
    probe = _Probe()
    outcome = await handle_map_build(
        probe,  # type: ignore[arg-type]
        uuid4(),
        {TRACEPARENT: TRACEPARENT_VALUE},
    )
    assert outcome == "done"
    finished = {s.name: s for s in spans.get_finished_spans()}
    worker = finished["worker.map_build"]
    assert f"{worker.context.trace_id:032x}" == TRACE_ID
    assert probe.trace_ids == [int(TRACE_ID, 16)]


@pytest.mark.anyio
async def test_the_builders_own_spans_are_in_the_same_trace(stack: Stack) -> None:
    spans = memory_spans(stack.settings())
    content = ContentDatabase(stack.content_url)
    redis = Redis.from_url(stack.redis_url)
    try:
        # A real builder on a build id that does not exist: it claims nothing and returns early,
        # but its span is still opened under the worker's.
        builder = MapBuilder(
            content_db=content,
            redis=redis,
            gateway=None,  # type: ignore[arg-type]
            concepts=None,  # type: ignore[arg-type]
            clock=lambda: datetime.now(UTC),
            max_depth=2,
            max_nodes=5,
        )
        assert await handle_map_build(builder, uuid4(), {TRACEPARENT: TRACEPARENT_VALUE}) == (
            "skipped"
        )
    finally:
        await redis.aclose()
        await content.dispose()
    by_name = {s.name: s for s in spans.get_finished_spans()}
    assert f"{by_name['map_build.run'].context.trace_id:032x}" == TRACE_ID
    assert by_name["map_build.run"].parent.span_id == by_name["worker.map_build"].context.span_id  # type: ignore[union-attr]


@pytest.mark.anyio
async def test_the_scheduler_role_can_log_in_but_holds_no_special_powers(stack: Stack) -> None:
    engine = create_async_engine(stack.admin_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            row = (
                await connection.execute(
                    text(
                        "SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole"
                        " FROM pg_roles WHERE rolname = 'synapse_sched'"
                    )
                )
            ).one()
    finally:
        await engine.dispose()
    assert tuple(row) == (True, False, False, False, False)
