"""Rebuild the demo learner's history from the committed fixture, in one maintenance transaction.

The run clears what the demo account holds (its memory, topics, sessions and access-log rows), then
writes the fixture again: its concepts and maps in the shared graph, its topics, its evidence (each
row through `learning.record_evidence`, so states and reviews come from the same rules a learner
gets), its tutor threads with their written replies, and its sessions. Times are offsets from the
seed time, so the states the story needs hold on every run. No model is called.

The account itself is made by `identity.seed_demo_account` (the migrate role, `synapse seed-demo`).
A run with no demo account does nothing and returns None.
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final
from uuid import UUID

import structlog
import yaml
from opentelemetry import trace
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.demo_seed.core.fixture import (
    Fixture,
    FixtureError,
    PlayedEvidence,
    check,
    moment,
    played_evidence,
)
from synapse.graph import service as graph
from synapse.graph.core.dashboard import DEMO_TOUR
from synapse.identity import service as identity
from synapse.identity.tokens import hash_token
from synapse.learning import service as learning
from synapse.memory.core.registry import reset_sequence
from synapse.platform.db import (
    ContentUnitOfWork,
    MaintDatabase,
    MaintUnitOfWork,
    UnitOfWork,
)
from synapse.platform.embedder import Embedder, concept_text
from synapse.platform.ids import new_id
from synapse.tutor import service as tutor

DEFAULT_FILE: Final = Path(__file__).resolve().parents[4] / "config" / "demo-learner.yaml"
PROMPT_ID: Final = "demo-fixture"
MODEL: Final = "fixture"

log = structlog.get_logger("synapse.demo_seed")
tracer = trace.get_tracer("synapse.demo_seed")


@dataclass(frozen=True, slots=True)
class SeedReport:
    """Counts of what one run wrote. No learner text."""

    concepts: int
    topics: int
    evidence: int
    threads: int
    sessions: int


def load(path: Path = DEFAULT_FILE) -> Fixture:
    """The fixture from its YAML file. FixtureError when the file is unreadable or breaks a rule, or
    when a tour concept (see `graph.core.dashboard.DEMO_TOUR`) is missing from it."""
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise FixtureError("the demo fixture cannot be read") from error
    if not isinstance(document, dict):
        raise FixtureError("the demo fixture is a mapping of sections")
    fixture = check(document)
    names = {c.name.casefold() for c in fixture.concepts}
    for _, concept_name in DEMO_TOUR:
        if concept_name.casefold() not in names:
            raise FixtureError("the demo tour names a concept the fixture does not define")
    return fixture


async def demo_user_id(maint: MaintDatabase) -> UUID | None:
    """The demo account's id, read through the one function the maintenance role may call."""
    async with maint.system_tx() as system:
        found = await system.session.scalar(text("SELECT auth_demo_user_id()"))
    return found  # type: ignore[no-any-return]


async def run(
    maint: MaintDatabase,
    embedder: Embedder,
    *,
    fixture: Fixture,
    seed_time: datetime,
) -> SeedReport | None:
    """Rebuild the demo account's history. None when there is no demo account (nothing is written).
    One transaction: a failure leaves the previous history in place."""
    with tracer.start_as_current_span("demo_seed.run"):
        user_id = await demo_user_id(maint)
        if user_id is None:
            log.warning("demo_seed_skipped", reason="no_demo_account")
            return None
        vectors = await embedder.embed(
            [concept_text(concept.name, concept.description) for concept in fixture.concepts]
        )
        async with maint.maint_tx(user_id) as uow:
            report = await _write(uow, fixture, vectors, seed_time)
    log.info(
        "demo_seeded",
        concepts=report.concepts,
        topics=report.topics,
        evidence=report.evidence,
        threads=report.threads,
        sessions=report.sessions,
    )
    return report


