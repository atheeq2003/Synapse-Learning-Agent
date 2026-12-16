"""Celery for background jobs (AD-14): the app, the queues and the one way to send a message.

The database row is the truth. A message carries only the row id (plus the trace headers) and is
sent after the row's transaction committed. Workers acknowledge late, so a worker that dies
mid-task has its message delivered again; a task given a row that is done or held by a live
lease does nothing.
"""

import asyncio
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

import structlog
from celery import Celery
from celery.schedules import crontab
from opentelemetry import context, propagate

from synapse.platform.llm.trace_purge import purge_enabled
from synapse.platform.settings import Settings

MAP_QUEUE: Final = "map"
AGENT_QUEUE: Final = "agent"
DEFAULT_QUEUE: Final = "default"
MAP_BUILD_TASK: Final = "synapse.map.build"
MAP_EXTEND_TASK: Final = "synapse.map.extend"
QUESTION_FILL_TASK: Final = "synapse.questions.fill"
DELETION_TASK: Final = "synapse.account.delete"
EXTRACTION_TASK: Final = "synapse.memory.extract"
RELATE_PLAN_TASK: Final = "synapse.relate.plan"
EXPORT_TASK: Final = "synapse.export.build"
RESET_TASK: Final = "synapse.memory.reset"
SWEEP_TASK: Final = "synapse.sweep"
PURGE_TRACES_TASK: Final = "synapse.llm.purge_traces"
AUDIT_PURGE_TASK: Final = "synapse.audit.purge"
REMINDER_TASK: Final = "synapse.reminders.send"
AGENT_RUN_TASK: Final = "synapse.agents.run_agent"
DEMO_SEED_TASK: Final = "synapse.demo.seed"
SWEEP_EVERY_SECONDS: Final = 30.0
PURGE_SCHEDULE: Final = crontab(hour=3, minute=20)  # UTC, once a night
AUDIT_PURGE_SCHEDULE: Final = crontab(hour=3, minute=40)  # UTC, once a night, after the traces
REMINDER_SCHEDULE: Final = crontab(minute=0)  # UTC, every hour on the hour
DEMO_SEED_SCHEDULE: Final = crontab(hour=4, minute=10)  # UTC, once a day, after the nightly purges
TRACEPARENT: Final = "traceparent"
REQUEST_ID: Final = "request_id"


def build_celery(settings: Settings, include: list[str] | None = None) -> Celery:
    """A Celery app on the Redis broker. Results are not stored: the row holds the outcome."""
    app = Celery(
        "synapse",
        broker=settings.redis_url.get_secret_value(),
        include=include,
        set_as_current=False,
    )
    beat_schedule: dict[str, Any] = {
        "sweep-jobs": {
            "task": SWEEP_TASK,
            "schedule": SWEEP_EVERY_SECONDS,
            "options": {"queue": DEFAULT_QUEUE},
        }
    }
    # Hourly: the reminder sweep sends each learner at most one email a local day (its own rows).
    if settings.flags().reminders:
        beat_schedule["send-reminders"] = {
            "task": REMINDER_TASK,
            "schedule": REMINDER_SCHEDULE,
            "options": {"queue": DEFAULT_QUEUE},
        }
    # Nightly: audit entries past the retention period, under the maintenance role.
    beat_schedule["purge-audit"] = {
        "task": AUDIT_PURGE_TASK,
        "schedule": AUDIT_PURGE_SCHEDULE,
        "options": {"queue": DEFAULT_QUEUE},
    }
    # Daily, where the demo account exists: its history is rebuilt from the committed fixture.
    if settings.flags().demo:
        beat_schedule["seed-demo"] = {
            "task": DEMO_SEED_TASK,
            "schedule": DEMO_SEED_SCHEDULE,
            "options": {"queue": DEFAULT_QUEUE},
        }
    # Only where the LLM debug-text purge is on (hosted, or self-host with LLM_TRACE_CONTENT).
    if purge_enabled(settings):
        beat_schedule["purge-llm-traces"] = {
            "task": PURGE_TRACES_TASK,
            "schedule": PURGE_SCHEDULE,
            "options": {"queue": DEFAULT_QUEUE},
        }
    app.conf.update(
        task_default_queue=DEFAULT_QUEUE,
        task_routes={
            MAP_BUILD_TASK: {"queue": MAP_QUEUE},
            AGENT_RUN_TASK: {"queue": AGENT_QUEUE},
        },
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        task_ignore_result=True,
        task_serializer="json",
        accept_content=["json"],
        worker_prefetch_multiplier=1,
        broker_connection_retry_on_startup=True,
        beat_schedule=beat_schedule,
        enable_utc=True,
        timezone="UTC",
    )
    return app


def trace_headers() -> dict[str, str]:
    """The current trace context and request id, as stored on a job row and sent with it."""
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    headers = {k: v for k, v in carrier.items() if k == TRACEPARENT}
    request_id = structlog.contextvars.get_contextvars().get(REQUEST_ID)
    if isinstance(request_id, str):
        headers[REQUEST_ID] = request_id
    return headers


def send(
    app: Celery,
    task: str,
    row_id: UUID,
    *,
    queue: str,
    traceparent: str | None,
    request_id: str | None,
    with_ids: tuple[UUID, ...] = (),
) -> None:
    """Send the message for one job row. Call it only after the row's transaction committed.
    `with_ids` adds ids the task needs after the row's id (an extension also names its learner,
    so the worker can open that learner's transaction)."""
    headers = {
        key: value for key, value in ((TRACEPARENT, traceparent), (REQUEST_ID, request_id)) if value
    }
    args = [str(row_id), *(str(i) for i in with_ids)]
    app.send_task(task, args=args, queue=queue, headers=headers)


async def send_async(app: Celery, task: str, row_id: UUID, **kwargs: Any) -> None:
    """`send` off the event loop (the broker client blocks)."""
    await asyncio.to_thread(send, app, task, row_id, **kwargs)


def attach_trace(headers: Mapping[str, Any] | None) -> object:
    """Make the trace in a message's headers the current context; returns the token to detach."""
    carrier = {k: str(v) for k, v in (headers or {}).items() if k == TRACEPARENT and v}
    return context.attach(propagate.extract(carrier))


def detach_trace(token: object) -> None:
    context.detach(token)  # type: ignore[arg-type]
