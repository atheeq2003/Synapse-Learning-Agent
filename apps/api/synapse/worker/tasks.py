"""Celery tasks: thin sync wrappers (AD-14). Rules live in the modules they call."""

from datetime import UTC, datetime
from uuid import UUID

from celery import Celery, Task

from synapse.learning.questionfill import CheckFailedError
from synapse.memory.core import deletion as rules
from synapse.memory.core.exports import RETRY_COUNTDOWNS
from synapse.memory.core.resets import RETRY_COUNTDOWNS as RESET_COUNTDOWNS
from synapse.memory.errors import DeletionWaitError, TracesRemainError
from synapse.memory.export import Attempt as ExportAttempt
from synapse.memory.reset import Attempt as ResetAttempt
from synapse.platform.jobs import (
    AGENT_RUN_TASK,
    AUDIT_PURGE_TASK,
    DELETION_TASK,
    DEMO_SEED_TASK,
    EXPORT_TASK,
    EXTRACTION_TASK,
    MAP_BUILD_TASK,
    MAP_EXTEND_TASK,
    PURGE_TRACES_TASK,
    QUESTION_FILL_TASK,
    RELATE_PLAN_TASK,
    REMINDER_TASK,
    REQUEST_ID,
    RESET_TASK,
    SWEEP_TASK,
    TRACEPARENT,
)
from synapse.platform.llm.langfuse import TraceEraseError
from synapse.platform.llm.trace_purge import PurgeReport
from synapse.worker import handlers
from synapse.worker.runtime import TRANSIENT, get_runtime

HEADERS = (TRACEPARENT, REQUEST_ID)
PURGE_RETRY_BACKOFF_SECONDS = 60
PURGE_RETRY_BACKOFF_MAX_SECONDS = 1800
RETRY = {
    "autoretry_for": (*TRANSIENT, CheckFailedError),
    "retry_backoff": 2,
    "retry_backoff_max": 300,
    "retry_jitter": True,
    "max_retries": 5,
}


# A deletion waits for the user's running jobs and for Langfuse to confirm, so it retries longer
# and slower; the sweeper sends it again if even these run out.
DELETION_RETRY = {
    "autoretry_for": (*TRANSIENT, DeletionWaitError, TracesRemainError, TraceEraseError),
    "retry_backoff": rules.BACKOFF_BASE_SECONDS,
    "retry_backoff_max": rules.BACKOFF_MAX_SECONDS,
    "retry_jitter": True,
    "max_retries": 12,
}


