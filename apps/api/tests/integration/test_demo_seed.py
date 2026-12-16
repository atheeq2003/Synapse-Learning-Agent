"""The demo history: `synapse seed-demo` rebuilds the demo learner's maps, threads, scores and
sign-in rows from the committed fixture, on real Postgres, with no model call.

The states check reads the states the demo depends on right after a seed and 25 hours later: a
Fading concept before the one it is a prerequisite of, a relate callout that links back to an
earlier thread, and the two guided cards. Times are offsets from the seed time, so both reads agree.
"""

import asyncio
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.demo_seed import seed as history
from synapse.demo_seed.core.fixture import FixtureError, check, played_evidence
from synapse.graph.core.dashboard import DEMO_TOUR
from synapse.learning import service as learning
from synapse.learning.refresh_config import load as load_refresh_config
from synapse.platform.db import Database, MaintDatabase
from synapse.platform.embedder import EMBEDDING_DIM
from tests.integration import test_demo
from tests.integration.conftest import Stack
from tests.integration.test_demo import count, demo_id, visit
from tests.integration.test_identity import Api

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

# The demo account fixture (its seeded account), reused from the demo tests.
demo = test_demo.demo


class FakeEmbedder:
    """Every concept gets the same unit vector: the seed only stores them, nothing is compared."""

    model = "fake"
    dim = EMBEDDING_DIM

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[1.0] + [0.0] * (EMBEDDING_DIM - 1) for _ in texts]


@dataclass(frozen=True)
class Seeded:
    at: datetime
    report: history.SeedReport


def run_seed(stack: Stack, at: datetime) -> history.SeedReport:
    async def run() -> history.SeedReport | None:
        maint = MaintDatabase(stack.maint_url)
        try:
            return await history.run(maint, FakeEmbedder(), fixture=history.load(), seed_time=at)
        finally:
            await maint.engine.dispose()

    report = asyncio.run(run())
    assert report is not None
    return report


@pytest.fixture
def seeded(demo: Api, stack: Stack) -> Iterator[Seeded]:
    at = datetime.now(UTC)
    yield Seeded(at, run_seed(stack, at))


def concept(api: Api, name: str) -> UUID:
    rows = api.owner("SELECT id FROM concepts WHERE lower(name) = lower(:n)", n=name)
    assert len(rows) == 1, name
    return UUID(str(rows[0].id))


async def states_at(
    stack: Stack, user: UUID, concepts: Sequence[UUID], now: datetime
) -> dict[UUID, str]:
    database = Database(stack.app_url)
    try:
        async with database.user_tx(user, read_only=True) as uow:
            found = await learning.states_for(uow, concepts, now=now)
    finally:
        await database.dispose()
    return {concept_id: state for concept_id, state in found.items()}


async def weak_at(stack: Stack, user: UUID, target: UUID, now: datetime) -> list[UUID]:
    database = Database(stack.app_url)
    try:
        async with database.user_tx(user, read_only=True) as uow:
            found = await learning.weak_prerequisites(
                uow, target, now=now, threshold=load_refresh_config().threshold
            )
    finally:
        await database.dispose()
    return [item.concept_id for item in found]


def check_demo_states(api: Api, stack: Stack, at: datetime) -> None:
    user = demo_id(api)
    vanishing = concept(api, "Vanishing gradients")
    transformers = concept(api, "Transformers")
    rnn = concept(api, "RNN")
    backprop = concept(api, "Backpropagation")
    states = asyncio.run(states_at(stack, user, [vanishing, transformers, rnn, backprop], at))
    # A Fading concept before the one that needs it (the refresh offer's subject).
    assert states[vanishing] == "fading"
    assert states[transformers] != "fading"
    assert states[backprop] in ("learned", "fading", "learning")
    # Opening Transformers offers a refresh of its weak prerequisite, Vanishing gradients.
    assert asyncio.run(weak_at(stack, user, transformers, at)) == [vanishing]


def test_the_seed_writes_the_fixture_and_reports_its_counts(seeded: Seeded, demo: Api) -> None:
    fixture = history.load()
    assert seeded.report == history.SeedReport(
        concepts=len(fixture.concepts),
        topics=len(fixture.topics),
        evidence=len(fixture.evidence),
        threads=len(fixture.threads),
        sessions=len(fixture.sessions),
    )
    user = demo_id(demo)
    assert count(demo, "SELECT count(*) AS n FROM user_topics WHERE user_id = :u", u=user) == 2
    assert count(demo, "SELECT count(*) AS n FROM tutor_threads WHERE user_id = :u", u=user) == 4
    assert count(demo, "SELECT count(*) AS n FROM evidence_events WHERE user_id = :u", u=user) == 11


def test_the_demo_states_hold_right_after_the_seed_and_25_hours_later(
    seeded: Seeded, demo: Api, stack: Stack
) -> None:
    check_demo_states(demo, stack, seeded.at)
    check_demo_states(demo, stack, seeded.at + timedelta(hours=25))


