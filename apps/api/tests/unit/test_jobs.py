"""The Celery app's settings and the trace headers, with no broker running."""

import importlib

import pytest

from synapse.learning.questionfill import CheckFailedError
from synapse.memory.errors import DeletionWaitError, TracesRemainError
from synapse.platform.jobs import (
    DEFAULT_QUEUE,
    DELETION_TASK,
    MAP_BUILD_TASK,
    MAP_QUEUE,
    QUESTION_FILL_TASK,
    SWEEP_TASK,
    attach_trace,
    build_celery,
    detach_trace,
    trace_headers,
)
from synapse.platform.llm.langfuse import TraceEraseError
from synapse.platform.settings import Settings, load_settings


def test_the_app_acknowledges_late_and_routes_map_builds_to_their_queue(
    settings: Settings,
) -> None:
    app = build_celery(settings)
    assert app.conf.task_acks_late is True
    assert app.conf.task_reject_on_worker_lost is True
    assert app.conf.worker_prefetch_multiplier == 1
    assert app.conf.task_ignore_result is True
    assert app.conf.task_routes[MAP_BUILD_TASK] == {"queue": MAP_QUEUE}
    assert app.conf.task_default_queue == DEFAULT_QUEUE
    assert app.conf.beat_schedule["sweep-jobs"]["task"] == SWEEP_TASK


def test_importing_the_worker_package_needs_no_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DATABASE_URL", "REDIS_URL", "INSTANCE_MODE", "USER_REF_SECRET"):
        monkeypatch.delenv(name, raising=False)
    for module in ("synapse.worker.app", "synapse.worker.tasks", "synapse.worker.runtime"):
        importlib.import_module(module)


def test_the_celery_app_gets_both_tasks_when_it_is_built(env: pytest.MonkeyPatch) -> None:
    from synapse.worker.app import get_app

    get_app.cache_clear()
    app = get_app()
    assert {MAP_BUILD_TASK, QUESTION_FILL_TASK, SWEEP_TASK, DELETION_TASK} <= set(app.tasks)
    assert CheckFailedError in app.tasks[QUESTION_FILL_TASK].autoretry_for
    deletion = app.tasks[DELETION_TASK]
    assert {DeletionWaitError, TracesRemainError, TraceEraseError} <= set(deletion.autoretry_for)
    assert deletion.max_retries == 12
    assert load_settings().redis_url.get_secret_value() in str(app.conf.broker_url)
    get_app.cache_clear()


def test_without_a_trace_there_are_no_trace_headers() -> None:
    assert "traceparent" not in trace_headers()


def test_a_message_with_no_trace_header_still_runs() -> None:
    token = attach_trace(None)
    detach_trace(token)
    token = attach_trace({"traceparent": None, "other": "x"})
    detach_trace(token)
