"""Evidence and concept states on real Postgres: one writer, replayable, per user, and the
personal map it feeds through the map stream."""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from functools import partial
from itertools import pairwise
from typing import Any, TypeVar
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from synapse.graph.core.dedup import name_key
from synapse.learning import config as mastery_config
from synapse.learning import repository, service
from synapse.learning.core import book as replay
from synapse.learning.core import knowledge
from synapse.learning.core import mastery as scoring
from synapse.learning.core.knowledge import EffectiveState
from synapse.learning.service import CheckAnswer, ProbeAnswer
from synapse.platform.db import Database, UnitOfWork
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_map_stream import (
    FakeCelery,
    base_map,
    concept_row,
    events,
    new_topic,
    sse,
)
from tests.integration.topic_fakes import unique

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
T = TypeVar("T")


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def celery(api: Api) -> FakeCelery:
    fake = FakeCelery()
    api.client.app.state.celery = fake  # type: ignore[attr-defined]
    return fake


def two_users(api: Api) -> tuple[User, User]:
    harness = Harness(api)
    return harness.user(confirm=True), harness.user(confirm=True)


def chain(api: Api, length: int = 4) -> list[UUID]:
    """c0 <- c1 <- ... : each concept is a prerequisite of the next (c0 is the first to learn)."""
    ids = [concept_row(api, unique(f"Chain {i}")) for i in range(length)]
    for src, dst in pairwise(ids):
        api.owner(
            "INSERT INTO edges (id, src_id, dst_id, type, created_at)"
            " VALUES (:id, :s, :d, 'prerequisite_of', now())",
            id=uuid4(),
            s=src,
            d=dst,
        )
    return ids


class Db:
    """Runs one coroutine per call on its own event loop with its own connections."""

    def __init__(self, url: str) -> None:
        self.url = url

    def run(self, user: User, work: Callable[[UnitOfWork], Awaitable[T]]) -> T:
        async def go() -> T:
            database = Database(self.url)
            try:
                async with database.user_tx(user.id) as uow:
                    result: T = await work(uow)
                    return result
            finally:
                await database.dispose()

        return asyncio.run(go())


def record(
    database: Db,
    user: User,
    concept: UUID,
    key: str,
    *,
    passed: bool = True,
    level: str | None = None,
    at: datetime = NOW,
) -> service.Recorded:
    return database.run(
        user,
        lambda uow: service.record_evidence(
            uow, CheckAnswer(concept, passed, key, at, level=level), now=at
        ),
    )


def states(database: Db, user: User, ids: list[UUID]) -> dict[UUID, EffectiveState]:
    return database.run(user, lambda uow: service.states_for(uow, ids, now=NOW))


@pytest.fixture
def database(stack: Stack) -> Db:
    return Db(stack.app_url)


def test_a_pass_moves_mastery_and_two_applied_passes_make_a_concept_learned(
    api: Api, database: Db
) -> None:
    a, _ = two_users(api)
    c = chain(api)
    recorded = record(database, a, c[2], "k1", level="apply")
    assert (recorded.seq, recorded.duplicate) == (1, False)
    # One checked pass is a medium step (0.6 of the way): applied, but not yet mastered.
    assert states(database, a, c)[c[2]] == "learning"
    record(database, a, c[2], "k2", level="apply")  # 0.6 + 0.4 x 0.6 = 0.84
    assert states(database, a, c)[c[2]] == "learned"
    # A pass proves nothing about the prerequisites: only a probe credits them.
    assert {states(database, a, c)[x] for x in c[:2]} == {"unknown"}


def test_a_failed_answer_changes_no_state_but_is_logged(api: Api, database: Db) -> None:
    a, _ = two_users(api)
    c = chain(api, 2)
    record(database, a, c[1], "k1", passed=False)
    assert set(states(database, a, c).values()) == {"unknown"}
    assert api.owner("SELECT count(*) FROM evidence_events WHERE user_id = :u", u=a.id)[0][0] == 1


