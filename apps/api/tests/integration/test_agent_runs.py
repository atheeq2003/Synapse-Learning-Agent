"""Agent runs as jobs, through the real app on real Postgres and Redis: start, the problem+json
refusals, cancel, the stream and its resume, the snapshot fallback, the lease sweeper, and one run
end to end on the fixture model. The Celery send is a fake; the job is called directly."""

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan
from redis import Redis
from redis.asyncio import Redis as AsyncRedis

from synapse.agents import job as agent_job
from synapse.agents.config import load_agents_config
from synapse.agents.core.events import (
    AgentRoute,
    AgentStep,
    AgentStopped,
    encode,
    request_key,
    stream_key,
)
from synapse.agents.core.route import RouteDecision
from synapse.agents.core.stops import StopReason
from synapse.agents.runner import tools_by_name
from synapse.platform.db import Database, SchedDatabase
from synapse.platform.jobs import AGENT_QUEUE, AGENT_RUN_TASK
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.steps import FinalAnswer, ToolCall
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.llm import FakeRecorder, gateway, write_prompt
from tests.telemetry import LogCapture, memory_spans

pytestmark = pytest.mark.integration

PROMPT = "agent_loop@v1"
REQUEST = "quiz me on transformers"


@dataclass
class FakeCelery:
    sent: list[dict[str, Any]] = field(default_factory=list)

    def send_task(self, name: str, args: list[str], queue: str, headers: dict[str, str]) -> None:
        self.sent.append({"name": name, "args": args, "queue": queue, "headers": headers})

    def close(self) -> None: ...


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def user(api: Api) -> User:
    return Harness(api).user(confirm=True)


@pytest.fixture
def celery(api: Api) -> FakeCelery:
    fake = FakeCelery()
    api.client.app.state.celery = fake  # type: ignore[attr-defined]
    return fake


@pytest.fixture
def redis(stack: Stack) -> Iterator[Redis]:
    client = Redis.from_url(stack.redis_url)
    yield client
    client.close()


def start(api: Api, user: User, key: str | None = None) -> Any:
    body = {"request": REQUEST, "idempotency_key": key or f"key-{uuid4().hex}"}
    return api.client.post("/v1/agent/runs", json=body, headers=user.headers())


def started(api: Api, user: User) -> str:
    response = start(api, user)
    assert response.status_code == 202, response.text
    return str(response.json()["run_id"])


def finish_run(api: Api, run_id: str, *, route: str = "none", answer: str | None = None) -> None:
    """End a run as the owner role does, so the stream reads it as ended."""
    api.owner(
        "UPDATE agent_runs SET status = 'finished', stop_reason = 'done', ended_at = now(),"
        " updated_at = now(), route = :route, answer = :answer,"
        " answer_specialist = :specialist, lease_until = NULL WHERE id = :id",
        id=UUID(run_id),
        route=route,
        answer=answer,
        specialist=route if answer is not None else None,
    )


def sse(text: str) -> list[tuple[str | None, str, dict[str, Any]]]:
    """The events of a stream body: (entry id, event name, data), pings left out."""
    out: list[tuple[str | None, str, dict[str, Any]]] = []
    for block in text.split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        if not lines:
            continue
        entry = next((line[4:] for line in lines if line.startswith("id: ")), None)
        name = next(line[7:] for line in lines if line.startswith("event: "))
        data = next(line[6:] for line in lines if line.startswith("data: "))
        out.append((entry, name, json.loads(data)))
    return out


def stream_add(redis: Redis, run_id: str, event: Any) -> str:
    entry = redis.xadd(stream_key(UUID(run_id)), {"type": event.type, "data": encode(event)})
    return entry.decode() if isinstance(entry, bytes) else str(entry)