def register(app: Celery) -> None:
    """Attach the tasks to `app`."""

    @app.task(shared=False, bind=True, name=MAP_BUILD_TASK, **RETRY)
    def map_build(self: Task, build_id: str) -> str:
        runtime = get_runtime()

        async def work() -> str:
            resources = await runtime.resources()
            headers = {key: getattr(self.request, key, None) for key in HEADERS}
            return await handlers.handle_map_build(resources.builder, UUID(build_id), headers)

        return runtime.run(work())

    @app.task(shared=False, bind=True, name=MAP_EXTEND_TASK, **RETRY)
    def map_extend(self: Task, extension_id: str, user_id: str) -> str:
        runtime = get_runtime()

        async def work() -> str:
            resources = await runtime.resources()
            headers = {key: getattr(self.request, key, None) for key in HEADERS}
            return await handlers.handle_map_extend(
                resources.extender, UUID(extension_id), UUID(user_id), headers
            )

        return runtime.run(work())

    @app.task(shared=False, bind=True, name=QUESTION_FILL_TASK, **RETRY)
    def question_fill(self: Task, fill_id: str) -> str:
        runtime = get_runtime()

        async def work() -> str:
            resources = await runtime.resources()
            headers = {key: getattr(self.request, key, None) for key in HEADERS}
            return await handlers.handle_question_fill(resources.filler, UUID(fill_id), headers)

        return runtime.run(work())

    @app.task(shared=False, bind=True, name=DELETION_TASK, **DELETION_RETRY)
    def delete_account(self: Task, user_id: str) -> str:
        runtime = get_runtime()

        async def work() -> str:
            resources = await runtime.resources()
            headers = {key: getattr(self.request, key, None) for key in HEADERS}
            return await handlers.handle_deletion(
                resources.delete, UUID(user_id), datetime.now(UTC), headers
            )

        return runtime.run(work())

    # Only infrastructure failures retry here. A model that cannot be used is put back on the row
    # (growing delay, row-driven), and the sweeper sends the row again when it is due.
    @app.task(shared=False, bind=True, name=EXTRACTION_TASK, **RETRY)
    def memory_extract(self: Task, extraction_id: str) -> str:
        runtime = get_runtime()

        async def work() -> str:
            resources = await runtime.resources()
            headers = {key: getattr(self.request, key, None) for key in HEADERS}
            return await handlers.handle_extraction(
                resources.extract, UUID(extraction_id), datetime.now(UTC), headers
            )

        return runtime.run(work())

    @app.task(shared=False, bind=True, name=RELATE_PLAN_TASK, **RETRY)
    def relate_plan(self: Task, plan_id: str) -> str:
        runtime = get_runtime()

        async def work() -> str:
            resources = await runtime.resources()
            headers = {key: getattr(self.request, key, None) for key in HEADERS}
            return await handlers.handle_relate_plan(
                resources.relate, UUID(plan_id), datetime.now(UTC), headers
            )

        return runtime.run(work())

    # The archive job decides when to retry (its countdowns, from the row's attempt count); the
    # task only sends the retry it is given, and fails the row itself when the attempts run out.
    @app.task(shared=False, bind=True, name=EXPORT_TASK, max_retries=len(RETRY_COUNTDOWNS) + 1)
    def build_export(self: Task, export_id: str) -> str:
        runtime = get_runtime()

        async def work() -> ExportAttempt:
            resources = await runtime.resources()
            headers = {key: getattr(self.request, key, None) for key in HEADERS}
            return await handlers.handle_export(
                resources.export, UUID(export_id), datetime.now(UTC), headers
            )

        attempt = runtime.run(work())
        if attempt.outcome == "retry" and attempt.countdown is not None:
            raise self.retry(countdown=attempt.countdown)
        return attempt.outcome

    # The same shape as the archive job: the reset decides when to retry, from its row.
    @app.task(shared=False, bind=True, name=RESET_TASK, max_retries=len(RESET_COUNTDOWNS) + 1)
    def reset_memory(self: Task, reset_id: str) -> str:
        runtime = get_runtime()

        async def work() -> ResetAttempt:
            resources = await runtime.resources()
            headers = {key: getattr(self.request, key, None) for key in HEADERS}
            return await handlers.handle_reset(
                resources.reset, UUID(reset_id), datetime.now(UTC), headers
            )

        attempt = runtime.run(work())
        if attempt.outcome == "retry" and attempt.countdown is not None:
            raise self.retry(countdown=attempt.countdown)
        return attempt.outcome

    # Nightly, from Beat. A Langfuse error retries with backoff; the rest waits for the next night.
    @app.task(
        shared=False,
        name=PURGE_TRACES_TASK,
        autoretry_for=(TraceEraseError,),
        retry_backoff=PURGE_RETRY_BACKOFF_SECONDS,
        retry_backoff_max=PURGE_RETRY_BACKOFF_MAX_SECONDS,
        retry_jitter=True,
        max_retries=3,
    )
    def purge_llm_traces() -> int:
        runtime = get_runtime()

        async def work() -> PurgeReport:
            resources = await runtime.resources()
            return await resources.purge(datetime.now(UTC))

        return runtime.run(work()).requested

    # One run on the `agent` queue. No retry: a run costs money, so a failed one is never sent again
    # (the sweeper ends a run whose worker died, and the learner starts a new one).
    @app.task(shared=False, bind=True, name=AGENT_RUN_TASK, max_retries=0)
    def run_agent(self: Task, run_id: str, user_id: str) -> str:
        runtime = get_runtime()

        async def work() -> str:
            resources = await runtime.resources()
            headers = {key: getattr(self.request, key, None) for key in HEADERS}
            return await handlers.handle_agent_run(
                resources.run_agent, UUID(run_id), UUID(user_id), headers
            )

        return runtime.run(work())

    # Daily, from Beat (where the demo is on). No retry: the next day rebuilds the same history, and
    # a failed run leaves the previous history in place (one transaction).
    @app.task(shared=False, name=DEMO_SEED_TASK)
    def seed_demo() -> str:
        runtime = get_runtime()

        async def work() -> str:
            resources = await runtime.resources()
            report = await resources.seed_demo(datetime.now(UTC))
            return "skipped" if report is None else "done"

        return runtime.run(work())

    # Nightly, from Beat. Expired audit entries only; a failure waits for the next night.
    @app.task(shared=False, name=AUDIT_PURGE_TASK)
    def purge_audit_log() -> int:
        runtime = get_runtime()

        async def work() -> int:
            resources = await runtime.resources()
            return await resources.purge_audit(datetime.now(UTC))

        return runtime.run(work())

    # Hourly, from Beat. No retry here: the reminder rows say what was sent, and the next hour runs
    # the sweep again for whoever is still due.
    @app.task(shared=False, name=REMINDER_TASK)
    def send_reminders() -> int:
        runtime = get_runtime()

        async def work() -> int:
            resources = await runtime.resources()
            return await resources.remind(datetime.now(UTC))

        return runtime.run(work())

    @app.task(shared=False, name=SWEEP_TASK, **RETRY)
    def sweep() -> int:
        runtime = get_runtime()

        async def work() -> int:
            resources = await runtime.resources()
            return await handlers.handle_sweep(resources.sweep, datetime.now(UTC))

        return runtime.run(work())