async def _write(
    uow: MaintUnitOfWork,
    fixture: Fixture,
    vectors: list[list[float]],
    seed_time: datetime,
) -> SeedReport:
    session = uow.session
    user_id = uow.scope.user_id
    # One run at a time for this account: a second run waits here and then rebuilds from the first
    # one's committed history. The share lock that the learner's writes take would let two runs
    # interleave their deletes and inserts.
    await session.execute(
        text("SELECT id FROM users WHERE id = :user_id FOR UPDATE"), {"user_id": user_id}
    )
    await _clear(session, user_id)
    content = ContentUnitOfWork(session=session)
    learner = UnitOfWork(session=session, scope=uow.scope)
    # Concepts: the shared graph, by name. Then their prerequisites.
    ids: dict[str, UUID] = {}
    for concept, vector in zip(fixture.concepts, vectors, strict=True):
        ids[concept.key] = await graph.seed_concept(
            content,
            concept_id=new_id(),
            name=concept.name,
            description=concept.description,
            vector=vector,
            now=seed_time,
        )
    for prerequisite, needs in fixture.prerequisites:
        await graph.add_edge(
            content,
            src=ids[prerequisite],
            dst=ids[needs],
            edge_type="prerequisite_of",
            now=seed_time,
        )
    # Topics: each with its stored map, which is kept when the concept already has one.
    for topic in fixture.topics:
        when = moment(seed_time, topic.at)
        on_map = {concept for concept, _ in topic.map}
        await graph.seed_base_map(
            content,
            root_id=ids[topic.root],
            nodes=[(ids[concept], depth) for concept, depth in topic.map],
            edges=[
                (ids[prerequisite], ids[needs])
                for prerequisite, needs in fixture.prerequisites
                if prerequisite in on_map and needs in on_map
            ],
            now=when,
        )
        await graph.seed_topic(
            learner,
            topic_id=new_id(),
            concept_id=ids[topic.root],
            raw_text=topic.raw_text,
            now=when,
        )
    # Evidence, oldest first, through the learning service: states, scores and reviews follow.
    played = played_evidence(fixture, seed_time)
    for row in played:
        await learning.record_evidence(uow, _evidence(row, ids), now=row.at)
    # Tutor threads, oldest first, so a relate callout points back to a reply already written.
    replies: dict[str, UUID] = {}
    for thread in sorted(fixture.threads, key=lambda t: moment(seed_time, t.at)):
        relate = None
        if thread.relate is not None:
            relate = (ids[thread.relate.concept], replies[thread.relate.thread])
        replies[thread.key] = await tutor.store_agent_exchange(
            learner,
            ids[thread.concept],
            question=thread.question,
            reply=thread.reply,
            question_id=None,
            prompt_id=PROMPT_ID,
            model=MODEL,
            now=moment(seed_time, thread.at),
            relate=relate,
        )
    # Sessions and their sign-ins: fixture rows only, never a visitor's.
    await identity.seed_sessions(
        learner,
        [
            identity.SeededSession(
                digest=hash_token(f"demo-seed-session:{user_id}:{row.label}"),
                user_agent=row.user_agent,
                country=row.country,
                at=moment(seed_time, row.at),
            )
            for row in fixture.sessions
        ],
    )
    return SeedReport(
        concepts=len(ids),
        topics=len(fixture.topics),
        evidence=len(played),
        threads=len(fixture.threads),
        sessions=len(fixture.sessions),
    )


def _evidence(row: PlayedEvidence, ids: dict[str, UUID]) -> learning.EvidenceInput:
    concept_id = ids[row.concept]
    key = f"demo-seed:{row.index}"
    if row.kind == "check_answer":
        return learning.CheckAnswer(
            concept_id=concept_id,
            passed=row.passed,
            idempotency_key=key,
            occurred_at=row.at,
            difficulty=row.difficulty,
            level=row.level,
        )
    if row.kind == "explain_back":
        return learning.ExplainBack(
            concept_id=concept_id,
            passed=row.passed,
            idempotency_key=key,
            occurred_at=row.at,
            difficulty=row.difficulty,
        )
    if row.kind == "review":
        return learning.Review(
            concept_id=concept_id,
            passed=row.passed,
            idempotency_key=key,
            occurred_at=row.at,
            difficulty=row.difficulty,
        )
    return learning.SelfReport(
        concept_id=concept_id,
        passed=row.passed,
        idempotency_key=key,
        occurred_at=row.at,
        difficulty=row.difficulty,
    )


async def _clear(session: AsyncSession, user_id: UUID) -> None:
    """Empty what the demo account holds, in the order the registry deletes it, then its topics,
    sessions and sign-in entries. The concepts and maps it points at are shared and stay."""
    params = {"user_id": user_id}
    for entry in reset_sequence():
        await session.execute(
            text(f"DELETE FROM {entry.table} WHERE {entry.owner_column} = :user_id"),  # noqa: S608
            params,
        )
    await session.execute(text("DELETE FROM user_topics WHERE user_id = :user_id"), params)
    await session.execute(text("DELETE FROM sessions WHERE user_id = :user_id"), params)
    await session.execute(text("DELETE FROM audit_events WHERE actor_user_id = :user_id"), params)
