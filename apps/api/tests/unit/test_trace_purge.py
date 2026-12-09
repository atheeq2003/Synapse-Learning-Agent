"""The nightly LLM debug-text purge against a Langfuse fake, the SDK stub, and the enable rules."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from structlog.testing import capture_logs

from synapse.platform.jobs import PURGE_SCHEDULE, PURGE_TRACES_TASK, build_celery
from synapse.platform.llm import trace_purge
from synapse.platform.llm.langfuse import (
    LangfuseTraceStore,
    TraceEraseError,
    build_trace_store,
)
from synapse.platform.llm.trace_purge import (
    BATCH,
    RETENTION,
    PurgeReport,
    purge_enabled,
    run_purge,
)
from synapse.platform.settings import Settings, load_settings
from synapse.platform.telemetry import metrics
from tests.unit.conftest import EMAIL_ENV

NOW = datetime(2026, 12, 9, 3, 20, tzinfo=UTC)
OLD = NOW - RETENTION - timedelta(days=1)
RECENT = NOW - timedelta(days=2)


class FakeLangfuse:
    """Traces with a start time. Listing returns the old ones, a page at a time. A trace in
    `lingering` survives the first delete that names it, as Langfuse's asynchronous delete can."""

    def __init__(
        self,
        traces: dict[str, datetime],
        *,
        page: int = 1000,
        lingering: set[str] | None = None,
        fail_delete_call: int | None = None,
    ) -> None:
        self.traces = dict(traces)
        self.page = page
        self.lingering = set(lingering or ())
        self.fail_delete_call = fail_delete_call
        self.list_calls: list[str | None] = []
        self.delete_calls: list[list[str]] = []

    async def list_old(self, before: datetime, cursor: str | None) -> tuple[list[str], str | None]:
        self.list_calls.append(cursor)
        old = sorted(t for t, start in self.traces.items() if start < before)
        start = int(cursor or 0)
        chunk = old[start : start + self.page]
        more = start + self.page < len(old)
        return chunk, (str(start + self.page) if more else None)

    async def delete(self, trace_ids: list[str]) -> None:
        self.delete_calls.append(list(trace_ids))
        if self.fail_delete_call == len(self.delete_calls):
            raise TraceEraseError("ApiError")
        for trace_id in trace_ids:
            if trace_id in self.lingering:
                self.lingering.discard(trace_id)
            else:
                self.traces.pop(trace_id, None)


def no_wait(_: float) -> Any:
    return asyncio.sleep(0)


def purge(store: Any, **kwargs: Any) -> PurgeReport:
    options: dict[str, Any] = {"keeps_30_days": False, "calls_per_minute": 6000}
    options.update(kwargs)
    return asyncio.run(run_purge(store, now=NOW, sleep=no_wait, **options))


def old_traces(count: int, prefix: str = "old") -> dict[str, datetime]:
    return {f"{prefix}-{n:04d}": OLD for n in range(count)}


def test_old_traces_are_deleted_by_id_in_batches_and_recent_ones_are_kept() -> None:
    traces = {**old_traces(BATCH * 2 + 50), "new-1": RECENT, "new-2": RECENT}
    store = FakeLangfuse(traces, page=120)

    report = purge(store)

    assert report == PurgeReport(mode="purge", listed=BATCH * 2 + 50, requested=BATCH * 2 + 50)
    assert [len(batch) for batch in store.delete_calls] == [BATCH, BATCH, 50]
    assert set(store.traces) == {"new-1", "new-2"}


def test_the_next_night_asks_again_for_a_trace_that_was_still_listed() -> None:
    store = FakeLangfuse({"t1": OLD, "t2": OLD}, lingering={"t1"})

    first = purge(store)
    assert first.requested == 2
    assert "t1" in store.traces  # Langfuse has not finished the delete yet

    second = purge(store)  # the next night's run
    assert second.listed == 1
    assert second.requested == 1
    assert store.traces == {}


def test_a_repeated_run_deletes_nothing_new_when_nothing_is_old() -> None:
    store = FakeLangfuse({**old_traces(3), "new": RECENT})
    assert purge(store).requested == 3

    again = purge(store)

    assert again == PurgeReport(mode="purge", listed=0, requested=0)
    assert store.delete_calls == [["old-0000", "old-0001", "old-0002"]]


