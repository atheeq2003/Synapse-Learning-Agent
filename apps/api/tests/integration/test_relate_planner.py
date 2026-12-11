"""The relate plan job against Postgres: the planner graph runs through the real gateway with the
`fixture` adapter, and its result lands in one user-owned `relate_plans` row.

Concepts, evidence and replies are seeded with the finder's helpers. Each model answer is scripted
per prompt id; the adapter records every call so a test can say how many model calls were made.
"""

import asyncio
import json
import random
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.engine import CursorResult

from synapse.budget import service as budget
from synapse.budget.service import LlmCapacity
from synapse.platform.db import Database, SchedDatabase
from synapse.platform.embedder import EMBEDDING_DIM
from synapse.platform.llm.adapters.base import LlmRequest
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.errors import LlmProviderError
from synapse.platform.llm.prompts import DEFAULT_ROOT
from synapse.tutor.relate import planner
from synapse.tutor.relate.graph import BRIDGE, CHOOSE, JUDGE
from tests.integration import test_relate_finder as finder
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_relate_finder import (
    concept,
    fill_up_learned,
    learned,
    reply_on,
    target,
)
from tests.integration.test_tutor_api import open_thread
from tests.llm import FakeRecorder, gateway

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
GOOD = {"correct": 0.9, "relevant": 0.9, "uses_anchor": 0.9}
BAD = {"correct": 0.1, "relevant": 0.9, "uses_anchor": 0.9}


class Scripted(FixtureAdapter):
    """Answers each prompt id from a list, in order; the last answer repeats. Records each call."""

    def __init__(self, answers: dict[str, list[str]]) -> None:
        super().__init__()
        self._answers = {prompt: list(options) for prompt, options in answers.items()}
        self.calls: list[str] = []

    def _text_for(self, prompt_id: str) -> str:
        self.calls.append(prompt_id)
        options = self._answers.get(prompt_id)
        if not options:
            raise LlmProviderError("fixture_missing")
        return options.pop(0) if len(options) > 1 else options[0]

    async def complete(self, request: LlmRequest) -> Any:
        return await super().complete(request)


def pick(candidate: UUID) -> str:
    return json.dumps({"candidate_id": str(candidate)})


def bridge(text_: str = "Like Near, except it adds one step.") -> str:
    return json.dumps({"text": text_})


def rubric(scores: dict[str, float]) -> str:
    return json.dumps(scores)


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture(autouse=True)
def own_plane(monkeypatch: pytest.MonkeyPatch) -> None:
    """Concepts of other tests share the database; each test gets its own two embedding axes."""
    axes = random.sample(range(1, EMBEDDING_DIM), 2)
    monkeypatch.setattr(finder, "PLANE", tuple(axes))


def request_plan(stack: Stack, user: User, concept_id: UUID, now: datetime = NOW) -> UUID | None:
    return asyncio.run(_request(stack.app_url, user, concept_id, now))


async def _request(url: str, user: User, concept_id: UUID, now: datetime) -> UUID | None:
    database = Database(url)
    try:
        async with database.user_tx(user.id) as uow:
            return await planner.request(
                uow, concept_id, now=now, traceparent=None, request_id=None
            )
    finally:
        await database.dispose()


def run_plan(stack: Stack, plan_id: UUID, adapter: FixtureAdapter) -> str:
    return asyncio.run(_run(stack, plan_id, adapter))


async def _run(stack: Stack, plan_id: UUID, adapter: FixtureAdapter) -> str:
    database = Database(stack.app_url)
    sched = SchedDatabase(stack.sched_url)
    try:
        model_gateway = gateway(DEFAULT_ROOT, FakeRecorder(), adapter)
        return await planner.run(
            sched_db=sched, database=database, gateway=model_gateway, plan_id=plan_id, now=NOW
        )
    finally:
        await database.dispose()
        await sched.dispose()


def stored(api: Api, plan_id: UUID) -> Any:
    rows = api.owner("SELECT * FROM relate_plans WHERE id = :id", id=plan_id)
    assert len(rows) == 1
    return rows[0]


def prompts_of(row: Any) -> dict[str, str]:
    value = row.prompt_versions
    return json.loads(value) if isinstance(value, str) else dict(value)