def test_a_start_queues_the_run_and_sends_it_to_the_agent_queue(
    api: Api, user: User, celery: FakeCelery, redis: Redis
) -> None:
    run_id = started(api, user)
    assert celery.sent[0]["name"] == AGENT_RUN_TASK
    assert celery.sent[0]["queue"] == AGENT_QUEUE
    assert celery.sent[0]["args"] == [run_id, str(user.id)]
    assert redis.get(request_key(UUID(run_id))) == REQUEST.encode()
    row = api.owner(
        "SELECT status, route, reserved_musd, lease_until IS NOT NULL AS leased"
        " FROM agent_runs WHERE id = :id",
        id=UUID(run_id),
    )[0]
    cap = load_agents_config().run.max_cost_musd
    assert (row.status, row.route, row.reserved_musd, row.leased) == (
        "queued",
        "pending",
        cap,
        True,
    )


def test_the_same_key_returns_the_same_run_and_sends_nothing_new(
    api: Api, user: User, celery: FakeCelery
) -> None:
    key = f"key-{uuid4().hex}"
    first = start(api, user, key).json()
    second = start(api, user, key)
    assert second.status_code == 202
    assert second.json()["run_id"] == first["run_id"]
    assert len(celery.sent) == 1


def test_a_demo_account_cannot_start_a_run(api: Api, user: User, celery: FakeCelery) -> None:
    api.owner("UPDATE users SET is_demo = true WHERE id = :id", id=user.id)
    response = start(api, user)
    assert response.status_code == 403
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"] == "demo_refused"
    assert celery.sent == []


def test_the_daily_limit_refuses_the_next_run_and_says_when_it_resets(
    api: Api, user: User, celery: FakeCelery
) -> None:
    per_day = load_agents_config().run.max_runs_per_day
    for _ in range(per_day):
        assert start(api, user).status_code == 202
    response = start(api, user)
    assert response.status_code == 429
    assert response.json()["code"] == "agent_daily_limit"
    assert "reset" in response.json()["detail"]
    assert int(response.headers["Retry-After"]) >= 1
    assert len(celery.sent) == per_day


def test_a_queued_run_cancelled_ends_now_and_its_stream_says_so(
    api: Api, user: User, celery: FakeCelery
) -> None:
    run_id = started(api, user)
    response = api.client.post(f"/v1/agent/runs/{run_id}/cancel", headers=user.headers())
    assert response.status_code == 200
    assert response.json()["status"] == "finished"
    assert response.json()["cancelled"] is True
    stream = api.client.get(f"/v1/agent/runs/{run_id}/stream", headers=user.headers())
    names = [name for _, name, _ in sse(stream.text)]
    assert names == ["agent.stopped"]
    assert sse(stream.text)[0][2]["cancelled"] is True


def test_a_running_run_is_flagged_and_keeps_running_until_its_next_step(
    api: Api, user: User
) -> None:
    run_id = started(api, user)
    api.owner(
        "UPDATE agent_runs SET status = 'running', lease_until = now() + interval '1 hour'"
        " WHERE id = :id",
        id=UUID(run_id),
    )
    response = api.client.post(f"/v1/agent/runs/{run_id}/cancel", headers=user.headers())
    assert response.status_code == 200
    assert response.json()["status"] == "running"
    flagged = api.owner(
        "SELECT cancel_requested, status FROM agent_runs WHERE id = :id", id=UUID(run_id)
    )[0]
    assert (flagged.cancel_requested, flagged.status) == (True, "running")


def test_a_stream_replays_its_events_and_resumes_after_the_last_one_seen(
    api: Api, user: User, redis: Redis
) -> None:
    run_id = started(api, user)
    route = stream_add(redis, run_id, AgentRoute(route=["tutor"]))
    step = stream_add(redis, run_id, AgentStep(specialist="tutor", step=1, cost_musd=40))
    stopped = stream_add(
        redis, run_id, AgentStopped(stop_reason=StopReason.DONE, cancelled=False, steps=1)
    )
    finish_run(api, run_id, route="tutor")
    full = api.client.get(f"/v1/agent/runs/{run_id}/stream", headers=user.headers())
    assert full.status_code == 200
    assert [(entry, name) for entry, name, _ in sse(full.text)] == [
        (route, "agent.route"),
        (step, "agent.step"),
        (stopped, "agent.stopped"),
    ]
    resumed = api.client.get(
        f"/v1/agent/runs/{run_id}/stream",
        headers={**user.headers(), "Last-Event-ID": step},
    )
    assert [(entry, name) for entry, name, _ in sse(resumed.text)] == [
        (stopped, "agent.stopped"),
    ]


