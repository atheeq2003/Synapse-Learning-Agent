"""The nightly purge of LLM debug text kept in Langfuse (ADR 0009).

Every night the job lists the traces whose calls started more than 30 days ago and asks Langfuse to
delete them by trace id, a batch at a time, spaced to stay within the plan's call rate. The listing
is limited to this instance's environment name, so other instances' traces are never touched.
Langfuse deletes asynchronously, so a trace can still be listed the next night; the job asks again.
Where the plan keeps traces for 30 days itself, the job only counts what is still older.

The job holds no learner text. It works from trace ids and start times, and logs counts only. A
Langfuse error propagates to the Celery task, which retries with backoff; a batch that was already
deleted is not an error, so a partial run can be repeated.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal, Protocol

import structlog

from synapse.platform.settings import Settings
from synapse.platform.telemetry import metrics

RETENTION: Final = timedelta(days=30)
MAX_TRACES_PER_RUN: Final = 5000  # a larger backlog clears over the following nights
BATCH: Final = 100  # trace ids per delete call
MAX_LIST_PAGES: Final = 50  # a bound, so a misbehaving server cannot keep the job listing

log = structlog.get_logger("synapse.platform.llm")


class TraceStore(Protocol):
    async def list_old(self, before: datetime, cursor: str | None) -> tuple[list[str], str | None]:
        """One page of trace ids whose calls started before `before`, and the next cursor."""
        ...

    async def delete(self, trace_ids: list[str]) -> None:
        """Ask for these traces to be deleted. Deleting a trace already gone is not an error."""
        ...


@dataclass(frozen=True)
class PurgeReport:
    mode: Literal["purge", "check"]
    listed: int  # old trace ids found this run
    requested: int  # ids sent for deletion (always 0 in check mode)


class Pacer:
    """Spaces the job's Langfuse calls so that no more than `calls_per_minute` go out a minute."""

    def __init__(
        self,
        calls_per_minute: int,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._gap = 60.0 / calls_per_minute
        self._sleep = sleep
        self._called = False

    async def wait(self) -> None:
        if self._called:
            await self._sleep(self._gap)
        self._called = True


def purge_enabled(settings: Settings) -> bool:
    """On for the hosted instance; on self-host only when LLM_TRACE_CONTENT is true. Needs keys."""
    if settings.langfuse_public_key is None or settings.langfuse_secret_key is None:
        return False
    return settings.instance_mode == "hosted" or settings.llm_trace_content is True


async def run_purge(
    store: TraceStore,
    *,
    now: datetime,
    keeps_30_days: bool,
    calls_per_minute: int,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> PurgeReport:
    """List the traces older than the retention, then delete them batch by batch (or only check)."""
    mode: Literal["purge", "check"] = "check" if keeps_30_days else "purge"
    pacer = Pacer(calls_per_minute, sleep)
    before = now - RETENTION
    found: dict[str, None] = {}
    listed: list[str] = []
    requested = 0
    try:
        cursor: str | None = None
        for _ in range(MAX_LIST_PAGES):
            await pacer.wait()
            ids, cursor = await store.list_old(before, cursor)
            found.update(dict.fromkeys(ids))
            if cursor is None or len(found) >= MAX_TRACES_PER_RUN:
                break
        listed = list(found)[:MAX_TRACES_PER_RUN]

        if mode == "check":
            log.info("llm_trace_purge_done", mode=mode, listed=len(listed), requested=0)
            return PurgeReport(mode=mode, listed=len(listed), requested=0)

        for start in range(0, len(listed), BATCH):
            batch = listed[start : start + BATCH]
            await pacer.wait()
            await store.delete(batch)
            requested += len(batch)
            metrics.add_traces_purged(len(batch))
    except Exception:
        # Counts only. The error itself goes on to the Celery task, which retries it with backoff.
        log.warning("llm_trace_purge_failed", mode=mode, listed=len(listed), requested=requested)
        raise
    log.info("llm_trace_purge_done", mode=mode, listed=len(listed), requested=requested)
    return PurgeReport(mode=mode, listed=len(listed), requested=requested)
