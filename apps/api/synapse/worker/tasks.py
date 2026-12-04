"""Celery tasks: thin sync wrappers (AD-14). Rules live in the modules they call."""

from datetime import UTC, datetime
from uuid import UUID

from celery import Celery, Task

from synapse.learning.questionfill import CheckFailedError
from synapse.platform.jobs import (
    MAP_BUILD_TASK,
    QUESTION_FILL_TASK,
    REQUEST_ID,
    SWEEP_TASK,
    TRACEPARENT,
)
from synapse.worker import handlers
from synapse.worker.runtime import TRANSIENT, get_runtime

HEADERS = (TRACEPARENT, REQUEST_ID)
RETRY = {
    "autoretry_for": (*TRANSIENT, CheckFailedError),
    "retry_backoff": 2,
    "retry_backoff_max": 300,
    "retry_jitter": True,
    "max_retries": 5,
}


def register(app: Celery) -> None:
    """Attach the tasks to `app`."""

    @app.task(bind=True, name=MAP_BUILD_TASK, **RETRY)
    def map_build(self: Task, build_id: str) -> str:
        runtime = get_runtime()

        async def work() -> str:
            resources = await runtime.resources()
            headers = {key: getattr(self.request, key, None) for key in HEADERS}
            return await handlers.handle_map_build(resources.builder, UUID(build_id), headers)

        return runtime.run(work())

    @app.task(bind=True, name=QUESTION_FILL_TASK, **RETRY)
    def question_fill(self: Task, fill_id: str) -> str:
        runtime = get_runtime()

        async def work() -> str:
            resources = await runtime.resources()
            headers = {key: getattr(self.request, key, None) for key in HEADERS}
            return await handlers.handle_question_fill(resources.filler, UUID(fill_id), headers)

        return runtime.run(work())

    @app.task(name=SWEEP_TASK, **RETRY)
    def sweep() -> int:
        runtime = get_runtime()

        async def work() -> int:
            resources = await runtime.resources()
            return await handlers.handle_sweep(resources.sweep, datetime.now(UTC))

        return runtime.run(work())
