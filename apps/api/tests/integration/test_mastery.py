"""Mastery scores on real Postgres: the stored scores are the replay of the log, the
graph version names the edges a score was made with, and a rescore replays the right learners
under the new rules, under the per-learner lock."""

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from synapse.learning import config as mastery_config
from synapse.learning import repository, rescore, service
from synapse.learning.core import mastery
from synapse.learning.service import CheckAnswer, DownstreamMistake
from synapse.platform.db import Database, MaintDatabase, UnitOfWork
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_learning import chain
from tests.integration.test_map_stream import concept_row
from tests.integration.topic_fakes import unique

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def users(api: Api, count: int = 2) -> list[User]:
    harness = Harness(api)
    return [harness.user(confirm=True) for _ in range(count)]


def run_as(stack: Stack, user: User, work: Callable[[UnitOfWork], Any]) -> Any:
    async def go() -> Any:
        database = Database(stack.app_url)
        try:
            async with database.user_tx(user.id) as uow:
                return await work(uow)
        finally:
            await database.dispose()

    return asyncio.run(go())


def stored_scores(api: Api, user: User) -> dict[UUID, int]:
    rows = api.owner(
        "SELECT concept_id, mastery FROM knowledge_states WHERE user_id = :u AND mastery <> 0",
        u=user.id,
    )
    return {row[0]: row[1] for row in rows}


def stored_labels(api: Api, user: User) -> set[str]:
    rows = api.owner(
        "SELECT DISTINCT config_version FROM knowledge_states WHERE user_id = :u", u=user.id
    )
    return {row[0] for row in rows}


async def replayed(uow: UnitOfWork, rules: mastery.Rules) -> dict[UUID, int]:
    """Replay the learner's log from empty, with the stored snapshot of each event's graph."""
    rows = await repository.events(uow.session, uow.scope.user_id)
    snapshots = {}
    for version in {row.graph_version for row in rows}:
        edges = await repository.snapshot(uow.session, version)
        assert edges is not None
        snapshots[version] = mastery.prerequisite_map(edges)
    events = [
        mastery.MasteryEvent(r.seq, r.concept_id, r.kind, r.passed, r.difficulty, r.graph_version)
        for r in rows
    ]
    return mastery.replay(events, rules, snapshots)


def record(stack: Stack, user: User, evidence: service.EvidenceInput) -> service.Recorded:
    async def go(uow: UnitOfWork) -> service.Recorded:
        return await service.record_evidence(uow, evidence, now=NOW)

    recorded: service.Recorded = run_as(stack, user, go)
    return recorded


def test_the_stored_scores_are_the_replay_of_the_log(api: Api, stack: Stack) -> None:
    a, _ = users(api)
    c = chain(api, 4)
    record(stack, a, CheckAnswer(c[1], True, "k1", NOW))
    record(stack, a, CheckAnswer(c[0], True, "k2", NOW))
    record(stack, a, DownstreamMistake(c[2], "k3", NOW))

    rules = mastery_config.current()
    expected = run_as(stack, a, lambda uow: replayed(uow, rules))
    assert stored_scores(api, a) == expected
    # c0 and c1 were passed (600000 each); the mistake on c2 halves c1 and c0 (50 %, medium).
    assert expected == {c[0]: 300_000, c[1]: 300_000}
    assert stored_labels(api, a) == {rules.version}


def test_difficulty_is_stored_with_the_event_and_used_in_the_step(api: Api, stack: Stack) -> None:
    a, _ = users(api)
    c = chain(api, 1)
    record(stack, a, CheckAnswer(c[0], True, "hard-1", NOW, difficulty="hard"))
    row = api.owner("SELECT difficulty, kind FROM evidence_events WHERE user_id = :u", u=a.id)[0]
    assert tuple(row) == ("hard", "check_answer")
    assert stored_scores(api, a) == {c[0]: 720_000}


def test_a_downstream_mistake_is_logged_as_an_event(api: Api, stack: Stack) -> None:
    a, _ = users(api)
    c = chain(api, 2)
    record(stack, a, DownstreamMistake(c[1], "dm", NOW))
    kinds = api.owner("SELECT kind, passed FROM evidence_events WHERE user_id = :u", u=a.id)
    assert [tuple(r) for r in kinds] == [("downstream_mistake", False)]


def test_a_new_graph_version_is_stored_and_old_events_still_replay(api: Api, stack: Stack) -> None:
    a, _ = users(api)
    c = chain(api, 3)
    record(stack, a, CheckAnswer(c[0], True, "before", NOW))
    before = api.owner("SELECT graph_version FROM evidence_events WHERE user_id = :u", u=a.id)
    snapshots_before = api.owner("SELECT count(*) FROM graph_snapshots")[0][0]

    # A new edge between existing concepts changes the graph, so the next event gets a new version.
    extra = concept_row(api, unique("Extra"))
    api.owner(
        "INSERT INTO edges (id, src_id, dst_id, type, created_at)"
        " VALUES (:id, :s, :d, 'prerequisite_of', now())",
        id=uuid4(),
        s=extra,
        d=c[2],
    )
    record(stack, a, CheckAnswer(c[1], True, "after", NOW))
    after = api.owner(
        "SELECT graph_version FROM evidence_events WHERE user_id = :u ORDER BY seq", u=a.id
    )
    assert before[0][0] != after[1][0]
    assert api.owner("SELECT count(*) FROM graph_snapshots")[0][0] == snapshots_before + 1

    rules = mastery_config.current()
    assert run_as(stack, a, lambda uow: replayed(uow, rules)) == stored_scores(api, a)


