"""Records one Langfuse generation per call: the only file that imports the Langfuse SDK.

`Recorder` is the small interface the gateway uses, so tests pass a fake and an instance with no
Langfuse keys passes `NoopRecorder`. A failure here is logged and swallowed: tracing never fails
a learner's request. Text arrives only when the gateway decided it may be stored.
"""

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal, Protocol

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
        environment=settings.langfuse_environment,
        # Its own tracer provider: nothing from the API's spans is sent to Langfuse.
        tracer_provider=TracerProvider(resource=Resource.create({"service.name": SERVICE})),
    )
    return LangfuseRecorder(client)


# Account deletion: erase every trace a user's generations left in Langfuse.

ERASE_PAGE: Final = 1000  # observations asked for per page (the API's maximum)
ERASE_BATCH: Final = 100  # trace ids per delete call
ERASE_MAX_PAGES: Final = 50  # a bound, so a misbehaving server cannot loop the job forever


class TraceEraseError(Exception):
    """Langfuse could not be asked or did not answer: retry later. Only the error's class name is
    kept, because an SDK error may quote the request (which names the user's `user_ref`)."""


class TraceEraser(Protocol):
    async def erase(self, user_ref: str) -> int:
        """Delete the traces of this `user_ref`, query again, and return how many remain.

        Langfuse deletes asynchronously, so a non-zero answer means "not confirmed yet": the
        caller retries later, it does not treat it as done.
        """
        ...


class NoopEraser:
    """Used when Langfuse is not configured: nothing was ever sent, so nothing remains."""

    async def erase(self, user_ref: str) -> int:
        return 0


class LangfuseEraser:
    def __init__(self, client: Langfuse) -> None:
        self._api: Any = client.api

    async def erase(self, user_ref: str) -> int:
        try:
            return await asyncio.to_thread(self._erase, user_ref)
        except Exception as error:
            raise TraceEraseError(type(error).__name__) from None

    def _trace_ids(self, user_ref: str) -> list[str]:
        found: dict[str, None] = {}
        cursor: str | None = None
        for _ in range(ERASE_MAX_PAGES):
            page = self._api.observations.get_many(
                user_id=user_ref, fields="core", limit=ERASE_PAGE, cursor=cursor
            )
            found.update(dict.fromkeys(item.trace_id for item in page.data if item.trace_id))
            cursor = page.meta.cursor
            if not cursor:
                break
        return list(found)

    def _erase(self, user_ref: str) -> int:
        ids = self._trace_ids(user_ref)
        for start in range(0, len(ids), ERASE_BATCH):
            self._api.trace.delete_multiple(trace_ids=ids[start : start + ERASE_BATCH])
        return len(self._trace_ids(user_ref))


# The nightly purge: start-time listing and batch delete, through the same SDK API.

PURGE_PAGE: Final = 1000  # observations per list call (the API's maximum)


class LangfuseTraceStore:
    """What the nightly purge needs from Langfuse. Lists only the `core` fields (ids and times),
    so no input or output text is read."""

    def __init__(self, client: Langfuse, environment: str) -> None:
        self._api: Any = client.api
        self._environment = environment

    async def list_old(self, before: datetime, cursor: str | None) -> tuple[list[str], str | None]:
        try:
            return await asyncio.to_thread(self._list, before, cursor)
        except Exception as error:
            raise TraceEraseError(type(error).__name__) from None

    async def delete(self, trace_ids: list[str]) -> None:
        try:
            await asyncio.to_thread(self._api.trace.delete_multiple, trace_ids=list(trace_ids))
        except Exception as error:
            raise TraceEraseError(type(error).__name__) from None

    def _list(self, before: datetime, cursor: str | None) -> tuple[list[str], str | None]:
        page = self._api.observations.get_many(
            fields="core",
            limit=PURGE_PAGE,
            cursor=cursor,
            to_start_time=before,
            environment=self._environment,
        )
        ids = [item.trace_id for item in page.data if item.trace_id]
        return ids, page.meta.cursor or None