def test_the_same_key_adds_nothing_and_returns_the_first_seq(api: Api, database: Db) -> None:
    a, _ = two_users(api)
    c = chain(api, 2)
    first = record(database, a, c[0], "same")
    again = record(database, a, c[1], "same")  # a retry, even with other content
    assert (first.seq, again.seq, again.duplicate) == (1, 1, True)
    assert api.owner("SELECT count(*) FROM evidence_events WHERE user_id = :u", u=a.id)[0][0] == 1


def test_the_app_role_cannot_change_or_delete_an_event(api: Api, database: Db) -> None:
    a, _ = two_users(api)
    record(database, a, chain(api, 2)[0], "k1")

    async def attempt(sql: str, uow: UnitOfWork) -> None:
        await uow.session.execute(text(sql))

    for sql in ("UPDATE evidence_events SET passed = false", "DELETE FROM evidence_events"):
        with pytest.raises(DBAPIError, match="permission denied"):
            database.run(a, partial(attempt, sql))
    assert api.owner("SELECT count(*) FROM evidence_events WHERE user_id = :u", u=a.id)[0][0] == 1


def test_parallel_writers_get_distinct_consecutive_seqs(api: Api, stack: Stack) -> None:
    a, _ = two_users(api)
    c = chain(api, 6)

    async def run() -> list[int]:
        db = Database(stack.app_url, pool_size=8)
        try:

            async def one(i: int) -> int:
                async with db.user_tx(a.id) as uow:
                    result = await service.record_evidence(
                        uow, ProbeAnswer(c[i], True, f"p{i}", NOW), now=NOW
                    )
                    return result.seq

            return sorted(await asyncio.gather(*(one(i) for i in range(6))))
        finally:
            await db.dispose()

    assert asyncio.run(run()) == [1, 2, 3, 4, 5, 6]


def test_replaying_the_events_gives_the_stored_states(api: Api, database: Db) -> None:
    """A rebuild from the log gives the states that the live writes stored."""
    a, _ = two_users(api)
    c = chain(api, 6)
    for i, concept in enumerate([c[1], c[4], c[2], c[0], c[4]]):
        record(database, a, concept, f"k{i}", passed=i != 2, level="apply")

    async def read(uow: UnitOfWork) -> dict[UUID, EffectiveState]:
        rows = await repository.events(uow.session, a.id)
        events_ = [
            knowledge.Evidence(
                r.seq,
                r.concept_id,
                r.kind,
                r.passed,
                r.difficulty,
                r.graph_version,
                r.question_id,
                r.level,
                r.sure,
                r.key_point_ids,
            )
            for r in rows
        ]
        snapshots = {}
        for version in {e.graph_version for e in events_}:
            edges = await repository.snapshot(uow.session, version)
            assert edges is not None
            snapshots[version] = scoring.prerequisite_map(edges)
        book, _ = replay.rebuild(events_, mastery_config.current(), snapshots)
        return {
            concept: knowledge.effective_state(
                book.concepts.get(concept, knowledge.KnowledgeState()), NOW
            )
            for concept in c
        }

    replayed: dict[UUID, EffectiveState] = database.run(a, read)
    assert replayed == states(database, a, c)
    assert replayed[c[4]] == "learned"  # two applied passes on c4 (one failed in between)
    assert replayed[c[2]] == "unknown"  # its one answer failed


def test_events_store_the_versions_they_were_scored_under(api: Api, database: Db) -> None:
    a, _ = two_users(api)
    record(database, a, chain(api, 2)[0], "k1")
    row = api.owner(
        "SELECT config_version, graph_version FROM evidence_events WHERE user_id = :u", u=a.id
    )[0]
    assert row[0] == mastery_config.current().version
    stored = api.owner("SELECT count(*) FROM graph_snapshots WHERE graph_version = :v", v=row[1])
    assert stored[0][0] == 1  # the graph version names a stored snapshot of the edges


