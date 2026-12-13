"""More depth below a concept on real Postgres and Redis.

The request goes through the app; the worker is run by the test with the fixture model, scripted
per concept, and writes what it would write in production. Covered: the request's checks and the
single running request per concept; the shared graph and the learner's view; a loop the model
proposes; the budget charge; a learner-key extension that stays private; a failed model call; and
a worker that died past its lease.
"""

import asyncio
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from redis.asyncio import Redis

from synapse.budget.config import BudgetConfig
from synapse.budget.core.rules import Knobs
from synapse.budget.service import Budgeter
from synapse.graph.core.build import Prerequisites
from synapse.graph.extendbuild import PROMPT, ExtensionBuilder, Outcome
from synapse.graph.service import ConceptWriter
from synapse.platform.db import ContentDatabase, Database
from synapse.platform.llm.adapters.base import Completion, LlmRequest, Usage
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.errors import LlmProviderError
from synapse.platform.llm.gateway import LlmResult, Structured
from synapse.platform.llm.prompts import DEFAULT_ROOT
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_map_stream import base_map, events, new_topic
from tests.integration.topic_fakes import DistinctEmbedder
from tests.llm import FakeRecorder, gateway

pytestmark = pytest.mark.integration

CONCEPT_BLOCK = re.compile(r'<data name="concept">\n(.*?)\n</data>', re.DOTALL)
NO_CHILDREN = json.dumps({"prerequisites": []})
KNOBS = Knobs(output_cap_tokens=2048, reservation_seconds=900, chars_per_token=3)


def children(*names: str) -> str:
    return json.dumps({"prerequisites": [{"name": n, "description": f"About {n}"} for n in names]})


def tag() -> str:
    return uuid4().hex[:8]


class Extending(FixtureAdapter):
    """Answers the extension prompt for the concept its data block names; other prompts say no."""

    def __init__(self, script: dict[str, str], *, fail: bool = False) -> None:
        super().__init__({"concept_match@v1": json.dumps({"same_idea": False})})
        self.script = script
        self.fail = fail

    async def complete(self, request: LlmRequest) -> Completion:
        if request.prompt_id != PROMPT:
            return await super().complete(request)
        if self.fail:
            raise LlmProviderError("down")
        found = CONCEPT_BLOCK.search(request.messages[-1].content)
        assert found is not None
        reply = self.script.get(found[1], NO_CHILDREN)
        return Completion(text=reply, usage=self._usage(request, reply))


class LearnerKeyGateway:
    """A stand-in for a call made on the learner's own key: the result says so."""

    def __init__(self, script: dict[str, str]) -> None:
        self.script = script

    async def structured(self, model: Any, prompt_id: str, variables: Any, **_: Any) -> Any:
        assert model is Prerequisites and prompt_id == PROMPT
        value = Prerequisites.model_validate_json(
            self.script.get(variables["concept"], NO_CHILDREN)
        )
        result = LlmResult(
            text="",
            prompt_id=PROMPT,
            model="fixture",
            usage=Usage(input_tokens=1, output_tokens=1),
            cost_micro_usd=0,
            learner_key=True,
        )
        return Structured(value, result)


class MixedKeyGateway:
    """The first call is made on the learner's own key, every later call on the instance key."""

    def __init__(self, script: dict[str, str]) -> None:
        self.script = script
        self.calls = 0

    async def structured(self, model: Any, prompt_id: str, variables: Any, **_: Any) -> Any:
        assert model is Prerequisites and prompt_id == PROMPT
        value = Prerequisites.model_validate_json(
            self.script.get(variables["concept"], NO_CHILDREN)
        )
        learner = self.calls == 0
        self.calls += 1
        result = LlmResult(
            text="",
            prompt_id=PROMPT,
            model="fixture",
            usage=Usage(input_tokens=1, output_tokens=1),
            cost_micro_usd=0,
            learner_key=learner,
        )
        return Structured(value, result)


def wide_budget() -> BudgetConfig:
    return BudgetConfig(
        limits={"free": 10**9, "instance": 10**9},
        knobs=KNOBS,
        breaker_daily_micro_usd=10**12,
        new_maps_per_day=50,
    )


@dataclass
class Fake:
    """Stands in for the app's Celery: records the messages the requests send."""

    sent: list[dict[str, Any]] = field(default_factory=list)

    def send_task(self, name: str, args: list[str], queue: str, headers: dict[str, str]) -> None:
        self.sent.append({"name": name, "args": args, "queue": queue})

    def close(self) -> None: ...


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def user(api: Api) -> User:
    return Harness(api).user(confirm=True)


@pytest.fixture
def celery(api: Api) -> Fake:
    fake = Fake()
    api.client.app.state.celery = fake  # type: ignore[attr-defined]
    return fake