def familiar(api: Api, user: User, name: str, cosine: float, seq: int) -> tuple[UUID, UUID]:
    """A Learned concept with a finished reply where it was learned; returns (concept, reply)."""
    near = concept(api, name, cosine)
    learned(api, user, near, seq=seq)
    return near, reply_on(api, user, near)


def queued_for(api: Api, user: User, goal: UUID) -> list[Any]:
    return api.owner(
        "SELECT id FROM relate_plans WHERE user_id = :u AND concept_id = :c",
        u=user.id,
        c=goal,
    )


def test_a_passed_bridge_is_stored_as_a_relate_plan_and_the_job_is_idempotent(
    api: Api, stack: Stack
) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    near, reply = familiar(api, user, "Near", 0.9, seq=1)
    fill_up_learned(api, user, first_seq=2)
    adapter = Scripted({CHOOSE: [pick(near)], BRIDGE: [bridge()], JUDGE: [rubric(GOOD)]})
    plan_id = request_plan(stack, user, goal)
    assert plan_id is not None

    assert run_plan(stack, plan_id, adapter) == "done"

    row = stored(api, plan_id)
    assert (row.status, row.kind, row.reason) == ("done", "relate", None)
    assert (row.anchor_concept_id, row.source_message_id) == (near, reply)
    assert row.bridge_text == "Like Near, except it adds one step."
    assert row.model == "fixture"  # the large role drafted the bridge
    assert prompts_of(row) == {"choose": CHOOSE, "bridge": BRIDGE, "judge": JUDGE}
    assert adapter.calls == [CHOOSE, BRIDGE, JUDGE]
    # A second run of a done row makes no call and changes nothing.
    assert run_plan(stack, plan_id, adapter) == "skipped"
    assert adapter.calls == [CHOOSE, BRIDGE, JUDGE]


def test_a_failed_judge_retries_with_the_next_candidate_then_relates(
    api: Api, stack: Stack
) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    first, _ = familiar(api, user, "First", 0.92, seq=1)
    second, reply = familiar(api, user, "Second", 0.85, seq=2)
    fill_up_learned(api, user, first_seq=3)
    adapter = Scripted(
        {
            CHOOSE: [pick(first), pick(second)],
            BRIDGE: [bridge()],
            JUDGE: [rubric(BAD), rubric(GOOD)],
        }
    )
    plan_id = request_plan(stack, user, goal)
    assert plan_id is not None

    assert run_plan(stack, plan_id, adapter) == "done"

    row = stored(api, plan_id)
    assert (row.kind, row.anchor_concept_id, row.source_message_id) == (
        "relate",
        second,
        reply,
    )
    assert adapter.calls == [CHOOSE, BRIDGE, JUDGE] * 2


def test_a_judge_that_keeps_rejecting_ends_plain_after_two_retries(api: Api, stack: Stack) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    picks = [familiar(api, user, f"Near {i}", 0.95 - i * 0.02, seq=i + 1)[0] for i in range(3)]
    fill_up_learned(api, user, first_seq=5)
    adapter = Scripted({CHOOSE: [pick(p) for p in picks], BRIDGE: [bridge()], JUDGE: [rubric(BAD)]})
    plan_id = request_plan(stack, user, goal)
    assert plan_id is not None

    assert run_plan(stack, plan_id, adapter) == "done"

    row = stored(api, plan_id)
    assert (row.kind, row.reason, row.anchor_concept_id, row.bridge_text) == (
        "plain",
        "judge_rejected",
        None,
        None,
    )
    assert adapter.calls == [CHOOSE, BRIDGE, JUDGE] * 3


def test_no_candidate_above_the_threshold_ends_plain_with_no_model_call(
    api: Api, stack: Stack
) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    weak = concept(api, "Weak", 0.4)
    learned(api, user, weak, seq=1)
    reply_on(api, user, weak)
    fill_up_learned(api, user, first_seq=2)
    adapter = Scripted({CHOOSE: [pick(weak)], BRIDGE: [bridge()], JUDGE: [rubric(GOOD)]})
    plan_id = request_plan(stack, user, goal)
    assert plan_id is not None

    assert run_plan(stack, plan_id, adapter) == "done"

    row = stored(api, plan_id)
    assert (row.kind, row.reason) == ("plain", "no_candidates")
    assert adapter.calls == []


