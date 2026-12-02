"""Records one Langfuse generation per call: the only file that imports the Langfuse SDK.

`Recorder` is the small interface the gateway uses, so tests pass a fake and an instance with no
Langfuse keys passes `NoopRecorder`. A failure here is logged and swallowed: tracing never fails
a learner's request. Text arrives only when the gateway decided it may be stored.
"""

import re
from dataclasses import dataclass
from typing import Final, Literal, Protocol

import structlog
from langfuse import Langfuse, LangfuseGeneration, propagate_attributes
from langfuse.types import TraceContext
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

from synapse.platform.llm.adapters.base import Usage
from synapse.platform.settings import Settings
from synapse.platform.telemetry.logs import SERVICE

log = structlog.get_logger("synapse.platform.llm")

TRACE_ID: Final = re.compile(r"[0-9a-f]{32}")
MICRO_USD_PER_USD: Final = 1_000_000


@dataclass(frozen=True)
class CallInfo:
    """What is known before the provider answers."""

    prompt_id: str
    prompt_version: int
    role: str
    provider: str
    model: str
    max_tokens: int
    user_ref: str | None
    trace_id: str | None


@dataclass(frozen=True)
class CallResult:
    """How the call ended. Text fields stay `None` unless text tracing is on."""

    outcome: Literal["ok", "error"]
    error_code: str | None
    usage: Usage | None
    cost_micro_usd: int | None
    latency_ms: int
    input_text: str | None = None
    output_text: str | None = None


class Generation(Protocol):
    def finish(self, result: CallResult) -> None: ...


class Recorder(Protocol):
    def start(self, info: CallInfo) -> Generation: ...

    def flush(self) -> None: ...


class _NoopGeneration:
    def finish(self, result: CallResult) -> None:
        return None


class NoopRecorder:
    """Used when Langfuse is not configured: nothing is sent."""

    def start(self, info: CallInfo) -> Generation:
        return _NoopGeneration()

    def flush(self) -> None:
        return None


class _LangfuseGeneration:
    def __init__(self, observation: LangfuseGeneration, info: CallInfo) -> None:
        self._observation = observation
        self._info = info

    def finish(self, result: CallResult) -> None:
        info = self._info
        usage = result.usage
        try:
            self._observation.update(
                input=result.input_text,
                output=result.output_text,
                usage_details=(
                    {"input": usage.input_tokens, "output": usage.output_tokens}
                    if usage is not None
                    else None
                ),
                cost_details=(
                    {"total": result.cost_micro_usd / MICRO_USD_PER_USD}
                    if result.cost_micro_usd is not None
                    else None
                ),
                level="ERROR" if result.outcome == "error" else "DEFAULT",
                status_message=result.error_code,
                metadata={
                    "prompt_id": info.prompt_id,
                    "prompt_version": info.prompt_version,
                    "role": info.role,
                    "provider": info.provider,
                    "max_tokens": info.max_tokens,
                    "latency_ms": result.latency_ms,
                    "cost_micro_usd": result.cost_micro_usd,
                    "outcome": result.outcome,
                    "user_ref": info.user_ref,
                    "otel_trace_id": info.trace_id,
                },
            )
        except Exception as error:
            log.warning("llm_trace_failed", error_type=type(error).__name__)
        # Ended even when the update failed, so the observation is never left open.
        try:
            self._observation.end()
        except Exception as error:
            log.warning("llm_trace_failed", error_type=type(error).__name__)


class LangfuseRecorder:
    def __init__(self, client: Langfuse) -> None:
        self._client = client

    def start(self, info: CallInfo) -> Generation:
        try:
            context: TraceContext | None = (
                TraceContext(trace_id=info.trace_id)
                if info.trace_id is not None and TRACE_ID.fullmatch(info.trace_id)
                else None
            )
            with propagate_attributes(user_id=info.user_ref):
                observation = self._client.start_observation(
                    name=info.prompt_id,
                    as_type="generation",
                    model=info.model,
                    version=info.prompt_id,
                    trace_context=context,
                )
        except Exception as error:
            log.warning("llm_trace_failed", error_type=type(error).__name__)
            return _NoopGeneration()
        return _LangfuseGeneration(observation, info)

    def flush(self) -> None:
        try:
            self._client.flush()
        except Exception as error:
            log.warning("llm_trace_failed", error_type=type(error).__name__)


def build_recorder(settings: Settings) -> Recorder:
    """A Langfuse recorder when both keys are set, otherwise one that sends nothing."""
    if settings.langfuse_public_key is None or settings.langfuse_secret_key is None:
        return NoopRecorder()
    client = Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key.get_secret_value(),
        host=settings.langfuse_host,
        release=settings.release,
        # Its own tracer provider: nothing from the API's spans is sent to Langfuse.
        tracer_provider=TracerProvider(resource=Resource.create({"service.name": SERVICE})),
    )
    return LangfuseRecorder(client)
