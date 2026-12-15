"""The LLM recorder is flushed when the API lifespan ends and when the worker shuts down."""

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from synapse.http import app as http_app
from synapse.platform.llm.gateway import LlmGateway
from synapse.platform.settings import load_settings
from synapse.worker import runtime
from tests.llm import FakeRecorder, gateway
from tests.telemetry import LogCapture

pytestmark = pytest.mark.anyio


def make_gateway(tmp_path: Path, recorder: FakeRecorder) -> LlmGateway:
    return gateway(tmp_path, recorder, object())


async def test_flush_calls_the_recorder(tmp_path: Path) -> None:
    recorder = FakeRecorder()
    await make_gateway(tmp_path, recorder).flush()
    assert recorder.flushes == 1


async def test_a_flush_failure_is_logged_and_never_raised(tmp_path: Path, logs: LogCapture) -> None:
    recorder = FakeRecorder(flush_error=RuntimeError("langfuse is down"))
    await make_gateway(tmp_path, recorder).flush()
    assert recorder.flushes == 1
    assert [e["error_type"] for e in logs.events("llm_flush_failed")] == ["RuntimeError"]
    assert "langfuse is down" not in logs.text


async def test_the_api_lifespan_flushes_when_it_ends(
    env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recorder = FakeRecorder()
    built: list[Any] = []

    def build(
        settings: Any, prompts: Any = None, budget: Any = None, keys: Any = None
    ) -> LlmGateway:
        built.append(budget)
        return make_gateway(tmp_path, recorder)

    env.setattr(http_app, "build_gateway", build)
    app = FastAPI()
    app.state.settings = load_settings()
    async with http_app.lifespan(app):
        assert recorder.flushes == 0
    assert recorder.flushes == 1
    assert len(built) == 1  # one gateway for the process


def test_the_worker_runtime_flushes_on_shutdown(env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    recorder = FakeRecorder()
    built: list[LlmGateway] = []

    def build(
        settings: Any, prompts: Any = None, budget: Any = None, keys: Any = None
    ) -> LlmGateway:
        built.append(make_gateway(tmp_path, recorder))
        return built[-1]

    env.setattr(runtime, "build_gateway", build)
    env.setenv("CONTENT_DATABASE_URL", "postgresql+asyncpg://synapse_content@localhost/canary")
    env.setenv("SCHED_DATABASE_URL", "postgresql+asyncpg://synapse_sched@localhost/canary")
    env.setenv("MAINT_DATABASE_URL", "postgresql+asyncpg://synapse_maint@localhost/canary")
    rt = runtime.Runtime(load_settings())
    rt.run(rt.resources())
    runtime._runtime = rt
    runtime.shutdown_runtime()
    # The shared gateway and the agent runs' gateway (no budget port) each flush once.
    assert recorder.flushes == 2
    assert len(built) == 2
    assert runtime._runtime is None
    runtime.shutdown_runtime()  # a second call (both signals fire) is harmless
    assert recorder.flushes == 2