def test_an_expired_stream_of_an_ended_run_is_a_snapshot_from_the_row(api: Api, user: User) -> None:
    run_id = started(api, user)
    finish_run(api, run_id, route="tutor", answer="Transformers are neural networks.")
    response = api.client.get(f"/v1/agent/runs/{run_id}/stream", headers=user.headers())
    events = sse(response.text)
    assert [name for _, name, _ in events] == ["agent.route", "agent.result", "agent.stopped"]
    assert all(entry is None for entry, _, _ in events)  # a snapshot carries no entry ids
    assert events[1][2]["text"] == "Transformers are neural networks."
    assert events[1][2]["specialist"] == "tutor"


def test_a_lease_that_ran_out_ends_the_run_as_error_and_says_so(
    api: Api, user: User, stack: Stack, redis: Redis
) -> None:
    run_id = started(api, user)
    api.owner(
        "UPDATE agent_runs SET status = 'running', lease_until = now() - interval '1 minute'"
        " WHERE id = :id",
        id=UUID(run_id),
    )

    async def sweep() -> int:
        database = Database(stack.app_url)
        sched = SchedDatabase(stack.sched_url)
        cache = AsyncRedis.from_url(stack.redis_url)
        try:
            return await agent_job.sweep_expired(
                sched_db=sched,
                database=database,
                redis=cache,
                budget_config=None,
                now=datetime.now(UTC),
            )
        finally:
            await cache.aclose()
            await database.dispose()
            await sched.dispose()

    assert asyncio.run(sweep()) == 1
    row = api.owner(
        "SELECT status, stop_reason, ended_at IS NOT NULL AS ended FROM agent_runs WHERE id = :id",
        id=UUID(run_id),
    )[0]
    assert (row.status, row.stop_reason, row.ended) == ("finished", "error", True)
    stopped: Any = redis.xrange(stream_key(UUID(run_id)))  # a sync client: a list
    assert any(fields[b"type"] == b"agent.stopped" for _, fields in stopped)
    assert asyncio.run(sweep()) == 0  # the run is ended: nothing left to sweep


def test_a_run_whose_lease_is_still_live_is_left_alone(api: Api, user: User, stack: Stack) -> None:
    run_id = started(api, user)

    async def sweep() -> int:
        database = Database(stack.app_url)
        sched = SchedDatabase(stack.sched_url)
        cache = AsyncRedis.from_url(stack.redis_url)
        try:
            return await agent_job.sweep_expired(
                sched_db=sched,
                database=database,
                redis=cache,
                budget_config=None,
                now=datetime.now(UTC) - timedelta(hours=2),
            )
        finally:
            await cache.aclose()
            await database.dispose()
            await sched.dispose()

    assert asyncio.run(sweep()) == 0
    status = api.owner("SELECT status FROM agent_runs WHERE id = :id", id=UUID(run_id))[0].status
    assert status == "queued"


