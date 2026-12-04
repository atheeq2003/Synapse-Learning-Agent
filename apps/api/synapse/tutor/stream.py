"""Stream a tutor reply to the browser, with no transaction open while it runs (AD-12).

`ReplyStream.prime` reserves the budget and starts the model call; a refusal (budget or breaker)
therefore surfaces before any byte is sent, as an ordinary problem response. `frames` then yields
`msg.delta` events and, last, stores the text and yields `msg.done` (or stores the partial text as
`failed` and yields `msg.error`). Storing is its own short transaction on each side of the call.
"""

import asyncio
import time
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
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
from synapse.tutor.core.events import MsgDelta, MsgDone, MsgError, MsgStart, frame

log = structlog.get_logger("synapse.tutor")

# Only these mean "the tutor cannot answer right now": the learner is refused with a problem.
REFUSALS: Final = (BudgetExceededError, BreakerOpenError)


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
        self._stored = False

    async def _store(self, error_code: str | None, result: LlmResult | None = None) -> bool:
        """The second short transaction. A failure is logged: the sweeper fails the row later."""
        if self._stored:
            return True
        self._stored = True
        try:
            async with self._database.user_tx(self._user_id) as uow:
                await service.finish_reply(
                    uow,
                    self._reply.message_id,
                    content="".join(self._text),
                    error_code=error_code,
                    prompt_id=None if result is None else result.prompt_id,
                    model=None if result is None else result.model,
                    now=datetime.now(UTC),
                )
        except Exception as error:
            log.error("reply_store_failed", error_type=type(error).__name__)
            return False
        return True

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
            await asyncio.shield(self._store("cancelled"))
            raise
        except Exception as error:
            self._error = error

    async def frames(self) -> AsyncIterator[str]:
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
            if self._error is None and self._pieces is not None:
                try:
                    async with aclosing(self._pieces):
                        async for piece in self._all():
                            if piece.done is not None:
                                result = piece.done
                                continue
                            if not self._text:
                                record_first_token(time.perf_counter() - self._started)
                            self._text.append(piece.text)
                            yield frame(MsgDelta(message_id=reply.message_id, text=piece.text))
                except Exception as error:
                    self._error = error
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
            if not self._stored:  # the client left, or the task was cancelled
                await asyncio.shield(self._store("cancelled"))

    async def _all(self) -> AsyncIterator[StreamPiece]:
        assert self._pieces is not None  # noqa: S101 - `prime` ran first
        if self._first is not None:
            yield self._first
        async for piece in self._pieces:
            yield piece
