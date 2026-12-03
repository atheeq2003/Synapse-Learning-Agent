"""The base-map build worker on real Postgres and Redis, with scripted `large` answers."""

import asyncio
import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
import structlog
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.budget.config import BudgetConfig
from synapse.budget.core.rules import Knobs
from synapse.budget.errors import (
    BreakerOpenError,
    BudgetExceededError,
    MapAllowanceExceededError,
)
from synapse.graph import builds, service
from synapse.graph.core.events import stream_key
from synapse.graph.core.policy import POLICY_VERSION
from synapse.graph.mapbuild import MapBuilder, MapCommitted, sweep_expired
from synapse.graph.service import ConceptWriter, MapBuildRequest
from synapse.platform.db import ContentDatabase, Database, SchedDatabase
from synapse.platform.llm.adapters.base import Completion, LlmRequest
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.errors import LlmProviderError
from synapse.platform.llm.prompts import DEFAULT_ROOT
from tests.integration.conftest import Stack
from tests.integration.topic_fakes import OrthogonalEmbedder
from tests.llm import FakeRecorder, gateway

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

KNOBS = Knobs(output_cap_tokens=2048, reservation_seconds=900, chars_per_token=3)
# A far-off day, so the shared daily totals and every fresh user's allowance start at zero.
T0 = datetime(2031, 6, 1, 12, 0, tzinfo=UTC)
CONCEPT_BLOCK = re.compile(r'<data name="concept">\n(.*?)\n</data>', re.DOTALL)
NO_PREREQUISITES = json.dumps({"prerequisites": []})


def budget_config(per_day: int = 3, breaker: int = 10**12) -> BudgetConfig:
    return BudgetConfig(
        limits={"free": 10**9, "instance": 10**9},
        knobs=KNOBS,
        breaker_daily_micro_usd=breaker,
        new_maps_per_day=per_day,
    )


def answer(*names: str) -> str:
    return json.dumps({"prerequisites": [{"name": n, "description": f"About {n}"} for n in names]})


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Scripted(FixtureAdapter):
    """Answers a prerequisites prompt by the concept it names; every other prompt says 'no'."""

    def __init__(self, script: dict[str, str]) -> None:
        super().__init__({"concept_match@v1": json.dumps({"same_idea": False})})
        self.script = script
        self.asked: list[str] = []
        self.fail = False
        self.before: Any = None  # awaited before each prerequisites answer

    async def complete(self, request: LlmRequest) -> Completion:
        if request.prompt_id != "map_prerequisites@v1":
            return await super().complete(request)
        if self.before is not None:
            await self.before()
        if self.fail:
            raise LlmProviderError("down")
        found = CONCEPT_BLOCK.search(request.messages[-1].content)
        assert found is not None
        concept = found[1]
        self.asked.append(concept)
        text_ = self.script.get(concept, NO_PREREQUISITES)
        return Completion(text=text_, usage=self._usage(request, text_))


