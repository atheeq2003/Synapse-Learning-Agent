from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from synapse.errors import RateLimitedError
from synapse.http import stream_slots

pytestmark = pytest.mark.anyio


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        self.values[key] = self.values.get(key, 0) + 1
        return self.values[key]

    async def decr(self, key: str) -> int:
        self.values[key] = self.values.get(key, 0) - 1
        return self.values[key]

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)

    async def expire(self, key: str, seconds: int) -> None:
        return None


def request_for(redis: FakeRedis, host: str = "10.0.0.1") -> Any:
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(redis=redis)),
        client=SimpleNamespace(host=host),
    )


def principal(*, demo: bool = False) -> Any:
    return SimpleNamespace(user_id=uuid4(), is_demo=demo)


async def frames(*items: bytes) -> AsyncIterator[bytes]:
    for item in items:
        yield item


async def broken() -> AsyncIterator[bytes]:
    yield b"a"
    raise RuntimeError("stream broke")


async def test_the_seventh_open_stream_is_refused_and_a_closed_one_frees_a_slot() -> None:
    redis, me = FakeRedis(), principal()
    request = request_for(redis)
    keys = [await stream_slots.take(request, me) for _ in range(stream_slots.MAX_OPEN_STREAMS)]
    with pytest.raises(RateLimitedError):
        await stream_slots.take(request, me)
    # The refused attempt did not keep its slot.
    assert redis.values[keys[0]] == stream_slots.MAX_OPEN_STREAMS
    await stream_slots.release(request.app.state.redis, keys[0])
    await stream_slots.take(request, me)


async def test_a_slot_is_released_when_the_stream_ends_or_fails() -> None:
    redis, me = FakeRedis(), principal()
    request = request_for(redis)
    key = await stream_slots.take(request, me)
    assert [f async for f in stream_slots.held(request, key, frames(b"a", b"b"))] == [b"a", b"b"]
    assert key not in redis.values

    key = await stream_slots.take(request, me)
    with pytest.raises(RuntimeError):
        _ = [f async for f in stream_slots.held(request, key, broken())]
    assert key not in redis.values


async def test_each_learner_has_their_own_slots() -> None:
    request = request_for(FakeRedis())
    first, second = principal(), principal()
    for _ in range(stream_slots.MAX_OPEN_STREAMS):
        await stream_slots.take(request, first)
    await stream_slots.take(request, second)


async def test_demo_visitors_are_counted_by_address_not_as_one_user() -> None:
    redis = FakeRedis()
    a, b = principal(demo=True), principal(demo=True)
    here, there = request_for(redis, "1.1.1.1"), request_for(redis, "2.2.2.2")
    assert stream_slots.slot_key(here, a) == stream_slots.slot_key(here, b)
    assert stream_slots.slot_key(here, a) != stream_slots.slot_key(there, a)


async def test_a_lapsed_slot_does_not_go_below_zero() -> None:
    redis = FakeRedis()
    await stream_slots.release(redis, "streams:x")  # type: ignore[arg-type]
    assert "streams:x" not in redis.values
