"""The map specialist as a run, on real Postgres and Redis: cached, new, refused and stored.

A run starts through the API (the request text waits in Redis, the run row is queued), and the run
job is called directly with a route to `map`. The model is the `fixture` adapter with the map prompt
(the real prompt file). Each proposal goes through the real checks and the real base-map write.
"""

import asyncio
import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from redis.asyncio import Redis as AsyncRedis

from synapse.agents import job as agent_job
from synapse.agents.config import load_agents_config
from synapse.agents.core import proposal
from synapse.agents.core.route import RouteDecision
from synapse.agents.core.stops import StopReason
from synapse.agents.specialists.map import MAP_TOOLS, MapSettings, live_ports, map_specialist
from synapse.budget.service import default_config
from synapse.graph import service as graph
from synapse.graph.service import ConceptWriter
from synapse.platform.db import ContentDatabase, Database
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.budget import INSTANCE_ACCOUNT
from synapse.platform.llm.prompts import DEFAULT_ROOT
from synapse.platform.llm.steps import FinalAnswer, StepOutcome, ToolCall
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.topic_fakes import ALLOWED, DistinctEmbedder, unique
from tests.llm import FakeBudget, FakeRecorder, gateway

pytestmark = pytest.mark.integration

PROMPT = "agent_map@v1"
NOW = datetime.now(UTC)
GRAPH_TABLES = ("concepts", "concept_aliases", "edges", "base_maps", "base_map_nodes")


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


@pytest.fixture(autouse=True)
def celery(api: Api) -> FakeCelery:
    fake = FakeCelery()
    api.client.app.state.celery = fake  # type: ignore[attr-defined]
    return fake


def good_answer(topic: str) -> str:
    """A valid proposal: two prerequisites, one of them needed by the other, under the topic."""
    first, second = unique("Basics"), unique("Notation")
    return json.dumps(
        {
            "nodes": [
                {"name": first, "description": "The first idea."},
                {"name": second, "description": "The second idea."},
            ],
            "links": [
                {"prerequisite": second, "dependent": first},
                {"prerequisite": first, "dependent": topic},
            ],
        }
    )


def start(api: Api, user: User, topic: str) -> str:
    body = {"request": topic, "idempotency_key": f"key-{uuid4().hex}"}
    response = api.client.post("/v1/agent/runs", json=body, headers=user.headers())
    assert response.status_code == 202, response.text
    return str(response.json()["run_id"])


def run_map(
    stack: Stack,
    api: Api,
    user: User,
    topic: str,
    *,
    steps: list[StepOutcome],
    max_nodes: int = 10,
    budget_config: Any = None,
    budget: FakeBudget | None = None,
) -> dict[str, Any]:
    """Start one map run for the learner, run its job, and return the run row."""
    run_id = start(api, user, topic)

    async def routed(request: str, user_id: UUID) -> RouteDecision:
        return RouteDecision(route=("map",))

    async def go() -> None:
        adapter = FixtureAdapter({"topic_policy@v1": ALLOWED}, steps={PROMPT: steps})
        model = gateway(DEFAULT_ROOT, FakeRecorder(), adapter, budget=budget)
        database = Database(stack.app_url)
        content = ContentDatabase(stack.content_url)
        redis = AsyncRedis.from_url(stack.redis_url)
        concepts = ConceptWriter(content, DistinctEmbedder(), model, lambda: datetime.now(UTC))
        ports = live_ports(content_db=content, concepts=concepts, gateway=model, clock=_now)
        deps = agent_job.RunDeps(
            database=database,
            redis=redis,
            gateway=model,
            limits=load_agents_config(),
            budget_config=budget_config,
            route=routed,
            specialists={
                "map": map_specialist(
                    ports,
                    MapSettings(max_nodes=max_nodes, max_depth=3, budget_config=budget_config),
                )
            },
            clock=_now,
            shared_gateway=model,
        )
        try:
            await agent_job.run_agent(deps, UUID(run_id), user.id)
        finally:
            await redis.aclose()
            await content.dispose()
            await database.dispose()

    asyncio.run(go())
    row = api.owner(
        "SELECT status, route, stop_reason, answer, cost_micro_usd FROM agent_runs WHERE id = :id",
        id=UUID(run_id),
    )[0]
    return {
        "status": row.status,
        "route": row.route,
        "stop": row.stop_reason,
        "answer": row.answer,
        "cost": row.cost_micro_usd,
    }