@pytest.fixture
def world(api: Api, user: User) -> dict[str, Any]:
    """A learner's topic with a stored map: the root, and one prerequisite under it."""
    t = tag()
    topic = new_topic(api, user, f"Calculus {t}")
    root = UUID(topic["concept_id"])
    limits = f"Limits {t}"
    map_id = base_map(api, root, f"Calculus {t}", limits)
    # The topic's own build is finished: the stored map is what the learner reads.
    api.owner(
        "UPDATE map_builds SET status = 'done', base_map_id = :m, ended_at = now()"
        " WHERE topic_concept_id = :c AND status = 'running'",
        m=map_id,
        c=root,
    )
    (row,) = api.owner("SELECT id FROM concepts WHERE name = :n", n=limits)
    return {"topic_id": topic["topic_id"], "root": root, "limits": row[0], "t": t}


def ask(api: Api, user: User, topic_id: str, concept: UUID, depth: int = 2) -> Any:
    return api.client.post(
        f"/v1/topics/{topic_id}/extensions",
        json={"concept_id": str(concept), "depth": depth},
        headers=user.headers(),
    )


def start(api: Api, user: User, world: dict[str, Any], depth: int = 2) -> UUID:
    response = ask(api, user, world["topic_id"], world["limits"], depth)
    assert response.status_code == 202, response.text
    return UUID(response.json()["extension_id"])


def work(
    stack: Stack,
    extension_id: UUID,
    user_id: UUID,
    *,
    adapter: Any = None,
    gw: Any = None,
    budget: bool = False,
) -> Outcome:
    """Run one extension on the worker, with its own database objects in one event loop. Give a
    fixture `adapter` (wrapped in the gateway, budgeted when asked) or a ready `gw`."""

    async def main() -> Outcome:
        app = Database(stack.app_url)
        content = ContentDatabase(stack.content_url)
        redis = Redis.from_url(stack.redis_url)
        try:

            def clock() -> datetime:
                return datetime.now(UTC)

            llm = gw
            if adapter is not None:
                budgeter = Budgeter(app, wide_budget(), clock) if budget else None
                llm = gateway(DEFAULT_ROOT, FakeRecorder(), adapter, budget=budgeter)
            builder = ExtensionBuilder(
                database=app,
                content_db=content,
                redis=redis,
                gateway=llm,
                concepts=ConceptWriter(content, DistinctEmbedder(), llm, clock),
                clock=clock,
                max_nodes=12,
                deadline_seconds=60,
            )
            return await builder.run(extension_id, user_id)
        finally:
            await redis.aclose()
            await app.dispose()
            await content.dispose()

    return asyncio.run(main())


def stream(api: Api, user: User, topic_id: str, extension_id: UUID) -> list[dict[str, Any]]:
    with api.client.stream(
        "GET", f"/v1/topics/{topic_id}/extensions/{extension_id}/stream", headers=user.headers()
    ) as response:
        assert response.status_code == 200
        return events("".join(response.iter_text()))


def map_frames(api: Api, user: User, topic_id: str) -> list[dict[str, Any]]:
    with api.client.stream("GET", f"/v1/topics/{topic_id}/map/stream", headers=user.headers()) as r:
        return events("".join(r.iter_text()))


def extend_messages(celery: Fake) -> list[dict[str, Any]]:
    """The messages that start an extension (a topic's own map build is sent too)."""
    return [m for m in celery.sent if m["name"] == "synapse.map.extend"]


def rows(api: Api, sql: str, **params: Any) -> list[Any]:
    return list(api.owner(sql, **params))


# --- the request ---------------------------------------------------------------------------------


def test_more_depth_starts_one_extension_and_queues_it_once(
    api: Api, user: User, world: dict[str, Any], celery: Fake
) -> None:
    first = ask(api, user, world["topic_id"], world["limits"])
    assert first.status_code == 202, first.text
    body = first.json()
    assert body["status"] == "running"
    assert extend_messages(celery) == [
        {"name": "synapse.map.extend", "args": [body["extension_id"], str(user.id)], "queue": "map"}
    ]

    again = ask(api, user, world["topic_id"], world["limits"])
    assert again.status_code == 202
    assert again.json()["extension_id"] == body["extension_id"]
    assert len(extend_messages(celery)) == 1  # a second press joins the running extension


def test_a_concept_not_on_the_map_or_a_topic_not_theirs_is_not_found(
    api: Api, user: User, world: dict[str, Any], celery: Fake
) -> None:
    assert ask(api, user, world["topic_id"], uuid4()).status_code == 404
    assert ask(api, user, str(uuid4()), world["limits"]).status_code == 404
    assert extend_messages(celery) == []


