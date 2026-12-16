"""The run stream's reader against a fake Redis: resume after an entry id without duplicates, the
snapshot from the row once the stream is gone, and the end of a live stream."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from synapse.agents import stream as agent_stream
from synapse.agents.core.events import AgentResult, AgentRoute, AgentStep, AgentStopped, encode
from synapse.agents.core.stops import StopReason
from synapse.agents.repository import RunRow
from synapse.agents.stream import AgentStreamer, Plan, snapshot_events

pytestmark = pytest.mark.anyio

RUN = UUID("7f0c4d5e-1111-4222-8333-944444444444")
OWNER = UUID(int=9)
NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)


def row(**changes: Any) -> RunRow:
    values: dict[str, Any] = {
        "id": RUN,
        "user_id": OWNER,
        "route": "tutor",
        "status": "finished",
        "stop_reason": "done",
        "cancelled": False,
        "cancel_requested": False,
        "answer": "Here it is.",
        "answer_specialist": "tutor",
        "steps": 2,
        "cost_musd": 120,
        "reserved_musd": 500,
        "reservation_id": None,
        "ended_at": NOW,
        "lease_until": None,
    }
    values.update(changes)
    return RunRow(**values)


def entry_id(sequence: int) -> str:
    return f"1700000000000-{sequence}"


class FakeRedis:
    """Only what the reader calls: streams as ordered entries, and reads after a cursor."""

    def __init__(self, entries: list[tuple[str, Any]] | None = None) -> None:
        self.entries = entries or []

    async def exists(self, key: str) -> int:
        return 1 if self.entries else 0

    async def xread(
        self, streams: dict[str, str], count: int | None = None, block: int | None = None
    ) -> list[Any]:
        ((key, cursor),) = streams.items()
        after = tuple(int(part) for part in cursor.split("-"))
        found = [
            (entry.encode(), {b"type": event.type.encode(), b"data": encode(event).encode()})
            for entry, event in self.entries
            if tuple(int(part) for part in entry.split("-")) > after
        ][: count or None]
        return [(key.encode(), found)] if found else []


def events_of(frames: list[str]) -> list[tuple[str | None, str]]:
    """(entry id, event name) per frame, for the frames that are events (not pings)."""
    out: list[tuple[str | None, str]] = []
    for frame in frames:
        if frame.startswith(":"):
            continue
        lines = frame.strip().split("\n")
        entry = next((line[4:] for line in lines if line.startswith("id: ")), None)
        name = next(line[7:] for line in lines if line.startswith("event: "))
        out.append((entry, name))
    return out


async def _still_signed_in() -> bool:
    return True


async def collect(streamer: AgentStreamer, plan: Plan) -> list[str]:
    return [chunk async for chunk in streamer.frames(plan, signed_in=_still_signed_in)]


def streamer(redis: FakeRedis) -> AgentStreamer:
    return AgentStreamer(database=None, redis=redis, ping_seconds=0.01)  # type: ignore[arg-type]


async def test_a_finished_run_without_its_stream_is_sent_from_the_row() -> None:
    plan = Plan("snapshot", RUN, "0-0", OWNER, row(), resumed=False)
    frames = await collect(streamer(FakeRedis()), plan)
    assert frames[0] == ": connected\n\n"
    assert [name for _, name in events_of(frames)] == [
        "agent.route",
        "agent.result",
        "agent.stopped",
    ]
    assert all(entry is None for entry, _ in events_of(frames))  # a snapshot has no entry ids


async def test_the_snapshot_of_a_queued_run_has_no_route_yet() -> None:
    assert snapshot_events(row(status="queued", route="pending", stop_reason=None)) == []


async def test_a_run_that_ended_unrouted_snapshots_an_empty_route_and_its_stop() -> None:
    events = snapshot_events(row(route="none", answer=None, stop_reason="unroutable"))
    assert [type(event) for event in events] == [AgentRoute, AgentStopped]
    assert events[1].stop_reason is StopReason.UNROUTABLE  # type: ignore[union-attr]


async def test_an_unroutable_run_snapshots_its_plain_message_on_its_stop() -> None:
    message = "I can't help with that here."
    events = snapshot_events(row(route="none", answer=message, stop_reason="unroutable"))
    assert events[-1].message == message  # type: ignore[union-attr]


async def test_a_finished_run_carries_no_message_on_its_stop() -> None:
    events = snapshot_events(row())
    assert isinstance(events[-1], AgentStopped)
    assert events[-1].message is None


def stream_of_a_finished_run() -> list[tuple[str, Any]]:
    return [
        (entry_id(0), AgentRoute(route=["tutor"])),
        (entry_id(1), AgentStep(specialist="tutor", step=1, cost_musd=40)),
        (entry_id(2), AgentResult(specialist="tutor", text="Here it is.")),
        (entry_id(3), AgentStopped(stop_reason=StopReason.DONE, cancelled=False, steps=1)),
    ]


async def test_a_finished_stream_is_read_from_the_start_with_its_entry_ids() -> None:
    plan = Plan("drain", RUN, "0-0", OWNER, row(), resumed=False)
    frames = await collect(streamer(FakeRedis(stream_of_a_finished_run())), plan)
    assert events_of(frames) == [
        (entry_id(0), "agent.route"),
        (entry_id(1), "agent.step"),
        (entry_id(2), "agent.result"),
        (entry_id(3), "agent.stopped"),
    ]


async def test_a_reconnect_after_an_entry_gets_only_what_came_later() -> None:
    plan = Plan("drain", RUN, entry_id(1), OWNER, row(), resumed=True)
    frames = await collect(streamer(FakeRedis(stream_of_a_finished_run())), plan)
    assert events_of(frames) == [(entry_id(2), "agent.result"), (entry_id(3), "agent.stopped")]


async def test_a_reconnect_after_the_last_entry_gets_nothing_twice() -> None:
    plan = Plan("drain", RUN, entry_id(3), OWNER, row(), resumed=True)
    frames = await collect(streamer(FakeRedis(stream_of_a_finished_run())), plan)
    assert events_of(frames) == []


async def test_a_drain_without_a_stop_on_the_stream_closes_with_the_row_stop() -> None:
    partial = stream_of_a_finished_run()[:2]
    plan = Plan("drain", RUN, "0-0", OWNER, row(), resumed=False)
    frames = await collect(streamer(FakeRedis(partial)), plan)
    assert events_of(frames)[-1] == (None, "agent.stopped")


async def test_a_live_stream_ends_at_its_stop_and_sends_no_snapshot() -> None:
    plan = Plan("live", RUN, "0-0", OWNER, row(status="running", stop_reason=None), resumed=False)
    frames = await collect(streamer(FakeRedis(stream_of_a_finished_run())), plan)
    assert events_of(frames)[-1] == (entry_id(3), "agent.stopped")
    assert len(events_of(frames)) == 4


async def test_a_live_stream_whose_run_ended_without_a_stop_sends_the_row_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def ended(self: AgentStreamer, user_id: UUID, run_id: UUID) -> bool:
        return True

    async def row_of(self: AgentStreamer, user_id: UUID, run_id: UUID) -> Any:
        return row()

    monkeypatch.setattr(AgentStreamer, "_ended", ended)
    monkeypatch.setattr(AgentStreamer, "_row", row_of)
    stream = stream_of_a_finished_run()[:2]
    plan = Plan("live", RUN, "0-0", OWNER, row(status="running", stop_reason=None), resumed=False)
    frames = await collect(streamer(FakeRedis(stream)), plan)
    assert events_of(frames)[-1] == (None, "agent.stopped")
    assert agent_stream.snapshot_events(row())  # the row holds what the snapshot needs


def test_the_snapshot_names_the_specialist_that_gave_the_answer() -> None:
    events = snapshot_events(row(route="map,tutor", answer="Map done.", answer_specialist="map"))
    results = [event for event in events if isinstance(event, AgentResult)]
    assert [(event.specialist, event.text) for event in results] == [("map", "Map done.")]


def stream_of_a_running_run() -> list[tuple[str, Any]]:
    return [
        (entry_id(1), AgentStep(specialist="tutor", step=1, cost_musd=40)),
        (entry_id(2), AgentStep(specialist="tutor", step=2, cost_musd=40)),
    ]


async def test_a_live_stream_ends_when_the_session_stops_working() -> None:
    # The run is still going and two steps are in the stream. The caller is signed in for the
    # first read, then the session is revoked: nothing after that is sent.
    answers = iter([True, False])

    async def signed_in() -> bool:
        return next(answers, False)

    plan = Plan("live", RUN, "0-0", OWNER, row(status="running", stop_reason=None), resumed=False)
    frames = [
        chunk
        async for chunk in streamer(FakeRedis(stream_of_a_running_run())).frames(
            plan, signed_in=signed_in
        )
    ]
    assert frames[0] == ": connected\n\n"
    assert [name for _, name in events_of(frames)] == ["agent.step", "agent.step"]


async def test_a_live_stream_of_a_signed_out_caller_reads_nothing() -> None:
    async def signed_out() -> bool:
        return False

    plan = Plan("live", RUN, "0-0", OWNER, row(status="running", stop_reason=None), resumed=False)
    frames = [
        chunk
        async for chunk in streamer(FakeRedis(stream_of_a_running_run())).frames(
            plan, signed_in=signed_out
        )
    ]
    assert frames == [": connected\n\n"]
