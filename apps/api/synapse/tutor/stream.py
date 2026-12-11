"""Stream a tutor reply to the browser, with no transaction open while it runs.

`ReplyStream.prime` reserves the budget and starts the model call; a refusal (budget or breaker)
therefore surfaces before any byte is sent, as an ordinary problem response. `frames` then yields
`msg.delta` events and, last, stores the text and yields `msg.done` (or stores the partial text as
`failed` and yields `msg.error`). Storing is its own short transaction on each side of the call.

A deliberate trade-off: the response starts only once the model's first piece has arrived, so a
budget or breaker refusal is a plain 402/503 rather than a `msg.error` after `msg.start`.

The row is leased: the stream moves `updated_at` forward while it runs, and only the stream whose
lease still matches can finish the row. A sweep or a retry takes the row away; the old stream's
final write then stores nothing and the client is told with `msg.error`, never `msg.done`.
"""

import asyncio
import time
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, suppress
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

import structlog

from synapse.budget.service import BreakerOpenError, BudgetExceededError
from synapse.platform.db import Database
from synapse.platform.llm.errors import LlmOutputInvalid, LlmProviderError
from synapse.platform.llm.gateway import LlmGateway, LlmResult, StreamPiece
from synapse.platform.telemetry.metrics import record_first_token
from synapse.tutor import service
from synapse.tutor.core.events import MsgDelta, MsgDone, MsgError, MsgRelate, MsgStart, frame

log = structlog.get_logger("synapse.tutor")

# Only these mean "the tutor cannot answer right now": the learner is refused with a problem.
REFUSALS: Final = (BudgetExceededError, BreakerOpenError)
HEARTBEAT_SECONDS: Final = 60.0  # well inside the 5 minutes after which a reply is stale


class _LeaseLost(Exception):  # noqa: N818 - internal; the sweeper or a retry took the row
    pass


def _code(error: BaseException) -> str:
    if isinstance(error, LlmProviderError | LlmOutputInvalid):
        return "provider_error"
    if isinstance(error, asyncio.CancelledError | GeneratorExit):
        return "cancelled"
    return "tutor_failed"


class ReplyStream:
    def __init__(
        self,
        database: Database,
        gateway: LlmGateway,
        user_id: UUID,
        reply: service.Reply,
        *,
        started: float,
    ) -> None:
        self._database = database
        self._gateway = gateway
        self._user_id = user_id
        self._reply = reply
        self._started = started
        self._pieces: AsyncGenerator[StreamPiece] | None = None
        self._first: StreamPiece | None = None
        self._error: BaseException | None = None
        self._text: list[str] = []
        self._lease = reply.lease
        self._beat_at = time.monotonic()
        self._write: asyncio.Task[bool] | None = None

    async def _persist(self, error_code: str | None, result: LlmResult | None) -> bool:
        try:
            async with self._database.user_tx(self._user_id) as uow:
                return await service.finish_reply(
                    uow,
                    self._reply.message_id,
                    content="".join(self._text),
                    error_code=error_code,
                    prompt_id=None if result is None else result.prompt_id,
                    model=None if result is None else result.model,
                    lease=self._lease,
                    now=datetime.now(UTC),
                )
        except Exception as error:
            log.error("reply_store_failed", error_type=type(error).__name__)
            return False

    async def _store(self, error_code: str | None, result: LlmResult | None = None) -> bool:
        """The second short transaction, run once and kept running if the client leaves (the
        first caller's outcome wins). True only when the row was stored; a failed write is
        logged and the sweeper fails the row later."""
        if self._write is None:
            self._write = asyncio.ensure_future(self._persist(error_code, result))
        return await asyncio.shield(self._write)

    async def _beat(self) -> None:
        """Keep the lease fresh while the model streams. A database hiccup is not fatal;
        losing the row is."""
        self._beat_at = time.monotonic()
        now = datetime.now(UTC)
        try:
            async with self._database.user_tx(self._user_id) as uow:
                kept = await service.heartbeat(
                    uow, self._reply.message_id, lease=self._lease, now=now
                )
        except Exception as error:
            log.warning("reply_heartbeat_failed", error_type=type(error).__name__)
            return
        if not kept:
            raise _LeaseLost
        self._lease = now

    async def abort(self) -> None:
        """Run when the response ends however it ends (also before `frames` ever started):
        close the model call, which settles its budget, and store anything still `streaming`."""
        if self._pieces is not None:
            with suppress(Exception):
                await asyncio.shield(self._pieces.aclose())
        if self._write is None:
            await self._store("cancelled")

    async def prime(self) -> None:
        """Start the call and wait for its first piece. Raises the budget or breaker refusal
        (after marking the reply failed); any other failure is kept and sent as `msg.error`."""
        self._pieces = self._gateway.stream(
            service.PROMPT_ID, self._reply.variables, user_id=self._user_id
        )
        try:
            self._first = await anext(self._pieces)
        except StopAsyncIteration:
            self._first = None
        except REFUSALS:
            await self._store("refused")
            raise
        except asyncio.CancelledError:
            await self._store("cancelled")
            raise
        except Exception as error:
            self._error = error

    async def frames(self) -> AsyncGenerator[str]:
        reply = self._reply
        result: LlmResult | None = None
        try:
            yield frame(
                MsgStart(
                    message_id=reply.message_id,
                    thread_id=reply.thread_id,
                    learner_message_id=reply.learner_message_id,
                )
            )
            if reply.relate is not None:
                yield frame(
                    MsgRelate(
                        message_id=reply.message_id,
                        anchor_concept_id=reply.relate.concept_id,
                        anchor_message_id=reply.relate.message_id,
                    )
                )
            if self._error is None and self._pieces is not None:
                try:
                    async with aclosing(self._pieces):
                        async for piece in self._all():
                            if piece.done is not None:
                                result = piece.done
                                continue
                            text = piece.text.replace("\x00", "")  # Postgres text cannot hold it
                            if not text:
                                continue
                            if not self._text:
                                record_first_token(time.perf_counter() - self._started)
                            elif time.monotonic() - self._beat_at >= HEARTBEAT_SECONDS:
                                await self._beat()
                            self._text.append(text)
                            yield frame(MsgDelta(message_id=reply.message_id, text=text))
                except Exception as error:
                    self._error = error
                if self._error is None and not self._text:
                    self._error = LlmOutputInvalid("empty reply")  # nothing to show or keep
            if self._error is not None:
                code = _code(self._error)
                log.warning("reply_failed", reason=code)
                await self._store(code)
                yield frame(MsgError(message_id=reply.message_id, code=code))
                return
            if await self._store(None, result):
                yield frame(MsgDone(message_id=reply.message_id))
            else:
                yield frame(MsgError(message_id=reply.message_id, code="store_failed"))
        finally:
            if self._write is None:  # the client left, or the task was cancelled
                await self._store("cancelled")

    async def _all(self) -> AsyncIterator[StreamPiece]:
        assert self._pieces is not None  # noqa: S101 - `prime` ran first
        if self._first is not None:
            yield self._first
        async for piece in self._pieces:
            yield piece