def test_a_plan_that_keeps_30_days_only_checks_and_deletes_nothing() -> None:
    store = FakeLangfuse(old_traces(4))

    report = purge(store, keeps_30_days=True)

    assert report == PurgeReport(mode="check", listed=4, requested=0)
    assert store.delete_calls == []
    assert len(store.traces) == 4


def test_every_langfuse_call_is_spaced_to_the_plan_rate() -> None:
    store = FakeLangfuse(old_traces(BATCH * 2 + 1), page=BATCH)
    gaps: list[float] = []

    async def record(seconds: float) -> None:
        gaps.append(seconds)

    report = asyncio.run(
        run_purge(store, now=NOW, keeps_30_days=False, calls_per_minute=60, sleep=record)
    )

    assert report.requested == BATCH * 2 + 1
    calls = len(store.list_calls) + len(store.delete_calls)
    assert calls == 3 + 3  # three list pages of BATCH, three deletes
    assert gaps == [1.0] * (
        calls - 1
    )  # 60 a minute: one second between calls, none before the first


def test_a_partial_failure_stops_the_run_and_the_next_run_finishes_the_rest() -> None:
    store = FakeLangfuse(old_traces(BATCH * 2 + 10), fail_delete_call=2)

    with pytest.raises(TraceEraseError) as caught:
        purge(store)
    assert str(caught.value) == "ApiError"
    assert len(store.traces) == BATCH + 10  # the first batch went through

    store.fail_delete_call = None
    report = purge(store)

    assert report.requested == BATCH + 10
    assert store.traces == {}


def test_the_listing_is_bounded_per_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trace_purge, "MAX_TRACES_PER_RUN", 150)
    store = FakeLangfuse(old_traces(400), page=100)

    report = purge(store)

    assert report.listed == 150
    assert report.requested == 150
    assert len(store.traces) == 250


def test_logs_hold_counts_only_and_no_trace_ids(env: pytest.MonkeyPatch) -> None:
    store = FakeLangfuse({"trace-secret-0001": OLD, "trace-secret-0002": OLD})
    with capture_logs() as logs:
        purge(store)
    assert logs
    for entry in logs:
        assert set(entry) <= {"event", "log_level", "mode", "listed", "requested"}
        assert all(isinstance(value, (str, int)) for value in entry.values())
    assert "trace-secret" not in repr(logs)


def test_the_purge_counts_the_traces_it_sends_for_deletion(monkeypatch: pytest.MonkeyPatch) -> None:
    counted: list[int] = []
    monkeypatch.setattr(metrics, "add_traces_purged", counted.append)

    purge(FakeLangfuse(old_traces(BATCH + 5)))

    assert counted == [BATCH, 5]


def test_the_self_host_default_is_off(env: pytest.MonkeyPatch) -> None:
    env.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-1")
    env.setenv("LANGFUSE_SECRET_KEY", "sk-lf-1")
    settings = load_settings()

    assert settings.instance_mode == "self_host"
    assert settings.llm_trace_content is None
    assert purge_enabled(settings) is False
    assert PURGE_TRACES_TASK not in build_celery(settings).conf.beat_schedule


def test_self_host_turns_the_purge_on_only_with_trace_content(env: pytest.MonkeyPatch) -> None:
    env.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-1")
    env.setenv("LANGFUSE_SECRET_KEY", "sk-lf-1")
    env.setenv("LLM_TRACE_CONTENT", "true")
    settings = load_settings()

    assert purge_enabled(settings) is True
    schedule = build_celery(settings).conf.beat_schedule["purge-llm-traces"]
    assert schedule["task"] == PURGE_TRACES_TASK
    assert schedule["schedule"] == PURGE_SCHEDULE


def test_hosted_runs_the_purge_nightly_once_keys_are_set(env: pytest.MonkeyPatch) -> None:
    env.setenv("INSTANCE_MODE", "hosted")
    for name, value in EMAIL_ENV.items():
        env.setenv(name, value)
    env.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-1")
    env.setenv("LANGFUSE_SECRET_KEY", "sk-lf-1")
    settings = load_settings()

    assert purge_enabled(settings) is True
    assert "purge-llm-traces" in build_celery(settings).conf.beat_schedule


