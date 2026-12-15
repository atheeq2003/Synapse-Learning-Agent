"""What a job does, as plain async functions (the Celery wrappers in `tasks.py` call these).

Each joins the trace carried in the message headers, so a worker's spans sit under the request
that created the job (AD-16).
"""

from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.graph.extendbuild import ExtensionBuilder
from synapse.graph.extendbuild import Outcome as ExtensionOutcome
from synapse.graph.mapbuild import MapBuilder, Outcome
from synapse.learning.questionfill import Outcome as FillOutcome
from synapse.learning.questionfill import QuestionFiller
from synapse.memory.export import Attempt as ExportAttempt
from synapse.memory.extraction import Outcome as ExtractionOutcome
from synapse.memory.reset import Attempt as ResetAttempt
from synapse.memory.service import Outcome as DeletionOutcome
from synapse.platform.jobs import REQUEST_ID, attach_trace, detach_trace
from synapse.tutor.relate.planner import Outcome as RelateOutcome

tracer = trace.get_tracer("synapse.worker")


async def handle_map_build(
    builder: MapBuilder, build_id: UUID, headers: Mapping[str, Any] | None
) -> Outcome:
    token = attach_trace(headers)
    request_id = (headers or {}).get(REQUEST_ID)
    bound = {REQUEST_ID: request_id} if isinstance(request_id, str) and request_id else {}
    try:
        with (
            structlog.contextvars.bound_contextvars(**bound),
            tracer.start_as_current_span("worker.map_build"),
        ):
            return await builder.run(build_id)
    finally:
        detach_trace(token)


async def handle_map_extend(
    builder: ExtensionBuilder, extension_id: UUID, user_id: UUID, headers: Mapping[str, Any] | None
) -> ExtensionOutcome:
    token = attach_trace(headers)
    request_id = (headers or {}).get(REQUEST_ID)
    bound = {REQUEST_ID: request_id} if isinstance(request_id, str) and request_id else {}
    try:
        with (
            structlog.contextvars.bound_contextvars(**bound),
            tracer.start_as_current_span("worker.map_extend"),
        ):
            return await builder.run(extension_id, user_id)
    finally:
        detach_trace(token)


async def handle_question_fill(
    filler: QuestionFiller, fill_id: UUID, headers: Mapping[str, Any] | None
) -> FillOutcome:
    token = attach_trace(headers)
    request_id = (headers or {}).get(REQUEST_ID)
    bound = {REQUEST_ID: request_id} if isinstance(request_id, str) and request_id else {}
    try:
        with (
            structlog.contextvars.bound_contextvars(**bound),
            tracer.start_as_current_span("worker.question_fill"),
        ):
            return await filler.run(fill_id)
    finally:
        detach_trace(token)


async def handle_deletion(
    delete: Callable[[UUID, datetime], Awaitable[DeletionOutcome]],
    user_id: UUID,
    now: datetime,
    headers: Mapping[str, Any] | None,
) -> DeletionOutcome:
    token = attach_trace(headers)
    request_id = (headers or {}).get(REQUEST_ID)
    bound = {REQUEST_ID: request_id} if isinstance(request_id, str) and request_id else {}
    try:
        with (
            structlog.contextvars.bound_contextvars(**bound),
            tracer.start_as_current_span("worker.account_deletion"),
        ):
            return await delete(user_id, now)
    finally:
        detach_trace(token)


async def handle_extraction(
    extract: Callable[[UUID, datetime], Awaitable[ExtractionOutcome]],
    extraction_id: UUID,
    now: datetime,
    headers: Mapping[str, Any] | None,
) -> ExtractionOutcome:
    """Run one memory extraction inside the trace and request id of the request that last wrote
    to the thread (they travel in the message headers, copied from the row)."""
    token = attach_trace(headers)
    request_id = (headers or {}).get(REQUEST_ID)
    bound = {REQUEST_ID: request_id} if isinstance(request_id, str) and request_id else {}
    try:
        with (
            structlog.contextvars.bound_contextvars(**bound),
            tracer.start_as_current_span("worker.memory_extraction"),
        ):
            return await extract(extraction_id, now)
    finally:
        detach_trace(token)


async def handle_relate_plan(
    run: Callable[[UUID, datetime], Awaitable[RelateOutcome]],
    plan_id: UUID,
    now: datetime,
    headers: Mapping[str, Any] | None,
) -> RelateOutcome:
    """Run one relate plan inside the trace and request id of the request that queued it."""
    token = attach_trace(headers)
    request_id = (headers or {}).get(REQUEST_ID)
    bound = {REQUEST_ID: request_id} if isinstance(request_id, str) and request_id else {}
    try:
        with (
            structlog.contextvars.bound_contextvars(**bound),
            tracer.start_as_current_span("worker.relate_plan"),
        ):
            return await run(plan_id, now)
    finally:
        detach_trace(token)


async def handle_agent_run(
    run: Callable[[UUID, UUID], Awaitable[str]],
    run_id: UUID,
    user_id: UUID,
    headers: Mapping[str, Any] | None,
) -> str:
    """Run one agent run inside the trace and request id of the request that started it."""
    token = attach_trace(headers)
    request_id = (headers or {}).get(REQUEST_ID)
    bound = {REQUEST_ID: request_id} if isinstance(request_id, str) and request_id else {}
    try:
        with (
            structlog.contextvars.bound_contextvars(**bound),
            tracer.start_as_current_span("worker.agent_run"),
        ):
            return await run(run_id, user_id)
    finally:
        detach_trace(token)


async def handle_sweep(sweep: Callable[[datetime], Awaitable[int]], now: datetime) -> int:
    with tracer.start_as_current_span("worker.sweep"):
        return await sweep(now)


async def handle_export(
    run: Callable[[UUID, datetime], Awaitable[ExportAttempt]],
    export_id: UUID,
    now: datetime,
    headers: Mapping[str, Any] | None,
) -> ExportAttempt:
    """Build one archive inside the trace and request id of the request that queued it."""
    token = attach_trace(headers)
    request_id = (headers or {}).get(REQUEST_ID)
    bound = {REQUEST_ID: request_id} if isinstance(request_id, str) and request_id else {}
    try:
        with (
            structlog.contextvars.bound_contextvars(**bound),
            tracer.start_as_current_span("worker.export"),
        ):
            return await run(export_id, now)
    finally:
        detach_trace(token)


async def handle_reset(
    run: Callable[[UUID, datetime], Awaitable[ResetAttempt]],
    reset_id: UUID,
    now: datetime,
    headers: Mapping[str, Any] | None,
) -> ResetAttempt:
    """Run one memory reset inside the trace and request id of the request that queued it."""
    token = attach_trace(headers)
    request_id = (headers or {}).get(REQUEST_ID)
    bound = {REQUEST_ID: request_id} if isinstance(request_id, str) and request_id else {}
    try:
        with (
            structlog.contextvars.bound_contextvars(**bound),
            tracer.start_as_current_span("worker.memory_reset"),
        ):
            return await run(reset_id, now)
    finally:
        detach_trace(token)