def _now() -> datetime:
    return datetime.now(UTC)


def concept(api: Api, name: str) -> UUID:
    concept_id = uuid4()
    api.owner(
        "INSERT INTO concepts (id, name, description, embedding, created_at)"
        " VALUES (:id, :n, :d, CAST(:v AS vector), now())",
        id=concept_id,
        n=name,
        d=f"About {name}",
        v="[" + ",".join("1.0" if i == 1 else "0.0" for i in range(384)) + "]",
    )
    return concept_id


def maps_of(api: Api, topic: str) -> int:
    rows = api.owner(
        "SELECT count(*) AS n FROM base_maps b JOIN concepts c ON c.id = b.root_concept_id"
        " WHERE c.name = :name",
        name=topic,
    )
    return int(rows[0].n)


def fingerprint(api: Api) -> dict[str, str]:
    """A digest of every row of the graph tables. A tool or a refused proposal changes none."""
    digests: dict[str, str] = {}
    for table in GRAPH_TABLES:
        rows = api.owner(f'SELECT t::text AS row_text FROM "{table}" t ORDER BY 1')  # noqa: S608
        body = "\n".join(str(row.row_text) for row in rows)
        digests[table] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return digests


def test_the_map_tools_are_the_four_read_only_ones() -> None:
    assert set(MAP_TOOLS) == {"search_concepts", "read_edges", "read_base_map", "check_cycle"}


def test_a_cached_map_ends_done_with_no_model_call(stack: Stack, api: Api, user: User) -> None:
    topic = unique("Cached topic")
    root = concept(api, topic)
    base = uuid4()
    api.owner(
        "INSERT INTO base_maps (id, root_concept_id, prompt_id, model, policy_version, created_at)"
        " VALUES (:id, :root, 'agent_map@v1', 'fixture', 'test', now())",
        id=base,
        root=root,
    )
    leaf = concept(api, unique("Cached leaf"))
    api.owner(
        "INSERT INTO base_map_nodes (base_map_id, concept_id, depth, position)"
        " VALUES (:b, :c, 1, 0)",
        b=base,
        c=leaf,
    )
    # No steps are scripted: a model call would fail the run, so DONE proves there was none.
    result = run_map(stack, api, user, topic, steps=[])
    assert result["stop"] == StopReason.DONE.value
    assert result["status"] == "finished"
    assert "already stored" in result["answer"]


def test_a_new_map_is_checked_stored_and_then_served_to_another_learner(
    stack: Stack, api: Api
) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    topic = unique("New topic")
    result = run_map(
        stack,
        api,
        a,
        topic,
        steps=[
            ToolCall("search_concepts", {"query": "Basics"}),
            FinalAnswer(good_answer(topic)),
        ],
    )
    assert result["stop"] == StopReason.DONE.value
    assert "checked and stored" in result["answer"]
    assert maps_of(api, topic) == 1
    again = run_map(stack, api, b, topic, steps=[])
    assert again["stop"] == StopReason.DONE.value
    assert "already stored" in again["answer"]


@pytest.mark.parametrize("kind", ["cycle", "duplicate", "node_cap"])
def test_an_invalid_proposal_is_refused_and_nothing_is_stored(
    stack: Stack, api: Api, user: User, kind: str
) -> None:
    topic = unique(f"Refused {kind}")
    first, second = unique("Left"), unique("Right")
    if kind == "cycle":
        nodes = [{"name": first}, {"name": second}]
        links = [
            {"prerequisite": first, "dependent": topic},
            {"prerequisite": second, "dependent": first},
            {"prerequisite": first, "dependent": second},
        ]
    elif kind == "duplicate":
        nodes = [{"name": first}, {"name": first.lower()}]
        links = [{"prerequisite": first, "dependent": topic}]
    else:
        nodes = [{"name": unique("Many")} for _ in range(12)]
        links = [{"prerequisite": n["name"], "dependent": topic} for n in nodes]
    text = json.dumps({"nodes": nodes, "links": links})
    result = run_map(stack, api, user, topic, steps=[FinalAnswer(text)], max_nodes=10)
    assert result["stop"] == StopReason.REFUSED.value
    assert result["answer"] == proposal.REFUSAL_TEXT[cast(proposal.Refusal, kind)]
    assert maps_of(api, topic) == 0