def test_without_keys_there_is_nothing_to_purge(env: pytest.MonkeyPatch) -> None:
    env.setenv("INSTANCE_MODE", "hosted")
    for name, value in EMAIL_ENV.items():
        env.setenv(name, value)
    settings: Settings = load_settings()
    assert purge_enabled(settings) is False
    assert build_trace_store(settings) is None


def test_the_retention_setting_and_the_call_rate_default_as_documented(
    env: pytest.MonkeyPatch,
) -> None:
    settings = load_settings()
    assert settings.langfuse_retains_30_days is False
    assert settings.langfuse_purge_calls_per_minute == 30


def test_the_purge_task_retries_a_langfuse_error_with_backoff(env: pytest.MonkeyPatch) -> None:
    from synapse.worker.app import get_app

    get_app.cache_clear()
    task = get_app().tasks[PURGE_TRACES_TASK]
    get_app.cache_clear()
    assert TraceEraseError in task.autoretry_for
    assert task.max_retries == 3
    assert task.retry_backoff


class StubApi:
    def __init__(self, pages: list[list[str]], *, fail: bool = False) -> None:
        self.pages = pages
        self.fail = fail
        self.list_args: list[dict[str, Any]] = []
        self.deleted: list[list[str]] = []
        self.observations = SimpleNamespace(get_many=self.get_many)
        self.trace = SimpleNamespace(delete_multiple=self.delete_multiple)

    def get_many(self, **kwargs: Any) -> SimpleNamespace:
        if self.fail:
            raise RuntimeError("GET /observations?toStartTime=... failed")
        self.list_args.append(kwargs)
        index = int(kwargs["cursor"] or 0)
        more = index + 1 < len(self.pages)
        data = [SimpleNamespace(trace_id=t) for t in self.pages[index]]
        return SimpleNamespace(
            data=data, meta=SimpleNamespace(cursor=str(index + 1) if more else None)
        )

    def delete_multiple(self, *, trace_ids: list[str]) -> None:
        if self.fail:
            raise RuntimeError("DELETE /traces failed for trace-secret")
        self.deleted.append(list(trace_ids))


def store_over(api: StubApi, environment: str = "hosted-a") -> LangfuseTraceStore:
    built = LangfuseTraceStore.__new__(LangfuseTraceStore)
    built._api = api
    built._environment = environment
    return built


def test_the_sdk_store_lists_core_fields_of_this_environment_before_the_cutoff() -> None:
    api = StubApi([["t1", "t2"], ["t3"]])
    store = store_over(api)

    ids, cursor = asyncio.run(store.list_old(OLD, None))
    assert ids == ["t1", "t2"]
    assert cursor == "1"
    assert api.list_args[0]["fields"] == "core"
    assert api.list_args[0]["to_start_time"] == OLD
    assert api.list_args[0]["environment"] == "hosted-a"


def test_a_failed_purge_logs_counts_and_is_raised_for_the_retry() -> None:
    store = FakeLangfuse(old_traces(BATCH + 5), fail_delete_call=2)

    with capture_logs() as logs, pytest.raises(TraceEraseError):
        purge(store)

    failed = [entry for entry in logs if entry["event"] == "llm_trace_purge_failed"]
    assert failed == [
        {
            "event": "llm_trace_purge_failed",
            "log_level": "warning",
            "mode": "purge",
            "listed": BATCH + 5,
            "requested": BATCH,
        }
    ]


def test_the_sdk_store_deletes_by_id() -> None:
    api = StubApi([["t1", "t2"]])
    store = store_over(api)

    asyncio.run(store.delete(["t1", "t2"]))
    assert api.deleted == [["t1", "t2"]]


def test_an_sdk_failure_becomes_a_retryable_error_without_the_message() -> None:
    store = store_over(StubApi([["t1"]], fail=True))

    with pytest.raises(TraceEraseError) as caught:
        asyncio.run(store.list_old(OLD, None))
    assert str(caught.value) == "RuntimeError"
    assert "secret" not in str(caught.value)

    with pytest.raises(TraceEraseError) as caught_delete:
        asyncio.run(store.delete(["t1"]))
    assert str(caught_delete.value) == "RuntimeError"
