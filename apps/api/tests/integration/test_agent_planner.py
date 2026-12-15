"""The planner specialist as a run, on real Postgres and Redis: a plan is proposed, checked and
stored, and accepting it changes only the plan's status.

A run starts through the API with a deadline and a daily time; the run job is called directly with
a route to `planner`. The model is the `fixture` adapter with the planner prompt (the real prompt
file). The plan is read back through the plan routes, as the learner sees it. The run writes no
evidence and no state row, and accepting a plan writes none either.
"""

import asyncio
import hashlib
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from redis.asyncio import Redis as AsyncRedis

from synapse.agents import job as agent_job
from synapse.agents.config import load_agents_config
from synapse.agents.core.route import RouteDecision
from synapse.agents.core.stops import StopReason
from synapse.agents.specialists.planner import PROMPT_ID, planner_specialist
from synapse.platform.db import Database
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.prompts import DEFAULT_ROOT
from synapse.platform.llm.steps import FinalAnswer, StepOutcome
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_agent_tools import concept
from tests.integration.test_identity import Api
from tests.integration.test_tutor_level import know, topic_on
from tests.integration.topic_fakes import unique
from tests.llm import FakeRecorder, gateway

pytestmark = pytest.mark.integration

# The evidence and state tables a planning run and an accept must never change.
STATE_TABLES = ("evidence_events", "knowledge_states", "check_answers")


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def user(api: Api) -> User:
    return Harness(api).user(confirm=True)


def today() -> date:
    return datetime.now(UTC).date()


def plan_body(days_away: int, minutes: int) -> dict[str, Any]:
    return {"due_on": (today() + timedelta(days=days_away)).isoformat(), "daily_minutes": minutes}


def start(api: Api, user: User, request: str, plan: dict[str, Any] | None) -> str:
    body: dict[str, Any] = {"request": request, "idempotency_key": f"key-{uuid4().hex}"}
    if plan is not None:
        body["plan"] = plan
    response = api.client.post("/v1/agent/runs", json=body, headers=user.headers())
    assert response.status_code == 202, response.text
    return str(response.json()["run_id"])


def answer(plan: dict[str, Any]) -> FinalAnswer:
    return FinalAnswer(json.dumps(plan))


def days(*items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"days": [{"day": number, "items": item} for number, item in enumerate(items, 1)]}


def learn(concept_id: UUID, minutes: int = 20) -> dict[str, Any]:
    return {"concept_id": str(concept_id), "kind": "learn", "minutes": minutes}


def run_planner(
    stack: Stack, api: Api, user: User, run_id: str, *, steps: list[StepOutcome]
) -> dict[str, Any]:
    """Run one planning run's job and return its row."""

    async def routed(text: str, user_id: UUID) -> RouteDecision:
        return RouteDecision(route=("planner",))

    async def go() -> None:
        adapter = FixtureAdapter({}, steps={PROMPT_ID: steps})
        model = gateway(DEFAULT_ROOT, FakeRecorder(), adapter)
        database = Database(stack.app_url)
        redis = AsyncRedis.from_url(stack.redis_url)
        deps = agent_job.RunDeps(
            database=database,
            redis=redis,
            gateway=model,
            limits=load_agents_config(),
            budget_config=None,
            route=routed,
            specialists={"planner": planner_specialist()},
            clock=lambda: datetime.now(UTC),
        )
        try:
            await agent_job.run_agent(deps, UUID(run_id), user.id)
        finally:
            await redis.aclose()
            await database.dispose()

    asyncio.run(go())
    row = api.owner(
        "SELECT status, stop_reason, answer FROM agent_runs WHERE id = :id",
        id=UUID(run_id),
    )[0]
    return {"status": row.status, "stop": row.stop_reason, "answer": row.answer}


def stored_plans(api: Api, run_id: str) -> list[Any]:
    return api.owner(
        "SELECT id, status, start_on, daily_minutes, due_on FROM study_plans WHERE run_id = :r",
        r=UUID(run_id),
    )


def state_fingerprint(api: Api) -> dict[str, str]:
    """A digest of every row of the evidence and state tables. A planning run or an accept changes
    none of them."""
    digests: dict[str, str] = {}
    for table in STATE_TABLES:
        rows = api.owner(f'SELECT t::text AS row_text FROM "{table}" t ORDER BY 1')  # noqa: S608
        body = "\n".join(str(row.row_text) for row in rows)
        digests[table] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return digests


def learner_with_map(api: Api, user: User) -> tuple[UUID, UUID, UUID]:
    """A learner whose map holds Limits (held) and Derivative, which needs it, and Integral, which
    needs Derivative. Returns (limits, derivative, integral)."""
    limits = concept(api, unique("Plan limits"))
    derivative = concept(api, unique("Plan derivative"))
    integral = concept(api, unique("Plan integral"))
    topic_on(api, user, derivative, [limits, integral], answers="{}")
    know(api, user, limits)
    for prerequisite, needs in ((limits, derivative), (derivative, integral)):
        api.owner(
            "INSERT INTO edges (id, src_id, dst_id, type, created_at)"
            " VALUES (:id, :s, :d, 'prerequisite_of', now())",
            id=uuid4(),
            s=prerequisite,
            d=needs,
        )
    return limits, derivative, integral


