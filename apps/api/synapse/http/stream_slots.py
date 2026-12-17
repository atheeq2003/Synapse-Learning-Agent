"""A cap on the event streams one learner holds open at the same time.

A stream keeps a connection and a Redis read for as long as it lasts, and the rate limits only bound
how fast streams are opened. Each open stream takes a slot; a seventh is refused with 429
`rate_limited`. A slot is released when the stream ends, and also lapses by itself, so a stream that
never started cannot lock a learner out for long.

A visitor of the demo account shares one user with every other visitor, so a demo slot is counted
per client address instead.
"""

from collections.abc import AsyncIterator
from typing import Final

from fastapi import Request
from redis.asyncio import Redis

from synapse.errors import RateLimitedError
from synapse.http.session import Principal

MAX_OPEN_STREAMS: Final = 6
# A slot lapses after this long, in case its release never ran (a killed worker, a lost connection).
SLOT_LAPSE_SECONDS: Final = 900
# Hint sent with the refusal: a stream usually ends within seconds of a page change.
RETRY_AFTER_SECONDS: Final = 5


def slot_key(request: Request, principal: Principal) -> str:
    if principal.is_demo:
        host = request.client.host if request.client else "unknown"
        return f"streams:demo:{host}"
    return f"streams:{principal.user_id}"


async def take(request: Request, principal: Principal) -> str:
    """Take a slot, or raise `RateLimitedError`. Returns the key to release."""
    redis: Redis = request.app.state.redis
    key = slot_key(request, principal)
    count = await redis.incr(key)
    await redis.expire(key, SLOT_LAPSE_SECONDS)
    if count > MAX_OPEN_STREAMS:
        await release(redis, key)
        raise RateLimitedError(RETRY_AFTER_SECONDS)
    return key


async def release(redis: Redis, key: str) -> None:
    if await redis.decr(key) <= 0:
        # The slot had lapsed and was counted again from zero: do not go below it.
        await redis.delete(key)


async def held(
    request: Request, key: str, frames: AsyncIterator[bytes | str]
) -> AsyncIterator[bytes | str]:
    """Pass the frames through and release the slot when the stream ends, however it ends."""
    redis: Redis = request.app.state.redis
    try:
        async for frame in frames:
            yield frame
    finally:
        await release(redis, key)
