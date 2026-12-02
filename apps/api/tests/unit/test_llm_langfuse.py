from types import SimpleNamespace
from typing import Any

import pytest

from synapse.platform.llm.adapters.base import Usage
from synapse.platform.llm.langfuse import (
    CallInfo,
    CallResult,
    LangfuseRecorder,
    NoopRecorder,
    build_recorder,
)
from synapse.platform.settings import Settings, load_settings
from tests.telemetry import LogCapture

TRACE_ID = "0123456789abcdef0123456789abcdef"
INFO = CallInfo(
    prompt_id="facts@v3",
    prompt_version=3,
    role="small",
    provider="anthropic",
    model="claude-haiku-5-5",
    max_tokens=900,
    user_ref="ref-abc",
    trace_id=TRACE_ID,
)
OK = CallResult(
    outcome="ok",
    error_code=None,
    usage=Usage(120, 30),
    cost_micro_usd=270,
    latency_ms=412,
)


class FakeObservation:
    def __init__(self) -> None:
        self.updates: list[dict[str, Any]] = []
        self.ended = 0

    def update(self, **kwargs: Any) -> None:
        self.updates.append(kwargs)

    def end(self) -> None:
        self.ended += 1


class FakeClient:
    def __init__(self, fail: bool = False) -> None:
        self.started: list[dict[str, Any]] = []
        self.observation = FakeObservation()
        self.fail = fail

    def start_observation(self, **kwargs: Any) -> FakeObservation:
        if self.fail:
            raise RuntimeError("boom with canary text")
        self.started.append(kwargs)
        return self.observation

    def flush(self) -> None:
        if self.fail:
            raise RuntimeError("boom")


def recorder(client: FakeClient) -> LangfuseRecorder:
    return LangfuseRecorder(client)  # type: ignore[arg-type]


def test_generation_carries_prompt_version_model_tokens_cost_latency_user_and_trace() -> None:
    client = FakeClient()
    recorder(client).start(INFO).finish(OK)
    started = client.started[0]
    assert started["name"] == "facts@v3"
    assert started["as_type"] == "generation"
    assert started["model"] == "claude-haiku-5-5"
    assert started["version"] == "facts@v3"
    assert started["trace_context"] == {"trace_id": TRACE_ID}
    update = client.observation.updates[0]
    assert update["usage_details"] == {"input": 120, "output": 30}
    assert update["cost_details"] == {"total": 0.00027}
    assert update["level"] == "DEFAULT"
    metadata = update["metadata"]
    assert metadata["prompt_id"] == "facts@v3"
    assert metadata["prompt_version"] == 3
    assert metadata["latency_ms"] == 412
    assert metadata["user_ref"] == "ref-abc"
    assert metadata["cost_micro_usd"] == 270
    assert metadata["otel_trace_id"] == TRACE_ID
    assert client.observation.ended == 1


def test_no_text_is_sent_when_the_gateway_gave_none() -> None:
    client = FakeClient()
    recorder(client).start(INFO).finish(OK)
    update = client.observation.updates[0]
    assert update["input"] is None
    assert update["output"] is None


def test_text_is_sent_when_the_gateway_gave_it() -> None:
    client = FakeClient()
    result = CallResult("ok", None, Usage(1, 1), 1, 5, input_text="in", output_text="out")
    recorder(client).start(INFO).finish(result)
    update = client.observation.updates[0]
    assert (update["input"], update["output"]) == ("in", "out")


def test_a_failed_call_is_marked_as_an_error() -> None:
    client = FakeClient()
    failed = CallResult("error", "llm_provider: timeout", None, None, 90)
    recorder(client).start(INFO).finish(failed)
    update = client.observation.updates[0]
    assert update["level"] == "ERROR"
    assert update["status_message"] == "llm_provider: timeout"
    assert update["usage_details"] is None
    assert update["cost_details"] is None


@pytest.mark.parametrize("trace_id", [None, "not-a-trace-id", TRACE_ID.upper()])
def test_a_missing_or_malformed_trace_id_starts_a_new_trace(trace_id: str | None) -> None:
    client = FakeClient()
    info = CallInfo(**{**INFO.__dict__, "trace_id": trace_id})
    recorder(client).start(info)
    assert client.started[0]["trace_context"] is None


def test_langfuse_failures_never_reach_the_caller(logs: LogCapture) -> None:
    client = FakeClient(fail=True)
    generation = recorder(client).start(INFO)
    generation.finish(OK)
    recorder(client).flush()
    assert [e["error_type"] for e in logs.events("llm_trace_failed")] == ["RuntimeError"] * 2
    assert "canary" not in logs.text


def test_finishing_fails_quietly_when_the_update_raises(logs: LogCapture) -> None:
    client = FakeClient()

    def explode(**_: Any) -> None:
        raise ValueError("canary")

    client.observation.update = explode  # type: ignore[method-assign]
    recorder(client).start(INFO).finish(OK)
    assert len(logs.events("llm_trace_failed")) == 1
    assert "canary" not in logs.text
    # The observation is still ended, so it is not left open in Langfuse.
    assert client.observation.ended == 1


def test_noop_recorder_does_nothing() -> None:
    noop = NoopRecorder()
    noop.start(INFO).finish(OK)
    noop.flush()


def test_no_keys_means_nothing_is_sent(settings: Settings) -> None:
    assert isinstance(build_recorder(settings), NoopRecorder)


def test_both_keys_build_a_langfuse_recorder(env: pytest.MonkeyPatch) -> None:
    created: list[dict[str, Any]] = []

    def fake_client(**kwargs: Any) -> SimpleNamespace:
        created.append(kwargs)
        return SimpleNamespace()

    env.setattr("synapse.platform.llm.langfuse.Langfuse", fake_client)
    env.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-1")
    env.setenv("LANGFUSE_SECRET_KEY", "sk-lf-1")
    env.setenv("LANGFUSE_HOST", "https://langfuse.example.com/")
    env.setenv("RELEASE", "v9")
    built = build_recorder(load_settings())
    assert isinstance(built, LangfuseRecorder)
    assert created[0]["public_key"] == "pk-lf-1"
    assert created[0]["secret_key"] == "sk-lf-1"
    assert created[0]["host"] == "https://langfuse.example.com"
    assert created[0]["release"] == "v9"
    assert created[0]["tracer_provider"] is not None