def test_a_spent_budget_ends_plain_with_no_model_call(
    api: Api, stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    near, _ = familiar(api, user, "Near", 0.9, seq=1)
    fill_up_learned(api, user, first_seq=2)
    adapter = Scripted({CHOOSE: [pick(near)], BRIDGE: [bridge()], JUDGE: [rubric(GOOD)]})
    plan_id = request_plan(stack, user, goal)
    assert plan_id is not None

    async def spent(*_: object, **__: object) -> LlmCapacity:
        return LlmCapacity(False, None)

    monkeypatch.setattr(budget, "llm_capacity", spent)

    assert run_plan(stack, plan_id, adapter) == "done"

    row = stored(api, plan_id)
    assert (row.kind, row.reason) == ("plain", "budget_spent")
    assert adapter.calls == []


def test_fewer_than_three_learned_concepts_queue_no_plan(api: Api, stack: Stack) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    near, _ = familiar(api, user, "Near", 0.9, seq=1)
    assert near is not None
    assert request_plan(stack, user, goal) is None
    assert queued_for(api, user, goal) == []


def test_the_same_key_queues_one_plan(api: Api, stack: Stack) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    familiar(api, user, "Near", 0.9, seq=1)
    fill_up_learned(api, user, first_seq=2)
    first = request_plan(stack, user, goal)
    second = request_plan(stack, user, goal)
    assert first is not None and second is None
    assert len(queued_for(api, user, goal)) == 1


def test_opening_a_thread_queues_the_concept_plan_once_the_learner_is_ready(
    api: Api, stack: Stack
) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    familiar(api, user, "Near", 0.9, seq=1)
    fill_up_learned(api, user, first_seq=2)

    open_thread(api, user, goal)
    open_thread(api, user, goal)

    assert len(queued_for(api, user, goal)) == 1


def test_a_plan_is_visible_only_to_its_owner(api: Api, stack: Stack) -> None:
    owner = Harness(api).user(confirm=True)
    other = Harness(api).user(confirm=True)
    goal = target(api)
    near, _ = familiar(api, owner, "Near", 0.9, seq=1)
    fill_up_learned(api, owner, first_seq=2)
    plan_id = request_plan(stack, owner, goal)
    assert plan_id is not None and near is not None

    seen = asyncio.run(_visibility(stack.app_url, other, owner, goal, plan_id))

    assert seen == {"latest": None, "rows": 0, "updated": 0}


async def _visibility(
    url: str, other: User, owner: User, goal: UUID, plan_id: UUID
) -> dict[str, Any]:
    database = Database(url)
    try:
        async with database.user_tx(other.id) as uow:
            latest = await planner.latest(uow, goal)
            count = (
                await uow.session.execute(text("SELECT count(*) FROM relate_plans"))
            ).scalar_one()
            update = await uow.session.execute(
                text("UPDATE relate_plans SET status = 'queued' WHERE id = :id"),
                {"id": plan_id},
            )
            updated = cast(CursorResult[Any], update).rowcount
        return {"latest": latest, "rows": count, "updated": updated}
    finally:
        await database.dispose()


def test_the_owner_sees_the_latest_finished_plan(api: Api, stack: Stack) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    near, reply = familiar(api, user, "Near", 0.9, seq=1)
    fill_up_learned(api, user, first_seq=2)
    adapter = Scripted({CHOOSE: [pick(near)], BRIDGE: [bridge()], JUDGE: [rubric(GOOD)]})
    plan_id = request_plan(stack, user, goal)
    assert plan_id is not None
    run_plan(stack, plan_id, adapter)

    latest = asyncio.run(_latest(stack.app_url, user, goal))

    assert latest is not None
    assert (latest.kind, latest.anchor_concept_id, latest.source_message_id) == (
        "relate",
        near,
        reply,
    )


async def _latest(url: str, user: User, goal: UUID) -> Any:
    database = Database(url)
    try:
        async with database.user_tx(user.id) as uow:
            return await planner.latest(uow, goal)
    finally:
        await database.dispose()