def run_deps(stack: Stack, root: Path, steps: list[Any], route: tuple[str, ...]) -> Any:
    """Job dependencies with the fixture model, a fixed route and one specialist (`tutor`)."""
    write_prompt(root, "agent_loop", 1, "Read the data, call a tool or answer.")
    adapter = FixtureAdapter(steps={PROMPT: steps})

    async def routed(request: str, user_id: UUID) -> RouteDecision:
        return RouteDecision(route=route)

    async def tutor(ctx: agent_job.SpecialistContext) -> agent_job.SpecialistResult:
        # The real tutor specialist opens this span around its loop; the stub does the same.
        with trace.get_tracer("synapse.agents").start_as_current_span("agents.specialist.tutor"):
            outcome = await ctx.loop(prompt_id=PROMPT, tools=tools_by_name(["search_concepts"]))
        return agent_job.SpecialistResult(
            stop=outcome.stop, answer=outcome.answer, cancelled=outcome.cancelled
        )

    return agent_job.RunDeps(
        database=Database(stack.app_url),
        redis=AsyncRedis.from_url(stack.redis_url),
        gateway=gateway(root, FakeRecorder(), adapter),
        limits=load_agents_config(),
        budget_config=None,
        route=routed,
        specialists={"tutor": tutor},
        clock=lambda: datetime.now(UTC),
    )


async def close(deps: Any) -> None:
    await deps.redis.aclose()
    await deps.database.dispose()


def test_a_routed_run_takes_its_steps_records_each_and_streams_them(
    api: Api, user: User, stack: Stack, redis: Redis, tmp_path: Path
) -> None:
    run_id = started(api, user)
    steps = [ToolCall("search_concepts", {"query": "transformer"}), FinalAnswer("It is a model.")]
    deps = run_deps(stack, tmp_path, steps, route=("tutor",))

    async def run_once() -> tuple[str, str]:
        try:
            first = await agent_job.run_agent(deps, UUID(run_id), user.id)
            second = await agent_job.run_agent(deps, UUID(run_id), user.id)
            return first, second
        finally:
            await close(deps)

    first, second = asyncio.run(run_once())
    assert (first, second) == ("done", "skipped")  # a run is taken once
    row = api.owner(
        "SELECT status, stop_reason, answer, steps, route FROM agent_runs WHERE id = :id",
        id=UUID(run_id),
    )[0]
    assert (row.status, row.stop_reason, row.answer, row.steps, row.route) == (
        "finished",
        "done",
        "It is a model.",
        2,
        "tutor",
    )
    recorded = api.owner(
        "SELECT step_no, tool_name, length(argument_digest) AS digest FROM agent_steps"
        " WHERE run_id = :id ORDER BY step_no",
        id=UUID(run_id),
    )
    assert [(r.step_no, r.tool_name) for r in recorded] == [(1, "search_concepts"), (2, None)]
    assert recorded[0].digest == 64
    stream = api.client.get(f"/v1/agent/runs/{run_id}/stream", headers=user.headers())
    assert [name for _, name, _ in sse(stream.text)] == [
        "agent.route",
        "agent.step",
        "agent.tool",
        "agent.step",
        "agent.result",
        "agent.stopped",
    ]


def test_a_run_with_no_route_ends_unroutable_and_the_request_is_not_kept(
    api: Api, user: User, stack: Stack, redis: Redis, tmp_path: Path
) -> None:
    run_id = started(api, user)
    deps = run_deps(stack, tmp_path, [FinalAnswer("unused")], route=())

    async def run_once() -> str:
        try:
            return await agent_job.run_agent(deps, UUID(run_id), user.id)
        finally:
            await close(deps)

    assert asyncio.run(run_once()) == "unroutable"
    assert redis.exists(request_key(UUID(run_id))) == 0  # the text was taken, then dropped
    stop = api.owner("SELECT stop_reason FROM agent_runs WHERE id = :id", id=UUID(run_id))[0]
    assert stop.stop_reason == "unroutable"


def test_a_run_whose_request_text_is_gone_ends_as_error(
    api: Api, user: User, stack: Stack, redis: Redis, tmp_path: Path
) -> None:
    run_id = started(api, user)
    redis.delete(request_key(UUID(run_id)))
    deps = run_deps(stack, tmp_path, [FinalAnswer("unused")], route=("tutor",))

    async def run_once() -> str:
        try:
            return await agent_job.run_agent(deps, UUID(run_id), user.id)
        finally:
            await close(deps)

    assert asyncio.run(run_once()) == StopReason.ERROR.value