def test_depth_beyond_what_the_instance_allows_is_refused(
    api: Api, user: User, world: dict[str, Any], celery: Fake
) -> None:
    response = ask(api, user, world["topic_id"], world["limits"], depth=3)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_extension_depth"
    assert extend_messages(celery) == []


def test_a_request_with_free_text_is_refused(
    api: Api, user: User, world: dict[str, Any], celery: Fake
) -> None:
    response = api.client.post(
        f"/v1/topics/{world['topic_id']}/extensions",
        json={"concept_id": str(world["limits"]), "depth": 1, "note": "go deeper please"},
        headers=user.headers(),
    )
    assert response.status_code == 422
    assert extend_messages(celery) == []


def test_a_topic_without_a_stored_map_has_nothing_to_extend(
    api: Api, user: User, celery: Fake
) -> None:
    topic = new_topic(api, user, f"Unbuilt {tag()}")
    response = ask(api, user, topic["topic_id"], UUID(topic["concept_id"]))
    assert response.status_code == 409
    assert response.json()["code"] == "map_not_ready"
    assert extend_messages(celery) == []


# --- the worker: checks, the shared graph, the learner's view ------------------------------------


def test_the_children_join_the_shared_graph_and_show_below_the_calibrated_depth(
    api: Api, user: User, world: dict[str, Any], celery: Fake, stack: Stack
) -> None:
    t = world["t"]
    limits, sets, logic, counting = f"Limits {t}", f"Sets {t}", f"Logic {t}", f"Counting {t}"
    script = {limits: children(sets, logic), sets: children(counting), logic: NO_CHILDREN}
    extension = start(api, user, world)
    # The learner's calibrated depth is 1: Sets and Logic sit below it, Counting further still.
    calibrated = api.client.put(
        f"/v1/topics/{world['topic_id']}/calibration",
        json={"answers": {"goal": "overview", "background": "experienced"}},
        headers=user.headers(),
    )
    assert calibrated.status_code == 200, calibrated.text
    assert calibrated.json()["shown_depth"] == 1

    assert work(stack, extension, user.id, adapter=Extending(script)) == "done"

    ((status, key_kind),) = rows(
        api, "SELECT status, key_kind FROM map_extensions WHERE id = :e", e=extension
    )
    assert (status, key_kind) == ("done", "instance")
    added = rows(
        api,
        "SELECT name, depth FROM map_extension_nodes WHERE extension_id = :e ORDER BY position",
        e=extension,
    )
    assert [(r.name, r.depth) for r in added] == [(sets, 2), (logic, 2), (counting, 3)]

    # The new concepts and the edges that reach them are in the shared graph; each edge is
    # (prerequisite, the concept that needs it).
    shared = rows(
        api,
        "SELECT s.name AS src, d.name AS dst FROM edges e"
        " JOIN concepts s ON s.id = e.src_id JOIN concepts d ON d.id = e.dst_id"
        " WHERE e.type = 'prerequisite_of' AND s.name IN (:a, :b, :c)",
        a=sets,
        b=logic,
        c=counting,
    )
    assert {(r.src, r.dst) for r in shared} == {(sets, limits), (logic, limits), (counting, sets)}

    # The stored map is unchanged: its two concepts.
    (count,) = rows(
        api,
        "SELECT count(*) FROM base_map_nodes WHERE base_map_id IN"
        " (SELECT id FROM base_maps WHERE root_concept_id = :r)",
        r=world["root"],
    )
    assert count[0] == 2

    frames = stream(api, user, world["topic_id"], extension)
    assert [f["event"] for f in frames].count("map.node") == 3
    assert frames[-1]["event"] == "map.done"

    # The learner's map shows the children, though they sit below the calibrated depth.
    view = map_frames(api, user, world["topic_id"])
    ref = next(
        e["data"]["ref"] for e in view if e["event"] == "map.node" and e["data"]["name"] == counting
    )
    states = next(e["data"] for e in view if e["event"] == "map.states")
    assert next(n for n in states["nodes"] if n["ref"] == ref)["visible"] is True


def test_a_loop_the_model_proposes_is_dropped_and_not_stored(
    api: Api, user: User, world: dict[str, Any], celery: Fake, stack: Stack
) -> None:
    t = world["t"]
    limits, sets, logic = f"Limits {t}", f"Sets {t}", f"Logic {t}"
    script = {
        limits: children(sets, logic),
        sets: children(logic),
        logic: children(sets),  # sets already needs logic: this would close a loop
    }
    extension = start(api, user, world)
    assert work(stack, extension, user.id, adapter=Extending(script)) == "done"

    ((kept,),) = rows(
        api, "SELECT count(*) FROM map_extension_edges WHERE extension_id = :e", e=extension
    )
    # Sets -> Limits, Logic -> Limits, Logic -> Sets; the loop back is refused.
    assert kept == 3
    done = next(
        f for f in stream(api, user, world["topic_id"], extension) if f["event"] == "map.done"
    )
    assert done["data"]["dropped_edges"] == [{"src": sets, "dst": logic, "reason": "cycle"}]


