"""The supervisor in a real run, on Postgres and Redis: its one call is a recorded step of the
run, an unrelated request ends `unroutable` with the plain message and no specialist, and a
routed request runs the chosen specialist. The model is the `fixture` adapter with the real
supervisor prompt; the specialist is a fixture that takes one model turn."""

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from redis import Redis
from redis.asyncio import Redis as AsyncRedis

from synapse.agents import job as agent_job
from synapse.agents import supervisor
from synapse.agents.config import load_agents_config
from synapse.agents.core.route import UNROUTABLE_TEXT
from synapse.agents.core.stops import StopReason
from synapse.agents.runner import tools_by_name
from synapse.platform.db import Database
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.prompts import DEFAULT_ROOT
from synapse.platform.llm.steps import FinalAnswer
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.llm import FakeRecorder, gateway

pytestmark = pytest.mark.integration

SUPERVISOR = "agent_supervisor@v1"
REQUEST = "quiz me on transformers"


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def user(api: Api) -> User:
    return Harness(api).user(confirm=True)


@pytest.fixture
def redis(stack: Stack) -> Iterator[Redis]:
    client = Redis.from_url(stack.redis_url)
    yield client
    client.close()


def started(api: Api, user: User) -> str:
    body = {"request": REQUEST, "idempotency_key": f"key-{uuid4().hex}"}
    response = api.client.post("/v1/agent/runs", json=body, headers=user.headers())
    assert response.status_code == 202, response.text
    return str(response.json()["run_id"])


def job_deps(stack: Stack, supervisor_reply: str, steps: list[Any]) -> Any:
    """Job dependencies: the supervisor on a fixture model that always gives `supervisor_reply`,
    and one fixture specialist (`tutor`) that takes the given model turns."""
    adapter = FixtureAdapter(
        responses={SUPERVISOR: supervisor_reply},
        steps={"agent_loop@v1": steps},
    )
    model = gateway(DEFAULT_ROOT, FakeRecorder(), adapter)

    async def tutor(ctx: agent_job.SpecialistContext) -> agent_job.SpecialistResult:
        outcome = await ctx.loop(
            prompt_id="agent_loop@v1", tools=tools_by_name(["search_concepts"])
        )
        return agent_job.SpecialistResult(
            stop=outcome.stop, answer=outcome.answer, cancelled=outcome.cancelled
        )

    return agent_job.RunDeps(
        database=Database(stack.app_url),
        redis=AsyncRedis.from_url(stack.redis_url),
        gateway=model,
        limits=load_agents_config(),
        budget_config=None,
        route=supervisor.route_with(model),
        specialists={"tutor": tutor},
        clock=lambda: datetime.now(UTC),
    )


async def close(deps: Any) -> None:
    await deps.redis.aclose()
    await deps.database.dispose()


def test_an_unrelated_request_is_one_supervisor_step_and_ends_unroutable(
    api: Api, user: User, stack: Stack
) -> None:
    run_id = started(api, user)
    deps = job_deps(stack, '{"route": []}', steps=[])

    async def run_once() -> str:
        try:
            return await agent_job.run_agent(deps, UUID(run_id), user.id)
        finally:
            await close(deps)

    assert asyncio.run(run_once()) == "unroutable"
    row = api.owner(
        "SELECT stop_reason, answer, route, steps FROM agent_runs WHERE id = :id", id=UUID(run_id)
    )[0]
    assert (row.stop_reason, row.answer, row.route, row.steps) == (
        StopReason.UNROUTABLE.value,
        UNROUTABLE_TEXT,
        "none",
        1,
    )
    steps = api.owner(
        "SELECT step_no, specialist, tool_name FROM agent_steps WHERE run_id = :id", id=UUID(run_id)
    )
    assert [(s.step_no, s.specialist, s.tool_name) for s in steps] == [(1, "supervisor", None)]


def test_a_routed_request_runs_the_chosen_specialist_after_the_supervisor_step(
    api: Api, user: User, stack: Stack
) -> None:
    run_id = started(api, user)
    deps = job_deps(stack, '{"route": ["tutor"]}', steps=[FinalAnswer("It is a model.")])

    async def run_once() -> str:
        try:
            return await agent_job.run_agent(deps, UUID(run_id), user.id)
        finally:
            await close(deps)

    assert asyncio.run(run_once()) == "done"
    row = api.owner(
        "SELECT stop_reason, answer, route, steps FROM agent_runs WHERE id = :id", id=UUID(run_id)
    )[0]
    assert (row.stop_reason, row.answer, row.route, row.steps) == (
        StopReason.DONE.value,
        "It is a model.",
        "tutor",
        2,
    )
    steps = api.owner(
        "SELECT step_no, specialist FROM agent_steps WHERE run_id = :id ORDER BY step_no",
        id=UUID(run_id),
    )
    assert [(s.step_no, s.specialist) for s in steps] == [(1, "supervisor"), (2, "tutor")]