# Obvious fake values: a sentence with an address, a key and a token the run must never write.
SECRET_REQUEST = "quiz me on transformers, mail learner.private@example.com key sk-test-0123456789"
SECRET_ANSWER = "It is a model."


def test_a_routed_run_is_one_trace_and_its_logs_hold_no_learner_text(
    api: Api, user: User, celery: FakeCelery, stack: Stack, redis: Redis, tmp_path: Path
) -> None:
    spans = memory_spans(api.settings)
    logs = LogCapture(api.settings)
    response = api.client.post(
        "/v1/agent/runs",
        json={"request": SECRET_REQUEST, "idempotency_key": f"key-{uuid4().hex}"},
        headers=user.headers(),
    )
    assert response.status_code == 202, response.text
    run_id = str(response.json()["run_id"])
    steps = [ToolCall("search_concepts", {"query": "transformer"}), FinalAnswer(SECRET_ANSWER)]
    deps = run_deps(stack, tmp_path, steps, route=("tutor",))

    async def run_once() -> str:
        try:
            return await agent_job.run_agent(deps, UUID(run_id), user.id)
        finally:
            await close(deps)

    assert asyncio.run(run_once()) == "done"

    started = logs.events("agent_run_started")
    assert [line["run_id"] for line in started] == [run_id]
    assert [line["route"] for line in logs.events("agent_route_decided")] == ["tutor"]
    turns = logs.events("agent_step_done")
    assert [(t["step"], t["specialist"], t["kind"]) for t in turns] == [
        (1, "tutor", "tool"),
        (2, "tutor", "final"),
    ]
    assert [t["tool"] for t in turns] == ["search_concepts", None]
    stopped = logs.events("agent_run_stopped")
    assert len(stopped) == 1
    assert (stopped[0]["run_id"], stopped[0]["route"], stopped[0]["stop_reason"]) == (
        run_id,
        "tutor",
        "done",
    )

    # Nothing the learner typed, nothing the model answered, and no identifier or secret of theirs.
    for forbidden in (
        SECRET_REQUEST,
        "learner.private@example.com",
        "sk-test-0123456789",
        SECRET_ANSWER,
        "transformer",
        user.email,
        user.token,
        str(user.id),
    ):
        assert forbidden not in logs.text, forbidden

    # One trace: the run span and every span the run opened belong to one trace. (In production
    # the worker attaches the starting request's trace first, so the run joins the request's trace;
    # this test calls the job directly, so the request is a trace of its own.)
    finished = spans.get_finished_spans()
    by_id = {span.context.span_id: span for span in finished}

    def parent_name(span: ReadableSpan) -> str | None:
        parent = span.parent
        return by_id[parent.span_id].name if parent and parent.span_id in by_id else None

    run_names = {
        "agents.run",
        "agents.specialist.tutor",
        "agents.loop",
        "agents.step",
        "agents.tool",
    }
    agent_spans = [span for span in finished if span.name in run_names]
    (run_span,) = [span for span in agent_spans if span.name == "agents.run"]
    assert {span.context.trace_id for span in agent_spans} == {run_span.context.trace_id}
    (specialist,) = [span for span in agent_spans if span.name == "agents.specialist.tutor"]
    assert parent_name(specialist) == "agents.run"
    (loop,) = [span for span in agent_spans if span.name == "agents.loop"]
    assert parent_name(loop) == "agents.specialist.tutor"
    model_turns = [span for span in agent_spans if span.name == "agents.step"]
    assert len(model_turns) == 2
    assert all(parent_name(span) == "agents.loop" for span in model_turns)
    (tool,) = [span for span in agent_spans if span.name == "agents.tool"]
    assert parent_name(tool) == "agents.loop"
    # The run's log lines are written inside its span, so they carry its trace id.
    trace_id = format(run_span.context.trace_id, "032x")
    assert started[0]["trace_id"] == trace_id