def test_the_budget_is_charged_to_the_learner(
    api: Api, user: User, world: dict[str, Any], celery: Fake, stack: Stack
) -> None:
    t = world["t"]
    extension = start(api, user, world)
    script = {f"Limits {t}": children(f"Sets {t}")}
    assert work(stack, extension, user.id, adapter=Extending(script), budget=True) == "done"

    kinds = {
        r.kind for r in rows(api, "SELECT kind FROM budget_ledger WHERE user_id = :u", u=user.id)
    }
    assert {"reserve", "settle"} <= kinds


def test_a_learner_key_extension_stays_private(
    api: Api, user: User, world: dict[str, Any], celery: Fake, stack: Stack
) -> None:
    t = world["t"]
    secret = f"Private {t}"
    extension = start(api, user, world)
    assert (
        work(stack, extension, user.id, gw=LearnerKeyGateway({f"Limits {t}": children(secret)}))
        == "done"
    )

    # Nothing shared was written: no concept with that name, and no new edge.
    assert rows(api, "SELECT count(*) FROM concepts WHERE name = :n", n=secret)[0][0] == 0
    ((edges,),) = rows(api, "SELECT count(*) FROM edges WHERE dst_id = :l", l=world["limits"])
    assert edges == 0  # Limits has no prerequisite on the shared graph in this fixture
    ((key_kind,),) = rows(api, "SELECT key_kind FROM map_extensions WHERE id = :e", e=extension)
    assert key_kind == "learner"
    ((concept_id, name),) = rows(
        api, "SELECT concept_id, name FROM map_extension_nodes WHERE extension_id = :e", e=extension
    )
    assert concept_id is None and name == secret

    # The learner sees it; another learner cannot read it.
    view = map_frames(api, user, world["topic_id"])
    assert secret in {e["data"]["name"] for e in view if e["event"] == "map.node"}
    stranger = Harness(api).user(confirm=True)
    response = api.client.get(
        f"/v1/topics/{world['topic_id']}/extensions/{extension}/stream", headers=stranger.headers()
    )
    assert response.status_code == 404


def test_one_learner_key_call_keeps_the_whole_extension_private(
    api: Api, user: User, world: dict[str, Any], celery: Fake, stack: Stack
) -> None:
    t = world["t"]
    secret, other = f"Private {t}", f"Other {t}"
    script = {f"Limits {t}": children(secret), secret: children(other)}
    extension = start(api, user, world)
    gateway = MixedKeyGateway(script)
    assert work(stack, extension, user.id, gw=gateway) == "done"
    assert gateway.calls == 2

    # The second call used the instance key, but the extension is the learner's: nothing shared.
    ((key_kind,),) = rows(api, "SELECT key_kind FROM map_extensions WHERE id = :e", e=extension)
    assert key_kind == "learner"
    shared = rows(api, "SELECT count(*) FROM concepts WHERE name IN (:a, :b)", a=secret, b=other)
    assert shared[0][0] == 0


def test_a_failed_model_call_ends_the_extension_with_a_code(
    api: Api, user: User, world: dict[str, Any], celery: Fake, stack: Stack
) -> None:
    extension = start(api, user, world)
    assert work(stack, extension, user.id, adapter=Extending({}, fail=True)) == "failed"
    ((status, code),) = rows(
        api, "SELECT status, error_code FROM map_extensions WHERE id = :e", e=extension
    )
    assert (status, code) == ("failed", "generation_failed")
    last = stream(api, user, world["topic_id"], extension)[-1]
    assert last["event"] == "map.failed" and last["data"]["code"] == "generation_failed"


def test_a_request_after_a_dead_worker_starts_again(
    api: Api, user: User, world: dict[str, Any], celery: Fake
) -> None:
    first = start(api, user, world)
    # The worker vanished: its lease ran out long ago.
    api.owner(
        "UPDATE map_extensions SET lease_until = now() - interval '1 hour' WHERE id = :e", e=first
    )
    second = start(api, user, world)
    assert second != first
    ((status, code),) = rows(
        api, "SELECT status, error_code FROM map_extensions WHERE id = :e", e=first
    )
    assert (status, code) == ("failed", "lease_expired")
    assert len(extend_messages(celery)) == 2
