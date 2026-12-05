"""One deadline for a whole gateway call: retries inside an adapter share it."""

import asyncio
import types
from collections.abc import AsyncGenerator
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from synapse.platform.llm.adapters.base import Chunk, Completion, LlmRequest, Usage
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.errors import LlmError
from tests.llm import GOOD_SCHEMA, Facts, FakeBudget, FakeRecorder, gateway, write_prompt

pytestmark = pytest.mark.anyio

DEADLINE = 0.05
GOOD = '{"title": "T", "points": ["a"]}'


@pytest.fixture
def root(tmp_path: Path, schemas: types.ModuleType) -> Path:
    write_prompt(tmp_path, "plain", 1, "Say hi.", role="large")
    write_prompt(tmp_path, "facts", 1, "Facts.", schema=GOOD_SCHEMA)
    return tmp_path


class Slow:
    """An adapter that retries inside itself and never gets an answer in time."""

    def __init__(self) -> None:
        self.attempts = 0

    async def complete(self, request: LlmRequest) -> Completion:
        for _ in range(3):
            self.attempts += 1
            await asyncio.sleep(10)
        raise AssertionError("the deadline should have ended the call")

    async def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
        yield Chunk(text="first ")
        await asyncio.sleep(10)
        yield Chunk(usage=Usage(1, 1))


async def test_a_slow_generate_fails_as_an_llm_error_and_releases_the_hold(root: Path) -> None:
    recorder, budget, slow = FakeRecorder(), FakeBudget(), Slow()
    gw = gateway(root, recorder, slow, budget=budget, deadline_seconds=DEADLINE)
    with pytest.raises(LlmError, match="timeout"):
        await gw.generate("plain@v1", user_id=_user())
    assert slow.attempts == 1  # the first attempt used up the whole deadline
    assert budget.events == [("reserve", None), ("release", None)]
    assert recorder.only.results[0].error_code == "llm_provider: timeout"


async def test_a_slow_structured_call_fails_the_same_way(root: Path) -> None:
    budget = FakeBudget()
    gw = gateway(root, FakeRecorder(), Slow(), budget=budget, deadline_seconds=DEADLINE)
    with pytest.raises(LlmError, match="timeout"):
        await gw.structured(Facts, "facts@v1", user_id=_user())
    assert budget.events == [("reserve", None), ("release", None)]


async def test_a_stream_that_stalls_keeps_its_pieces_then_fails_and_releases(root: Path) -> None:
    recorder, budget = FakeRecorder(), FakeBudget()
    gw = gateway(root, recorder, Slow(), budget=budget, deadline_seconds=DEADLINE)
    seen: list[str] = []
    with pytest.raises(LlmError, match="timeout"):
        async for piece in gw.stream("plain@v1", user_id=_user()):
            seen.append(piece.text)
    assert seen == ["first "]
    assert budget.events == [("reserve", None), ("release", None)]


async def test_a_consumer_that_leaves_cannot_hold_the_call_past_the_deadline(root: Path) -> None:
    budget = FakeBudget()
    gw = gateway(root, FakeRecorder(), Slow(), budget=budget, deadline_seconds=DEADLINE)
    pieces = gw.stream("plain@v1", user_id=_user())
    assert (await anext(pieces)).text == "first "
    # The provider stalls after the consumer is gone: closing must still end within the deadline.
    await asyncio.wait_for(pieces.aclose(), timeout=DEADLINE * 40)
    assert budget.events == [("reserve", None), ("release", None)]


async def test_calls_inside_the_deadline_are_untouched(root: Path) -> None:
    fixture = FixtureAdapter({"plain@v1": "hello", "facts@v1": GOOD})
    gw = gateway(root, FakeRecorder(), fixture, deadline_seconds=5)
    assert (await gw.generate("plain@v1")).text == "hello"
    assert (await gw.structured(Facts, "facts@v1")).value.title == "T"
    pieces = [p async for p in gw.stream("plain@v1")]
    assert pieces[-1].done is not None


async def test_a_slow_consumer_is_not_timed_out_between_pieces(root: Path) -> None:
    fixture = FixtureAdapter({"plain@v1": "x" * 400})
    gw = gateway(root, FakeRecorder(), fixture, deadline_seconds=DEADLINE)
    text = ""
    async for piece in gw.stream("plain@v1"):
        await asyncio.sleep(DEADLINE / 5)  # waits of its own, outside the provider's
        text += piece.text
    assert text == "x" * 400


def _user() -> UUID:
    return uuid4()