def test_a_rescore_replays_every_learner_under_the_new_rules(api: Api, stack: Stack) -> None:
    a, b = users(api)
    c = chain(api, 3)
    record(stack, a, CheckAnswer(c[0], True, "ra", NOW))
    record(stack, b, CheckAnswer(c[1], True, "rb", NOW))
    current = mastery_config.current()
    new = replace(
        current,
        version="2+fsrs-6.3",
        weights={**current.weights, "verification": 900_000},
    )
    maint = MaintDatabase(stack.maint_url)

    async def go() -> rescore.Outcome:
        try:
            return await rescore.request_and_run(maint, rules=new, concept_ids=None, now=NOW)
        finally:
            await maint.dispose()

    outcome = asyncio.run(go())
    assert outcome.status == "done"
    assert outcome.users_done >= 2
    assert stored_scores(api, a) == {c[0]: 900_000}
    assert stored_scores(api, b) == {c[1]: 900_000}
    assert stored_labels(api, a) == {"2+fsrs-6.3"}
    status, _, ended = tuple(
        api.owner(
            "SELECT status, users_done, ended_at IS NOT NULL FROM rescores"
            " WHERE config_version = :v",
            v=new.version,
        )[0]
    )
    assert (status, ended) == ("done", True)
    # The same version and scope again is the row already there: nothing runs.
    assert asyncio.run(_again(maint, new)) == "skipped"


async def _again(maint: MaintDatabase, rules: mastery.Rules) -> str:
    outcome = await rescore.request_and_run(maint, rules=rules, concept_ids=None, now=NOW)
    return outcome.status


def test_a_rescore_of_concepts_replays_only_learners_on_them_or_their_dependents(
    api: Api, stack: Stack
) -> None:
    on_root, on_dependent, elsewhere = users(api, 3)
    c = chain(api, 3)  # c1 needs c0, c2 needs c1
    other = chain(api, 1)
    record(stack, on_root, CheckAnswer(c[0], True, "root", NOW))
    record(stack, on_dependent, CheckAnswer(c[2], True, "dependent", NOW))
    record(stack, elsewhere, CheckAnswer(other[0], True, "other", NOW))
    current = mastery_config.current()
    new = replace(current, version="3+fsrs-6.3")
    maint = MaintDatabase(stack.maint_url)

    async def go() -> rescore.Outcome:
        try:
            return await rescore.request_and_run(
                maint, rules=new, concept_ids=frozenset([c[0]]), now=NOW
            )
        finally:
            await maint.dispose()

    outcome = asyncio.run(go())
    assert outcome.status == "done"
    assert outcome.users_done == 2  # the root's learner and the one who depends on it
    assert new.version in stored_labels(api, on_root)
    assert new.version in stored_labels(api, on_dependent)
    assert stored_labels(api, elsewhere) == {current.version}


def test_a_rescore_stops_with_a_code_when_a_graph_snapshot_is_missing(
    api: Api, stack: Stack
) -> None:
    (a,) = users(api, 1)
    c = chain(api, 2)
    record(stack, a, CheckAnswer(c[0], True, "gone", NOW))
    version = api.owner("SELECT graph_version FROM evidence_events WHERE user_id = :u", u=a.id)[0][
        0
    ]
    api.owner("DELETE FROM graph_snapshots WHERE graph_version = :v", v=version)
    new = replace(mastery_config.current(), version="4+fsrs-6.3")
    maint = MaintDatabase(stack.maint_url)

    async def go() -> rescore.Outcome:
        try:
            return await rescore.request_and_run(
                maint, rules=new, concept_ids=frozenset([c[0]]), now=NOW
            )
        finally:
            await maint.dispose()

    outcome = asyncio.run(go())
    assert (outcome.status, outcome.error_code) == ("failed", "graph_snapshot_missing")
    stored = api.owner(
        "SELECT status, error_code FROM rescores WHERE config_version = :v", v=new.version
    )
    assert tuple(stored[0]) == ("failed", "graph_snapshot_missing")
    assert stored_labels(api, a) == {mastery_config.current().version}


def test_a_failed_rescore_runs_again_once_its_snapshot_is_back(api: Api, stack: Stack) -> None:
    (a,) = users(api, 1)
    c = chain(api, 2)
    record(stack, a, CheckAnswer(c[0], True, "again", NOW))
    version = api.owner("SELECT graph_version FROM evidence_events WHERE user_id = :u", u=a.id)[0][
        0
    ]
    api.owner(
        "CREATE TABLE snapshot_backup AS SELECT * FROM graph_snapshots WHERE graph_version = :v",
        v=version,
    )
    api.owner("DELETE FROM graph_snapshots WHERE graph_version = :v", v=version)
    new = replace(mastery_config.current(), version="5+fsrs-6.3")
    maint = MaintDatabase(stack.maint_url)

    async def go() -> rescore.Outcome:
        try:
            return await rescore.request_and_run(
                maint, rules=new, concept_ids=frozenset([c[0]]), now=NOW
            )
        finally:
            await maint.dispose()

    assert asyncio.run(go()).status == "failed"
    api.owner("INSERT INTO graph_snapshots SELECT * FROM snapshot_backup")
    api.owner("DROP TABLE snapshot_backup")

    retried = asyncio.run(go())
    assert (retried.status, retried.error_code) == ("done", None)
    assert stored_scores(api, a) == {c[0]: 600_000}
    assert stored_labels(api, a) == {new.version}


def test_the_app_role_cannot_write_rescores(api: Api, stack: Stack) -> None:
    (a,) = users(api, 1)

    async def attempt(uow: UnitOfWork) -> None:
        await uow.session.execute(text("UPDATE rescores SET status = 'done'"))

    with pytest.raises(DBAPIError, match="permission denied"):
        run_as(stack, a, attempt)