@dataclass
class Rig:
    stack: Stack
    app: Database
    content: ContentDatabase
    sched: SchedDatabase
    redis: Redis
    clock: Clock
    committed: list[MapCommitted] = field(default_factory=list)

    def builder(self, adapter: FixtureAdapter, **overrides: Any) -> MapBuilder:
        llm = overrides.pop("llm", None) or gateway(DEFAULT_ROOT, FakeRecorder(), adapter)
        concepts = ConceptWriter(self.content, OrthogonalEmbedder(), llm, self.clock)
        options: dict[str, Any] = {"max_depth": 3, "max_nodes": 40, "renew_seconds": 999.0}
        options.update(overrides)
        builder = MapBuilder(
            content_db=self.content,
            redis=self.redis,
            gateway=llm,
            concepts=concepts,
            clock=self.clock,
            **options,
        )

        async def remember(event: MapCommitted) -> None:
            self.committed.append(event)

        builder.on_commit(remember)
        return builder

    async def concept(self, name: str) -> UUID:
        llm = gateway(DEFAULT_ROOT, FakeRecorder(), Scripted({}))
        writer = ConceptWriter(self.content, OrthogonalEmbedder(), llm, self.clock)
        return (await writer.ensure_concept(name, f"About {name}")).id

    async def request(
        self,
        concept_id: UUID,
        user: UUID | None = None,
        config: BudgetConfig | None = None,
        traceparent: str | None = None,
    ) -> MapBuildRequest:
        async with self.app.user_tx(user or uuid4()) as uow:
            return await service.request_map_build(
                uow,
                concept_id=concept_id,
                now=self.clock(),
                budget_config=config or budget_config(),
                traceparent=traceparent,
                request_id="req-1",
            )

    async def row(self, build_id: UUID) -> dict[str, Any]:
        async with self.content.content_tx() as uow:
            result = await uow.session.execute(
                text(
                    "SELECT status, error_code, base_map_id, lease_token FROM map_builds"
                    " WHERE id = :id"
                ),
                {"id": build_id},
            )
            return dict(result.one()._mapping)

    async def sweep(self, now: datetime) -> int:
        return await sweep_expired(
            sched_db=self.sched, content_db=self.content, redis=self.redis, now=now
        )

    async def events(self, build_id: UUID) -> list[dict[str, Any]]:
        entries = await self.redis.xrange(stream_key(build_id))
        return [json.loads(fields[b"data"]) for _, fields in entries]

    async def sql(self, statement: str, **params: Any) -> list[Any]:
        async with self.content.content_tx() as uow:
            return list((await uow.session.execute(text(statement), params)).all())


FORGET = """
DELETE FROM map_builds WHERE topic_concept_id = ANY(:ids);
DELETE FROM base_map_nodes WHERE concept_id = ANY(:ids)
    OR base_map_id IN (SELECT id FROM base_maps WHERE root_concept_id = ANY(:ids));
UPDATE map_builds SET base_map_id = NULL WHERE base_map_id IN
    (SELECT id FROM base_maps WHERE root_concept_id = ANY(:ids));
DELETE FROM base_maps WHERE root_concept_id = ANY(:ids);
DELETE FROM edges WHERE src_id = ANY(:ids) OR dst_id = ANY(:ids);
DELETE FROM concept_aliases WHERE new_id = ANY(:ids);
DELETE FROM concepts WHERE id = ANY(:ids)
"""