def test_the_allowance_refusal_ends_the_run_before_any_model_call(
    stack: Stack, api: Api, user: User
) -> None:
    topic = unique("Allowance topic")
    no_allowance = replace(default_config(), new_maps_per_day=0)
    result = run_map(stack, api, user, topic, steps=[], budget_config=no_allowance)
    assert result["stop"] == StopReason.REFUSED.value
    assert result["answer"] == proposal.ALLOWANCE_REFUSAL
    assert maps_of(api, topic) == 0


def test_no_tool_or_refused_proposal_writes_a_graph_row(stack: Stack, api: Api, user: User) -> None:
    topic = unique("Read only topic")
    before = fingerprint(api)
    result = run_map(
        stack,
        api,
        user,
        topic,
        steps=[
            ToolCall("search_concepts", {"query": "Read"}),
            FinalAnswer('{"nodes": [], "links": []}'),
        ],
    )
    assert result["stop"] == StopReason.REFUSED.value
    assert fingerprint(api) == before


def test_shared_model_calls_are_charged_to_the_instance_account(
    stack: Stack, api: Api, user: User
) -> None:
    topic = unique("Shared topic")
    budget = FakeBudget()
    result = run_map(
        stack,
        api,
        user,
        topic,
        steps=[FinalAnswer(good_answer(topic))],
        budget=budget,
    )
    assert result["stop"] == StopReason.DONE.value
    assert budget.accounts
    assert set(budget.accounts) == {INSTANCE_ACCOUNT}
    assert result["cost"] == 0


def test_a_new_map_counts_one_against_the_learner_allowance(
    stack: Stack, api: Api, user: User
) -> None:
    topic = unique("Counted topic")
    three = replace(default_config(), new_maps_per_day=1)
    first = run_map(
        stack, api, user, topic, steps=[FinalAnswer(good_answer(topic))], budget_config=three
    )
    assert first["stop"] == StopReason.DONE.value
    second_topic = unique("Second topic")
    second = run_map(
        stack,
        api,
        user,
        second_topic,
        steps=[FinalAnswer(good_answer(second_topic))],
        budget_config=three,
    )
    assert second["stop"] == StopReason.REFUSED.value
    assert second["answer"] == proposal.ALLOWANCE_REFUSAL


def test_a_proposal_stored_after_the_same_topic_was_stored_keeps_one_map(
    stack: Stack, api: Api
) -> None:
    """Two runs checked the same new topic before either stored: the second write finds the first
    map under the graph lock and stores nothing more."""
    topic = unique("Raced topic")
    checked = proposal.check_proposal(
        proposal.MapProposal.model_validate_json(good_answer(topic)),
        topic=topic,
        max_nodes=10,
        max_depth=3,
    )
    assert not isinstance(checked, str)
    nodes = [(node.name, node.description, node.depth) for node in checked.nodes]

    async def store_twice() -> tuple[graph.StoredProposal, graph.StoredProposal]:
        content = ContentDatabase(stack.content_url)
        model = gateway(DEFAULT_ROOT, FakeRecorder(), FixtureAdapter({"topic_policy@v1": ALLOWED}))
        concepts = ConceptWriter(content, DistinctEmbedder(), model, _now)

        async def store() -> graph.StoredProposal:
            return await graph.store_proposed_map(
                content_db=content,
                concepts=concepts,
                root_name=topic,
                nodes=nodes,
                links=checked.links,
                prompt_id=PROMPT,
                model="fixture",
                clock=_now,
            )

        try:
            return await store(), await store()
        finally:
            await content.dispose()

    first, second = asyncio.run(store_twice())
    assert first.written is not None
    assert second.written is None
    assert second.refused == "stored"
    assert maps_of(api, topic) == 1
