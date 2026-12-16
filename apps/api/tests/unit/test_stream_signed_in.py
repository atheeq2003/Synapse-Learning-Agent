"""A live map or extension stream of a caller whose session stopped working sends nothing more
and reads nothing from Redis or the database."""

from typing import Any, cast
from uuid import UUID

import pytest
from redis.asyncio import Redis

from synapse.graph.extendstream import ExtensionStreamer
from synapse.graph.extendstream import Plan as ExtensionPlan
from synapse.graph.mapstream import MapStreamer
from synapse.graph.mapstream import Plan as MapPlan
from synapse.platform.db import Database

pytestmark = pytest.mark.anyio

OWNER = UUID(int=7)
BUILD = UUID("7f0c4d5e-1111-4222-8333-955555555555")
EXTENSION = UUID("7f0c4d5e-1111-4222-8333-966666666666")


class NoRedis:
    """Any read is a failure: a signed-out caller's stream must not reach Redis."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"a signed-out stream read Redis ({name})")


class NoDatabase:
    def user_tx(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a signed-out stream read the database")


async def signed_out() -> bool:
    return False


async def test_a_live_map_stream_of_a_signed_out_caller_sends_only_the_connection_comment() -> None:
    streamer = MapStreamer(database=cast(Database, NoDatabase()), redis=cast(Redis, NoRedis()))
    plan = MapPlan("live", OWNER, "0-0", build_id=BUILD)
    frames = [chunk async for chunk in streamer.frames(plan, started=0.0, signed_in=signed_out)]
    assert frames == [": connected\n\n"]


async def test_a_live_extension_stream_of_a_signed_out_caller_sends_only_the_connection() -> None:
    streamer = ExtensionStreamer(
        database=cast(Database, NoDatabase()), redis=cast(Redis, NoRedis())
    )
    plan = ExtensionPlan(user_id=OWNER, extension_id=EXTENSION, cursor="0-0")
    frames = [chunk async for chunk in streamer.frames(plan, started=0.0, signed_in=signed_out)]
    assert frames == [": connected\n\n"]