def test_a_valid_plan_is_stored_as_proposed_and_accepting_it_changes_no_state(
    stack: Stack, api: Api, user: User
) -> None:
    _, derivative, integral = learner_with_map(api, user)
    before = state_fingerprint(api)
    run_id = start(api, user, "Learn derivatives by the end of the week", plan_body(2, 60))
    proposal = days([learn(derivative, 30)], [learn(integral, 30)])
    result = run_planner(stack, api, user, run_id, steps=[answer(proposal)])
    assert result["stop"] == StopReason.DONE.value
    assert result["status"] == "finished"
    assert result["answer"] == "A 2-day plan is ready to accept."
    [stored] = stored_plans(api, run_id)
    assert stored.status == "proposed"
    assert stored.daily_minutes == 60
    assert state_fingerprint(api) == before

    plan_id = str(stored.id)
    accepted = api.client.post(f"/v1/plans/{plan_id}/accept", headers=user.headers())
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"
    assert accepted.json()["days"][0]["items"][0]["concept_id"] == str(derivative)
    assert state_fingerprint(api) == before

    current = api.client.get("/v1/plans/current", headers=user.headers())
    assert current.status_code == 200, current.text
    body = current.json()
    assert body["plan"]["id"] == plan_id
    assert body["next_day"]["day"] == 1
    assert body["next_day"]["on"] == today().isoformat()


def test_a_plan_that_breaks_order_is_sent_back_once_and_the_fix_is_stored(
    stack: Stack, api: Api, user: User
) -> None:
    _, derivative, integral = learner_with_map(api, user)
    run_id = start(api, user, "Learn integrals", plan_body(2, 60))
    broken = days([learn(integral)], [learn(derivative)])  # the integral before its prerequisite
    fixed = days([learn(derivative)], [learn(integral)])
    result = run_planner(stack, api, user, run_id, steps=[answer(broken), answer(fixed)])
    assert result["stop"] == StopReason.DONE.value
    [stored] = stored_plans(api, run_id)
    assert stored.status == "proposed"


def test_a_plan_that_stays_invalid_ends_refused_and_stores_nothing(
    stack: Stack, api: Api, user: User
) -> None:
    _, derivative, integral = learner_with_map(api, user)
    run_id = start(api, user, "Learn integrals", plan_body(2, 60))
    broken = days([learn(integral)], [learn(derivative)])
    result = run_planner(stack, api, user, run_id, steps=[answer(broken), answer(broken)])
    assert result["stop"] == StopReason.REFUSED.value
    assert stored_plans(api, run_id) == []


def test_a_plan_over_the_daily_time_is_refused(stack: Stack, api: Api, user: User) -> None:
    _, derivative, _ = learner_with_map(api, user)
    run_id = start(api, user, "Learn derivatives", plan_body(1, 15))
    over = days([learn(derivative, 20)])  # 20 minutes on a 15-minute day
    result = run_planner(stack, api, user, run_id, steps=[answer(over), answer(over)])
    assert result["stop"] == StopReason.REFUSED.value
    assert stored_plans(api, run_id) == []


def test_the_planner_writes_only_its_own_tables(stack: Stack, api: Api, user: User) -> None:
    """The run's plan goes to `study_plans` and nothing else in the learner's knowledge changes."""
    _, derivative, _ = learner_with_map(api, user)
    before = state_fingerprint(api)
    run_id = start(api, user, "Learn derivatives", plan_body(1, 60))
    run_planner(stack, api, user, run_id, steps=[answer(days([learn(derivative)]))])
    assert len(stored_plans(api, run_id)) == 1
    assert state_fingerprint(api) == before


def test_accepting_a_plan_twice_returns_it_accepted(stack: Stack, api: Api, user: User) -> None:
    _, derivative, _ = learner_with_map(api, user)
    run_id = start(api, user, "Learn derivatives", plan_body(1, 60))
    run_planner(stack, api, user, run_id, steps=[answer(days([learn(derivative)]))])
    [stored] = stored_plans(api, run_id)
    first = api.client.post(f"/v1/plans/{stored.id}/accept", headers=user.headers())
    second = api.client.post(f"/v1/plans/{stored.id}/accept", headers=user.headers())
    assert first.status_code == second.status_code == 200
    assert first.json()["accepted_at"] == second.json()["accepted_at"]


def test_a_deadline_before_today_is_refused_at_the_start(api: Api, user: User) -> None:
    response = api.client.post(
        "/v1/agent/runs",
        json={
            "request": "Learn derivatives",
            "idempotency_key": f"key-{uuid4().hex}",
            "plan": {"due_on": (today() - timedelta(days=1)).isoformat(), "daily_minutes": 60},
        },
        headers=user.headers(),
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "plan_deadline_passed"


def test_a_plan_of_another_learner_is_not_found(stack: Stack, api: Api, user: User) -> None:
    other = Harness(api).user(confirm=True)
    _, derivative, _ = learner_with_map(api, other)
    run_id = start(api, other, "Learn derivatives", plan_body(1, 60))
    run_planner(stack, api, other, run_id, steps=[answer(days([learn(derivative)]))])
    [stored] = stored_plans(api, run_id)
    assert api.client.get(f"/v1/plans/{stored.id}", headers=user.headers()).status_code == 404
    accept = api.client.post(f"/v1/plans/{stored.id}/accept", headers=user.headers())
    assert accept.status_code == 404
    assert api.client.get("/v1/plans/current", headers=user.headers()).json() is None