def test_one_users_evidence_never_shows_in_another_users_states(api: Api, database: Db) -> None:
    a, b = two_users(api)
    c = chain(api, 3)
    record(database, a, c[2], "k1")
    assert set(states(database, b, c).values()) == {"unknown"}
    assert api.owner("SELECT count(*) FROM evidence_events WHERE user_id = :u", u=b.id)[0][0] == 0


def personal_view(body: str) -> tuple[dict[str, Any], dict[str, Any]]:
    got = {e["event"]: e["data"] for e in events(body)}
    return got["map.states"], got["map.path"]


def test_the_stream_hides_known_concepts_and_sends_the_path(
    api: Api, database: Db, celery: FakeCelery
) -> None:
    a, b = two_users(api)
    name, prereq = unique("Personal root"), unique("Personal prerequisite")
    root = concept_row(api, name)
    base_map(api, root, name, prereq)
    topic_a = new_topic(api, a, name)
    topic_b = new_topic(api, b, name)

    states_a, path_a = personal_view(sse(api, a, topic_a["topic_id"])[0])
    assert path_a["order"] == [name_key(prereq)]
    assert {n["ref"]: (n["state"], n["visible"]) for n in states_a["nodes"]} == {
        name_key(name): ("unknown", True),
        name_key(prereq): ("unknown", True),
    }
    assert states_a["known_hidden"] == 0

    prereq_id = api.owner("SELECT id FROM concepts WHERE name = :n", n=prereq)[0][0]
    # Recorded now: the stream judges Fading against the current time, and a card made at NOW would
    # have faded by today.
    now = datetime.now(UTC)
    record(database, a, prereq_id, "pass-prereq-1", level="apply", at=now)
    record(database, a, prereq_id, "pass-prereq-2", level="apply", at=now)  # Learned: mastery 0.84

    states_a, path_a = personal_view(sse(api, a, topic_a["topic_id"])[0])
    assert path_a["order"] == []  # "Everything known"
    assert {n["ref"]: (n["state"], n["visible"]) for n in states_a["nodes"]} == {
        name_key(name): ("unknown", True),
        name_key(prereq): ("learned", False),
    }
    assert states_a["known_hidden"] == 1

    root_id = api.owner("SELECT id FROM concepts WHERE name = :n", n=name)[0][0]
    ids = {n["ref"]: n["concept_id"] for n in states_a["nodes"]}  # each ref carries its concept
    assert ids == {name_key(name): str(root_id), name_key(prereq): str(prereq_id)}

    states_b, path_b = personal_view(sse(api, b, topic_b["topic_id"])[0])  # B is untouched
    assert path_b["order"] == [name_key(prereq)]
    assert states_b["known_hidden"] == 0


def test_the_calibrated_depth_cuts_the_view(api: Api, celery: FakeCelery) -> None:
    a, _ = two_users(api)
    name, prereq, deeper = unique("Depth root"), unique("Depth one"), unique("Depth two")
    root = concept_row(api, name)
    map_id = base_map(api, root, name, prereq)
    deep = concept_row(api, deeper)
    api.owner(
        "INSERT INTO base_map_nodes (base_map_id, concept_id, depth, position)"
        " VALUES (:m, :c, 2, 2)",
        m=map_id,
        c=deep,
    )
    api.owner(
        "INSERT INTO edges (id, src_id, dst_id, type, created_at)"
        " SELECT :id, :s, c.id, 'prerequisite_of', now() FROM concepts c WHERE c.name = :n",
        id=uuid4(),
        s=deep,
        n=prereq,
    )
    topic = new_topic(api, a, name)

    shown, path = personal_view(sse(api, a, topic["topic_id"])[0])  # not calibrated: depth 2
    assert path["order"] == [name_key(deeper), name_key(prereq)]

    api.owner(
        "UPDATE user_topics SET calibration = '{}'::jsonb, shown_depth = 1 WHERE id = :t",
        t=UUID(topic["topic_id"]),
    )
    shown, path = personal_view(sse(api, a, topic["topic_id"])[0])
    assert path["order"] == [name_key(prereq)]
    assert {n["ref"]: n["visible"] for n in shown["nodes"]}[name_key(deeper)] is False