@pytest.fixture
async def rig(stack: Stack) -> AsyncIterator[Rig]:
    """A rig that removes the concepts its test made, so other tests see the graph as it was
    (some of them put vectors on fixed axes)."""
    app = Database(stack.app_url)
    content = ContentDatabase(stack.content_url)
    sched = SchedDatabase(stack.sched_url)
    redis = Redis.from_url(stack.redis_url)
    the_rig = Rig(stack, app, content, sched, redis, Clock())
    before = {row[0] for row in await the_rig.sql("SELECT id FROM concepts")}
    yield the_rig
    new = [row[0] for row in await the_rig.sql("SELECT id FROM concepts") if row[0] not in before]
    engine = create_async_engine(stack.migrate_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            for statement in filter(str.strip, FORGET.split(";")):
                await connection.execute(text(statement), {"ids": new})
    finally:
        await engine.dispose()
    await redis.aclose()
    for db in (app, content, sched):
        await db.dispose()


def tag() -> str:
    return uuid4().hex[:8]


async def test_a_full_build_streams_checks_and_commits_one_base_map(rig: Rig) -> None:
    t = tag()
    root, a, b, c = (f"{n} {t}" for n in ("Root", "Alpha", "Beta", "Gamma"))
    adapter = Scripted(
        {
            root: answer(a, b, root, "  "),  # the concept itself and a blank name are dropped
            a: answer(c),
            b: answer(c, a),
            c: answer(b),  # b -> c would close the loop c -> b
        }
    )
    concept_id = await rig.concept(root)
    started = await rig.request(concept_id)
    assert started.status == "started" and started.build_id is not None
    build_id = started.build_id

    assert await rig.builder(adapter).run(build_id) == "done"

    events = await rig.events(build_id)
    assert [e["v"] for e in events] == [1] * len(events)
    assert [e["type"] for e in events][:3] == ["map.node", "map.node", "map.edge"]
    assert [n["name"] for n in events if n["type"] == "map.node"] == [root, a, b, c]
    done = events[-1]
    assert done["type"] == "map.done"
    assert (done["nodes"], done["edges"]) == (4, 5)
    assert [(d["src"], d["dst"]) for d in done["dropped_edges"]] == [(b, c)]
    assert await rig.redis.ttl(stream_key(build_id)) > 0

    row = await rig.row(build_id)
    assert (row["status"], row["error_code"]) == ("done", None)
    maps = await rig.sql(
        "SELECT id, prompt_id, model, policy_version FROM base_maps WHERE root_concept_id = :c",
        c=concept_id,
    )
    assert [tuple(m)[1:] for m in maps] == [("map_prerequisites@v1", "fixture", POLICY_VERSION)]
    assert row["base_map_id"] == maps[0].id
    nodes = await rig.sql(
        "SELECT c.name, n.depth FROM base_map_nodes n JOIN concepts c ON c.id = n.concept_id"
        " WHERE n.base_map_id = :m ORDER BY n.position",
        m=maps[0].id,
    )
    assert [tuple(n) for n in nodes] == [(root, 0), (a, 1), (b, 1), (c, 2)]
    stored = await rig.sql(
        "SELECT s.name, d.name FROM edges e JOIN concepts s ON s.id = e.src_id"
        " JOIN concepts d ON d.id = e.dst_id WHERE d.name LIKE :p",
        p=f"% {t}",
    )
    assert {tuple(e) for e in stored} == {(a, root), (b, root), (c, a), (c, b), (a, b)}
    assert [(m.build_id, m.nodes, m.edges) for m in rig.committed] == [(build_id, 4, 5)]
    assert rig.committed[0].base_map_id == maps[0].id


async def test_two_requests_share_one_build_and_spend_one_allowance(rig: Rig) -> None:
    concept_id = await rig.concept(f"Shared {tag()}")
    first_user, second_user = uuid4(), uuid4()
    config = budget_config(per_day=1)
    first = await rig.request(concept_id, first_user, config, traceparent="00-aa-bb-01")
    second = await rig.request(concept_id, second_user, config)
    assert (first.status, second.status) == ("started", "attached")
    assert second.build_id == first.build_id
    rows = await rig.sql(
        "SELECT traceparent, request_id, status FROM map_builds WHERE topic_concept_id = :c",
        c=concept_id,
    )
    assert [tuple(r) for r in rows] == [("00-aa-bb-01", "req-1", "running")]
    async with rig.app.user_tx(second_user) as uow:
        used = await uow.session.scalar(
            text("SELECT coalesce(sum(used), 0) FROM budget_map_allowance")
        )
    assert used == 0  # the second user attached and was not charged


async def test_a_cached_map_is_returned_with_no_row_and_no_allowance(rig: Rig) -> None:
    root = f"Cached {tag()}"
    concept_id = await rig.concept(root)
    started = await rig.request(concept_id)
    assert started.build_id is not None
    await rig.builder(Scripted({})).run(started.build_id)
    user = uuid4()
    cached = await rig.request(concept_id, user, budget_config(per_day=1))
    assert (cached.status, cached.build_id) == ("cached", None)
    assert cached.base_map_id == (await rig.row(started.build_id))["base_map_id"]
    async with rig.app.user_tx(user) as uow:
        assert await uow.session.scalar(text("SELECT count(*) FROM budget_map_allowance")) == 0
    rows = await rig.sql(
        "SELECT count(*) FROM map_builds WHERE topic_concept_id = :c", c=concept_id
    )
    assert rows[0][0] == 1


async def test_a_used_up_allowance_refuses_and_leaves_no_row(rig: Rig) -> None:
    user = uuid4()
    first = await rig.concept(f"One {tag()}")
    second = await rig.concept(f"Two {tag()}")
    config = budget_config(per_day=1)
    await rig.request(first, user, config)
    with pytest.raises(MapAllowanceExceededError):
        await rig.request(second, user, config)
    rows = await rig.sql("SELECT count(*) FROM map_builds WHERE topic_concept_id = :c", c=second)
    assert rows[0][0] == 0


async def test_an_open_breaker_refuses_a_new_build_before_it_costs_anything(rig: Rig) -> None:
    concept_id = await rig.concept(f"Breaker {tag()}")
    with pytest.raises(BreakerOpenError):
        await rig.request(concept_id, config=budget_config(breaker=0))
    rows = await rig.sql(
        "SELECT count(*) FROM map_builds WHERE topic_concept_id = :c", c=concept_id
    )
    assert rows[0][0] == 0


async def test_without_budgets_a_build_starts_and_claims_nothing(rig: Rig) -> None:
    concept_id = await rig.concept(f"Free {tag()}")
    async with rig.app.user_tx(uuid4()) as uow:
        found = await service.request_map_build(
            uow,
            concept_id=concept_id,
            now=T0,
            budget_config=None,
            traceparent=None,
            request_id=None,
        )
    assert found.status == "started"


async def test_generation_failure_marks_the_build_failed_and_stores_nothing(rig: Rig) -> None:
    root = f"Broken {tag()}"
    concept_id = await rig.concept(root)
    started = await rig.request(concept_id)
    assert started.build_id is not None
    adapter = Scripted({})
    adapter.fail = True
    assert await rig.builder(adapter).run(started.build_id) == "failed"
    row = await rig.row(started.build_id)
    assert (row["status"], row["error_code"], row["base_map_id"]) == (
        "failed",
        "generation_failed",
        None,
    )
    events = await rig.events(started.build_id)
    assert [e["type"] for e in events] == ["map.node", "map.failed"]
    assert events[-1]["code"] == "generation_failed"
    maps = await rig.sql("SELECT count(*) FROM base_maps WHERE root_concept_id = :c", c=concept_id)
    assert maps[0][0] == 0
    # A retry is a new build with its own key.
    again = await rig.request(concept_id)
    assert again.status == "started" and again.build_id != started.build_id


async def test_an_answer_that_is_not_the_schema_fails_the_build(rig: Rig) -> None:
    root = f"Invalid {tag()}"
    concept_id = await rig.concept(root)
    started = await rig.request(concept_id)
    assert started.build_id is not None
    adapter = Scripted({root: json.dumps({"prerequisites": [{"name": "x", "state": "known"}]})})
    assert await rig.builder(adapter).run(started.build_id) == "failed"
    assert (await rig.row(started.build_id))["error_code"] == "generation_failed"
    maps = await rig.sql("SELECT count(*) FROM base_maps WHERE root_concept_id = :c", c=concept_id)
    assert maps[0][0] == 0


async def test_depth_and_node_limits_stop_the_build_with_a_valid_map(rig: Rig) -> None:
    t = tag()
    root, a, b, c = (f"{n} {t}" for n in ("Root", "Alpha", "Beta", "Gamma"))
    script = {root: answer(a, b), a: answer(c), b: answer(c)}
    shallow = await rig.concept(root)
    started = await rig.request(shallow)
    assert started.build_id is not None
    adapter = Scripted(script)
    assert await rig.builder(adapter, max_depth=1).run(started.build_id) == "done"
    assert adapter.asked == [root]  # depth 1: only the topic itself is expanded
    done = (await rig.events(started.build_id))[-1]
    assert done["nodes"] == 3

    capped_root = f"Capped {t}"
    capped = await rig.concept(capped_root)
    again = await rig.request(capped)
    assert again.build_id is not None
    adapter = Scripted({capped_root: answer(a, b, c)})
    assert await rig.builder(adapter, max_nodes=3).run(again.build_id) == "done"
    done = (await rig.events(again.build_id))[-1]
    assert done["nodes"] == 3  # the cap stopped it; nothing else was asked
    assert adapter.asked == [capped_root]


async def test_a_task_delivered_twice_does_nothing_the_second_time(rig: Rig) -> None:
    concept_id = await rig.concept(f"Twice {tag()}")
    started = await rig.request(concept_id)
    assert started.build_id is not None
    adapter = Scripted({})
    builder = rig.builder(adapter)
    assert await builder.run(started.build_id) == "done"
    assert await builder.run(started.build_id) == "skipped"
    assert len(rig.committed) == 1
    # A running build that another worker already took is not taken twice either.
    other = await rig.concept(f"Taken {tag()}")
    taken = await rig.request(other)
    assert taken.build_id is not None
    async with rig.content.content_tx() as uow:
        await uow.session.execute(
            text("UPDATE map_builds SET lease_token = :t WHERE id = :id"),
            {"t": uuid4(), "id": taken.build_id},
        )
    assert await builder.run(taken.build_id) == "skipped"


async def test_the_sweeper_fails_an_expired_lease_and_tells_the_stream(rig: Rig) -> None:
    concept_id = await rig.concept(f"Stale {tag()}")
    started = await rig.request(concept_id)
    assert started.build_id is not None
    assert await rig.sweep(T0 + timedelta(minutes=1)) == 0  # still queued
    # Other tests leave running builds behind in the shared database; they expire too.
    assert await rig.sweep(T0 + timedelta(minutes=10)) >= 1
    row = await rig.row(started.build_id)
    assert (row["status"], row["error_code"]) == ("failed", "lease_expired")
    events = await rig.events(started.build_id)
    assert [(e["type"], e.get("code")) for e in events] == [("map.failed", "lease_expired")]
    assert await rig.sweep(T0 + timedelta(minutes=11)) == 0
    # The task that arrives late finds a failed row and does nothing.
    assert await rig.builder(Scripted({})).run(started.build_id) == "skipped"


async def test_a_late_commit_after_the_lease_was_lost_stores_nothing(rig: Rig) -> None:
    t = tag()
    root, a = f"Slow {t}", f"Dep {t}"
    concept_id = await rig.concept(root)
    started = await rig.request(concept_id)
    assert started.build_id is not None
    adapter = Scripted({root: answer(a)})

    async def sleep_past_the_lease() -> None:
        adapter.before = None  # only the first answer is late
        rig.clock.now = T0 + timedelta(hours=1)
        swept = await rig.sweep(rig.clock.now)
        assert swept == 1

    adapter.before = sleep_past_the_lease
    assert await rig.builder(adapter).run(started.build_id) == "lease_lost"
    assert (await rig.row(started.build_id))["error_code"] == "lease_expired"
    maps = await rig.sql("SELECT count(*) FROM base_maps WHERE root_concept_id = :c", c=concept_id)
    assert maps[0][0] == 0
    assert rig.committed == []
    types = [e["type"] for e in await rig.events(started.build_id)]
    assert "map.done" not in types and "map.failed" in types


async def test_a_worker_that_notices_the_lost_lease_stops_asking_the_model(rig: Rig) -> None:
    root = f"Noticed {tag()}"
    concept_id = await rig.concept(root)
    started = await rig.request(concept_id)
    assert started.build_id is not None
    adapter = Scripted({root: answer(f"Dep {tag()}")})

    async def lose_the_lease_then_wait() -> None:
        adapter.before = None
        rig.clock.now = T0 + timedelta(hours=1)
        assert await rig.sweep(rig.clock.now) == 1
        await asyncio.sleep(5)  # the renewal check ends the build long before this returns

    adapter.before = lose_the_lease_then_wait
    builder = rig.builder(adapter, renew_seconds=0.1)
    assert await asyncio.wait_for(builder.run(started.build_id), timeout=3) == "lease_lost"
    assert adapter.asked == []
    assert rig.committed == []


async def test_the_lease_is_renewed_while_the_worker_is_busy(rig: Rig) -> None:
    root = f"Busy {tag()}"
    concept_id = await rig.concept(root)
    rig.clock.now = datetime.now(UTC)
    started = await rig.request(concept_id)
    assert started.build_id is not None
    adapter = Scripted({})

    async def take_longer_than_one_lease() -> None:
        await asyncio.sleep(1.5)

    adapter.before = take_longer_than_one_lease
    # The lease is 1 s, the answer takes 1.5 s: only renewal every 0.2 s lets the commit through.
    builder = rig.builder(adapter, lease_seconds=1.0, renew_seconds=0.2)
    assert await builder.run(started.build_id) == "done"


async def test_a_failing_after_commit_hook_does_not_undo_the_map(rig: Rig) -> None:
    concept_id = await rig.concept(f"Hook {tag()}")
    started = await rig.request(concept_id)
    assert started.build_id is not None
    builder = rig.builder(Scripted({}))

    async def broken(_event: MapCommitted) -> None:
        raise RuntimeError("hook bug")

    builder.on_commit(broken)
    assert await builder.run(started.build_id) == "done"
    assert (await rig.row(started.build_id))["status"] == "done"
    assert len(rig.committed) == 1


async def test_one_running_build_per_topic_is_enforced_by_the_database(rig: Rig) -> None:
    concept_id = await rig.concept(f"Unique {tag()}")
    await rig.request(concept_id)
    with pytest.raises(DBAPIError, match="map_builds_one_running"):
        async with rig.app.user_tx(uuid4()) as uow:
            await uow.session.execute(
                text(
                    "INSERT INTO map_builds (id, topic_concept_id, status, idempotency_key,"
                    " lease_until, created_at) VALUES (:id, :c, 'running', :k, now(), now())"
                ),
                {"id": uuid4(), "c": concept_id, "k": f"other-{tag()}"},
            )


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM map_builds",
        "SELECT * FROM users",
        "SELECT * FROM user_topics",
        "SELECT * FROM budget_ledger",
        "SELECT * FROM concepts",
        "SELECT * FROM budget_daily_totals",
        "SELECT * FROM instance_settings",
        "UPDATE map_builds SET status = 'failed'",
        "DELETE FROM budget_daily_totals",
    ],
)
async def test_the_scheduler_role_sees_only_ids(rig: Rig, statement: str) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with rig.sched.system_tx() as uow:
            await uow.session.execute(text(statement))