def build_trace_store(settings: Settings) -> LangfuseTraceStore | None:
    """A store for the nightly purge when both Langfuse keys are set, otherwise None."""
    if settings.langfuse_public_key is None or settings.langfuse_secret_key is None:
        return None
    return LangfuseTraceStore(
        Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key.get_secret_value(),
            host=settings.langfuse_host,
            release=settings.release,
            tracer_provider=TracerProvider(resource=Resource.create({"service.name": SERVICE})),
        ),
        settings.langfuse_environment,
    )


def build_eraser(settings: Settings) -> TraceEraser:
    """A Langfuse eraser when both keys are set, otherwise one that has nothing to erase."""
    if settings.langfuse_public_key is None or settings.langfuse_secret_key is None:
        return NoopEraser()
    return LangfuseEraser(
        Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key.get_secret_value(),
            host=settings.langfuse_host,
            release=settings.release,
            tracer_provider=TracerProvider(resource=Resource.create({"service.name": SERVICE})),
        )
    )


# Cost reads (the monthly cost report).

MUSD_PER_USD: Final = 1_000_000
COST_KEY: Final = "totalCost_sum"


class CostReadError(Exception):
    """Langfuse could not be asked or answered in the expected shape. Only the class name is kept
    (an SDK error may quote the query, which names a `user_ref`)."""


class CostReader(Protocol):
    async def traced_musd(self, user_ref: str, start: datetime, end: datetime) -> int:
        """The cost Langfuse recorded for this `user_ref` in `[start, end)`, in micro-USD."""
        ...


def cost_query(user_ref: str, environment: str, start: datetime, end: datetime) -> str:
    """The metrics query as JSON text. Timestamps are ISO 8601 with a zone."""
    return json.dumps(
        {
            "view": "observations",
            "metrics": [{"measure": "totalCost", "aggregation": "sum"}],
            "filters": [
                {"column": "userId", "operator": "=", "value": user_ref, "type": "string"},
                {"column": "environment", "operator": "=", "value": environment, "type": "string"},
            ],
            "fromTimestamp": start.isoformat(),
            "toTimestamp": end.isoformat(),
            "config": {"row_limit": 1},
        }
    )


def musd_from_response(data: list[dict[str, Any]]) -> int:
    """Read the summed cost from the response rows: none means nothing was recorded (0)."""
    if not data:
        return 0
    value = data[0].get(COST_KEY)
    if value is None:
        raise CostReadError("missing total")
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise CostReadError("total is not a number")
    return round(float(value) * MUSD_PER_USD)


class LangfuseCosts:
    def __init__(self, client: Langfuse, environment: str) -> None:
        self._api: Any = client.api
        self._environment = environment

    async def traced_musd(self, user_ref: str, start: datetime, end: datetime) -> int:
        try:
            return await asyncio.to_thread(self._total, user_ref, start, end)
        except CostReadError:
            raise
        except Exception as error:
            raise CostReadError(type(error).__name__) from None

    def _total(self, user_ref: str, start: datetime, end: datetime) -> int:
        query = cost_query(user_ref, self._environment, start, end)
        response = self._api.metrics.metrics(query=query)
        rows: list[dict[str, Any]] = list(response.data or [])
        return musd_from_response(rows)


def build_cost_reader(settings: Settings) -> LangfuseCosts | None:
    """A reader when both Langfuse keys are set, otherwise None (the report cannot run)."""
    if settings.langfuse_public_key is None or settings.langfuse_secret_key is None:
        return None
    client = Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key.get_secret_value(),
        host=settings.langfuse_host,
        release=settings.release,
        tracer_provider=TracerProvider(resource=Resource.create({"service.name": SERVICE})),
    )
    return LangfuseCosts(client, settings.langfuse_environment)