def test_the_relate_callout_links_back_to_the_earlier_thread(seeded: Seeded, demo: Api) -> None:
    user = demo_id(demo)
    rnn = concept(demo, "RNN")
    backprop = concept(demo, "Backpropagation")
    rows = demo.owner(
        """
        SELECT m.relate_concept_id, m.created_at, t.concept_id AS thread_concept,
               src.created_at AS source_at, src_t.concept_id AS source_concept
        FROM messages m
        JOIN tutor_threads t ON t.id = m.thread_id
        JOIN messages src ON src.id = m.relate_message_id
        JOIN tutor_threads src_t ON src_t.id = src.thread_id
        WHERE m.user_id = :u AND m.relate_concept_id IS NOT NULL
        """,
        u=user,
    )
    assert len(rows) == 1
    row = rows[0]
    assert UUID(str(row.thread_concept)) == rnn
    assert UUID(str(row.relate_concept_id)) == backprop
    assert UUID(str(row.source_concept)) == backprop
    # The reply it links to is on an earlier thread than the RNN reply that carries the callout.
    assert row.source_at < row.created_at


def test_the_guided_cards_open_the_refresh_and_the_relate_concepts(
    seeded: Seeded, demo: Api
) -> None:
    visitor = visit(demo)
    response = demo.client.get("/v1/dashboard", headers=visitor.headers())
    assert response.status_code == 200, response.text
    guided = response.json()["guided"]
    assert [step["kind"] for step in guided] == ["refresh", "relate"]
    assert [step["concept_name"] for step in guided] == [name for _, name in DEMO_TOUR]
    assert all(step["topic_id"] for step in guided)


def test_the_sessions_and_access_log_show_only_fixture_rows(seeded: Seeded, demo: Api) -> None:
    visitor = visit(demo)
    sessions = demo.client.get("/v1/sessions", headers=visitor.headers())
    assert sessions.status_code == 200, sessions.text
    assert len(sessions.json()["items"]) == len(history.load().sessions)
    events = demo.client.get("/v1/audit/events", headers=visitor.headers())
    assert events.status_code == 200, events.text
    types = {item["event"] for item in events.json()["items"]}
    assert types <= {"sign_in", "session_created"}
    assert events.json()["items"], "the fixture's sign-ins are listed"


def test_seeding_again_rebuilds_the_same_history_without_duplicates(
    seeded: Seeded, demo: Api, stack: Stack
) -> None:
    later = seeded.at + timedelta(hours=25)
    again = run_seed(stack, later)
    assert again == seeded.report
    user = demo_id(demo)
    assert count(demo, "SELECT count(*) AS n FROM user_topics WHERE user_id = :u", u=user) == 2
    assert count(demo, "SELECT count(*) AS n FROM evidence_events WHERE user_id = :u", u=user) == 11
    assert count(demo, "SELECT count(*) AS n FROM sessions WHERE user_id = :u", u=user) == 3
    # Each sign-in writes two access-log rows; a rebuild replaces them rather than adding copies.
    sign_ins = count(
        demo, "SELECT count(*) AS n FROM audit_events WHERE actor_user_id = :u", u=user
    )
    assert sign_ins == 2 * len(history.load().sessions)
    # The shared map of each root is kept, not stored again.
    maps = demo.owner(
        "SELECT count(*) AS n FROM base_maps WHERE root_concept_id IN"
        " (SELECT id FROM concepts WHERE lower(name) IN ('transformers', 'rnn'))"
    )
    assert int(maps[0].n) == 2
    check_demo_states(demo, stack, later)


def test_a_fixture_that_breaks_a_rule_is_refused_with_the_rule_named() -> None:
    document: dict[str, Any] = {
        "version": 1,
        "concepts": [{"key": "a", "name": "A", "description": "A."}],
        "prerequisites": [["a", "missing"]],
        "topics": [{"key": "a", "raw_text": "A", "at": "-1d", "root": "a", "map": [["a", 0]]}],
        "evidence": [{"concept": "a", "kind": "self_report", "passed": True, "at": "-1d"}],
    }
    with pytest.raises(FixtureError, match="concept the fixture does not define"):
        check(document)


def test_the_committed_fixture_is_valid_and_its_offsets_are_in_the_past() -> None:
    fixture = history.load()
    assert fixture.version == 1
    seed = datetime(2026, 12, 16, tzinfo=UTC)
    assert all(row.at < seed for row in played_evidence(fixture, seed))


def test_a_run_without_a_demo_account_writes_nothing(stack: Stack) -> None:
    asyncio.run(_clear_demo_flag(stack))
    try:

        async def run() -> history.SeedReport | None:
            maint = MaintDatabase(stack.maint_url)
            try:
                return await history.run(
                    maint,
                    FakeEmbedder(),
                    fixture=history.load(),
                    seed_time=datetime.now(UTC),
                )
            finally:
                await maint.engine.dispose()

        assert asyncio.run(run()) is None
    finally:
        asyncio.run(_restore_demo_flag(stack))


async def _clear_demo_flag(stack: Stack) -> None:
    await _sql(stack, "UPDATE users SET is_demo = false WHERE is_demo")


async def _restore_demo_flag(stack: Stack) -> None:
    await _sql(stack, "UPDATE users SET is_demo = true WHERE email = 'demo@synapse.invalid'")


async def _sql(stack: Stack, statement: str) -> None:
    engine = create_async_engine(stack.migrate_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()