async def test_the_scheduler_role_reads_the_id_only_view(rig: Rig) -> None:
    concept_id = await rig.concept(f"View {tag()}")
    started = await rig.request(concept_id)
    async with rig.sched.system_tx() as uow:
        rows = (
            await uow.session.execute(text("SELECT kind, id, lease_until FROM pending_jobs"))
        ).all()
    assert ("map_build", started.build_id) in {(r.kind, r.id) for r in rows}
    assert all(set(r._mapping) == {"kind", "id", "lease_until"} for r in rows)


async def test_the_app_role_can_start_a_build_but_not_change_one(rig: Rig) -> None:
    concept_id = await rig.concept(f"Rights {tag()}")
    started = await rig.request(concept_id)
    with pytest.raises(DBAPIError, match="permission denied"):
        async with rig.app.user_tx(uuid4()) as uow:
            await uow.session.execute(
                text("UPDATE map_builds SET status = 'done' WHERE id = :id"),
                {"id": started.build_id},
            )


class RaisingGateway:
    """Stands in for the gateway where the model answer is replaced by an error."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def structured(self, *args: Any, **kwargs: Any) -> Any:
        raise self.error


async def start(rig: Rig, name: str) -> UUID:
    started = await rig.request(await rig.concept(f"{name} {tag()}"))
    assert started.build_id is not None
    return started.build_id


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (BreakerOpenError(T0), "breaker_open"),
        (BudgetExceededError(T0), "budget_exceeded"),
    ],
)
async def test_a_refusal_by_the_budget_is_told_apart_from_a_generation_failure(
    rig: Rig, error: Exception, code: str
) -> None:
    build_id = await start(rig, "Refused")
    builder = rig.builder(Scripted({}), llm=RaisingGateway(error))
    assert await builder.run(build_id) == "failed"
    assert (await rig.row(build_id))["error_code"] == code
    assert (await rig.events(build_id))[-1] == {"v": 1, "type": "map.failed", "code": code}


async def test_a_passing_infrastructure_error_hands_the_build_back_for_the_retry(rig: Rig) -> None:
    build_id = await start(rig, "Blip")
    flaky = rig.builder(Scripted({}), llm=RaisingGateway(OSError("blip")), transient=(OSError,))
    with pytest.raises(OSError, match="blip"):
        await flaky.run(build_id)
    row = await rig.row(build_id)
    assert (row["status"], row["lease_token"], row["error_code"]) == ("running", None, None)
    assert "map.failed" not in [e["type"] for e in await rig.events(build_id)]
    assert await rig.builder(Scripted({})).run(build_id) == "done"  # the retry takes it


async def test_an_error_that_is_not_passing_fails_the_build_and_raises(rig: Rig) -> None:
    build_id = await start(rig, "Bug")
    builder = rig.builder(Scripted({}), llm=RaisingGateway(KeyError("bug")), transient=(OSError,))
    with pytest.raises(KeyError):
        await builder.run(build_id)
    assert (await rig.row(build_id))["error_code"] == "generation_failed"


async def test_a_redelivered_task_takes_over_a_build_whose_worker_died(rig: Rig) -> None:
    build_id = await start(rig, "Died")
    async with rig.content.content_tx() as uow:  # a worker took it, then its lease ran out
        await uow.session.execute(
            text("UPDATE map_builds SET lease_token = :t, lease_until = :u WHERE id = :id"),
            {"t": uuid4(), "u": T0 - timedelta(minutes=1), "id": build_id},
        )
    assert await rig.builder(Scripted({})).run(build_id) == "done"


async def test_a_database_error_while_renewing_is_not_taken_for_a_lost_lease(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    build_id = await start(rig, "Renew")
    adapter = Scripted({})

    async def wait_for_the_renewal() -> None:
        await asyncio.sleep(5)

    async def broken(*args: Any) -> bool:
        raise OSError("db blip")

    adapter.before = wait_for_the_renewal
    monkeypatch.setattr(builds, "renew", broken)
    builder = rig.builder(adapter, renew_seconds=0.05, transient=(OSError,))
    with pytest.raises(OSError, match="db blip"):
        await asyncio.wait_for(builder.run(build_id), timeout=3)
    assert (await rig.row(build_id))["lease_token"] is None  # handed back, not abandoned


async def test_a_build_past_its_deadline_fails_and_frees_the_topic(rig: Rig) -> None:
    root = f"Stuck {tag()}"
    concept_id = await rig.concept(root)
    started = await rig.request(concept_id)
    assert started.build_id is not None
    adapter = Scripted({})

    async def never_answers() -> None:
        await asyncio.sleep(30)

    adapter.before = never_answers
    builder = rig.builder(adapter, deadline_seconds=0.3)
    assert await asyncio.wait_for(builder.run(started.build_id), timeout=5) == "failed"
    assert (await rig.row(started.build_id))["error_code"] == "generation_failed"
    again = await rig.request(concept_id)
    assert again.status == "started"


async def test_dropped_candidates_are_counted_by_reason(rig: Rig) -> None:
    t = tag()
    root, a = f"Counted {t}", f"Part {t}"
    started = await rig.request(await rig.concept(root))
    assert started.build_id is not None
    adapter = Scripted({root: answer(root, a, a, "  ")})
    with structlog.testing.capture_logs() as logs:
        assert await rig.builder(adapter).run(started.build_id) == "done"
    done = next(entry for entry in logs if entry["event"] == "map_build_done")
    assert done["drops"] == {"self": 1, "duplicate_edge": 1, "blank": 1}
