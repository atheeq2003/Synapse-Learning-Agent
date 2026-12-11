"""The shared concept graph on a real Postgres: schema, roles, dedup and the cycle check."""

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from structlog.testing import capture_logs

from synapse.graph import repository, service
from synapse.graph.core.dedup import SIMILARITY_THRESHOLD
from synapse.platform.db import ContentDatabase, Database
from synapse.platform.embedder import EMBEDDING_DIM
from synapse.platform.ids import new_id
from synapse.platform.llm.adapters.base import Completion, LlmRequest
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.errors import LlmProviderError
from synapse.platform.llm.prompts import DEFAULT_ROOT
from tests.integration.conftest import Stack, run_sql
from tests.llm import FakeRecorder, gateway

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
SHARED_TABLES = ("concepts", "concept_aliases", "edges", "base_maps", "base_map_nodes")


def unit(axis: int, tilt: float = 0.0) -> list[float]:
    """A vector along one axis, tilted toward axis+1 so near neighbours are controllable."""
    vector = [0.0] * EMBEDDING_DIM
    vector[axis] = 1.0
    vector[axis + 1] = tilt
    return vector


class CountingAdapter(FixtureAdapter):
    """A fixture adapter that counts the model calls it receives."""

    calls = 0

    async def complete(self, request: LlmRequest) -> Completion:
        self.calls += 1
        return await super().complete(request)


class FakeEmbedder:
    """Vectors chosen per concept name, so which names are neighbours is part of the test."""

    model = "fake"
    dim = EMBEDDING_DIM

    def __init__(self, vectors: dict[str, list[float]]) -> None:
        self.vectors = vectors

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.vectors[t.split(":")[0].strip().lower()] for t in texts]


@pytest.fixture
async def content(stack: Stack) -> AsyncIterator[ContentDatabase]:
    # Other tests leave learner rows that point at these tables, so the wipe cascades to them.
    tables = ("map_builds", *SHARED_TABLES)
    await run_sql(stack.migrate_url, f"TRUNCATE {', '.join(tables)} CASCADE")
    database = ContentDatabase(stack.content_url)
    yield database
    await database.dispose()


def writer(
    content: ContentDatabase, embedder: FakeEmbedder, *, same: bool
) -> service.ConceptWriter:
    adapter = FixtureAdapter({"concept_match@v1": json.dumps({"same_idea": same})})
    llm = gateway(DEFAULT_ROOT, FakeRecorder(), adapter)
    return service.ConceptWriter(content, embedder, llm, lambda: NOW)


async def count(content: ContentDatabase, table: str) -> int:
    async with content.content_tx() as uow:
        statement = text(f"SELECT count(*) FROM {table}")  # noqa: S608 - names are fixed here
        return int(await uow.session.scalar(statement) or 0)


# --- schema --------------------------------------------------------------------------------


async def test_shared_tables_have_no_user_columns_and_the_vector_index(
    stack: Stack, content: ContentDatabase
) -> None:
    async with content.content_tx() as uow:
        columns = (
            await uow.session.execute(
                text(
                    "SELECT table_name, column_name FROM information_schema.columns"
                    " WHERE table_schema = 'public' AND table_name = ANY(:tables)"
                ),
                {"tables": list(SHARED_TABLES)},
            )
        ).all()
        index = await uow.session.scalar(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'concepts_embedding_hnsw'")
        )
        kind = await uow.session.scalar(
            text(
                "SELECT format_type(atttypid, atttypmod) FROM pg_attribute"
                " WHERE attrelid = 'concepts'::regclass AND attname = 'embedding'"
            )
        )
    assert {t for t, _ in columns} == set(SHARED_TABLES)
    assert not [c for _, c in columns if "user" in c]
    assert kind == "vector(384)"
    assert index is not None and "hnsw" in index and "vector_cosine_ops" in index


async def test_edge_types_are_closed_and_self_loops_refused(content: ContentDatabase) -> None:
    now = NOW
    a, b = new_id(), new_id()
    async with content.content_tx() as uow:
        for concept_id, name in ((a, "a"), (b, "b")):
            await repository.insert_concept(
                uow.session,
                concept_id=concept_id,
                name=name,
                description="",
                vector=unit(0),
                prompt_id=None,
                model=None,
                now=now,
            )
    for src, dst, kind in ((a, b, "likes"), (a, a, "similar_to")):
        with pytest.raises(DBAPIError):
            async with content.content_tx() as uow:
                await uow.session.execute(
                    text("INSERT INTO edges VALUES (:id, :s, :d, :t, now())"),
                    {"id": new_id(), "s": src, "d": dst, "t": kind},
                )


# --- roles ---------------------------------------------------------------------------------


async def test_the_app_role_reads_shared_tables_but_cannot_write_them(
    stack: Stack, content: ContentDatabase
) -> None:
    database = Database(stack.app_url)
    try:
        async with database.user_tx(uuid4()) as uow:
            await uow.session.execute(text("SELECT count(*) FROM concepts"))
        with pytest.raises(DBAPIError, match="permission denied"):
            async with database.user_tx(uuid4()) as uow:
                await uow.session.execute(text("DELETE FROM edges"))
        with pytest.raises(DBAPIError, match="permission denied"):
            async with database.user_tx(uuid4()) as uow:
                await uow.session.execute(
                    text("INSERT INTO base_maps VALUES (:i, :i, 'p', 'm', now(), 'policy-1')"),
                    {"i": uuid4()},
                )
    finally:
        await database.dispose()


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM users",
        "SELECT * FROM budget_accounts",
        "SELECT * FROM audit_events",
        "UPDATE instance_settings SET breaker_limit_musd = 1",
        "CREATE TABLE intruder (id int)",
        "DELETE FROM concepts",
        "UPDATE edges SET type = 'part_of'",
        "UPDATE concepts SET name = 'renamed'",
        "DELETE FROM base_map_nodes",
    ],
)
async def test_the_content_role_can_write_only_the_shared_tables(
    content: ContentDatabase, statement: str
) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with content.content_tx() as uow:
            await uow.session.execute(text(statement))


# --- dedup ---------------------------------------------------------------------------------


async def test_a_new_name_far_from_everything_is_a_new_concept_with_no_llm_call(
    content: ContentDatabase,
) -> None:
    embedder = FakeEmbedder({"backpropagation": unit(0), "sourdough": unit(10)})
    calls = CountingAdapter({"concept_match@v1": json.dumps({"same_idea": True})})
    llm = gateway(DEFAULT_ROOT, FakeRecorder(), calls)
    concepts = service.ConceptWriter(content, embedder, llm, lambda: NOW)
    first = await concepts.ensure_concept("Backpropagation", "how networks learn")
    second = await concepts.ensure_concept("Sourdough", "bread")
    assert (first.how, second.how) == ("created", "created")
    assert first.id != second.id
    assert await count(content, "concepts") == 2
    assert calls.calls == 0


async def test_a_confirmed_synonym_reuses_the_concept_and_writes_an_alias(
    content: ContentDatabase,
) -> None:
    embedder = FakeEmbedder({"backpropagation": unit(0), "backprop": unit(0, tilt=0.2)})
    concepts = writer(content, embedder, same=True)
    original = await concepts.ensure_concept("Backpropagation", "how networks learn")
    merged = await concepts.ensure_concept("backprop", "how networks learn")
    assert merged.how == "merged"
    assert merged.id == original.id
    assert await count(content, "concepts") == 1
    assert await count(content, "concept_aliases") == 1
    # The second name now resolves without another model call, and so does its case variant.
    again = await concepts.ensure_concept("  BACKPROP ", "")
    assert (again.how, again.id) == ("existing", original.id)


async def test_a_near_neighbour_the_model_calls_different_stays_separate(
    content: ContentDatabase,
) -> None:
    embedder = FakeEmbedder({"gradient": unit(0), "gradient descent": unit(0, tilt=0.2)})
    concepts = writer(content, embedder, same=False)
    first = await concepts.ensure_concept("Gradient", "")
    second = await concepts.ensure_concept("Gradient descent", "")
    assert second.how == "created"
    assert first.id != second.id
    assert await count(content, "concept_aliases") == 0


async def test_unusable_model_output_never_merges(content: ContentDatabase) -> None:
    embedder = FakeEmbedder({"backpropagation": unit(0), "backprop": unit(0, tilt=0.2)})
    adapter = FixtureAdapter({"concept_match@v1": "not json"})
    llm = gateway(DEFAULT_ROOT, FakeRecorder(), adapter)
    concepts = service.ConceptWriter(content, embedder, llm, lambda: NOW)
    await concepts.ensure_concept("Backpropagation", "")
    second = await concepts.ensure_concept("Backprop", "")
    assert second.how == "created"


async def test_a_failed_match_call_moves_on_to_the_next_candidate(
    content: ContentDatabase,
) -> None:
    class FailsOnce(CountingAdapter):
        armed = False

        async def complete(self, request: LlmRequest) -> Completion:
            if self.armed:
                self.armed = False
                raise LlmProviderError("unavailable")
            return await super().complete(request)

    embedder = FakeEmbedder(
        {"gradient": unit(0), "gradient descent": unit(0, tilt=0.1), "sgd": unit(0, tilt=0.2)}
    )
    adapter = FailsOnce({"concept_match@v1": json.dumps({"same_idea": True})})
    concepts = service.ConceptWriter(
        content, embedder, gateway(DEFAULT_ROOT, FakeRecorder(), adapter), lambda: NOW
    )
    separate = writer(content, embedder, same=False)  # the two stored concepts stay distinct
    await separate.ensure_concept("Gradient", "")
    await separate.ensure_concept("Gradient descent", "")
    adapter.armed = True  # the first of SGD's two candidates fails, the second answers
    with capture_logs() as logs:
        merged = await concepts.ensure_concept("SGD", "")
    assert merged.how == "merged"
    assert [e["event"] for e in logs].count("concept_match_failed") == 1


async def test_the_threshold_decides_who_is_asked(content: ContentDatabase) -> None:
    assert 0 < SIMILARITY_THRESHOLD < 1
    far = unit(0, tilt=5.0)  # cosine with unit(0) is about 0.196, well below the threshold
    embedder = FakeEmbedder({"one": unit(0), "two": far})
    concepts = writer(content, embedder, same=True)
    await concepts.ensure_concept("One", "")
    assert (await concepts.ensure_concept("Two", "")).how == "created"


async def test_two_writers_adding_one_name_leave_one_concept(content: ContentDatabase) -> None:
    embedder = FakeEmbedder({"backpropagation": unit(0)})
    concepts = writer(content, embedder, same=True)
    results = await asyncio.gather(
        *(concepts.ensure_concept("Backpropagation", "") for _ in range(4))
    )
    assert len({r.id for r in results}) == 1
    assert await count(content, "concepts") == 1


# --- edges ---------------------------------------------------------------------------------


async def make_concepts(content: ContentDatabase, *names: str) -> list[UUID]:
    embedder = FakeEmbedder({n.lower(): unit(i * 3) for i, n in enumerate(names)})
    concepts = writer(content, embedder, same=False)
    return [(await concepts.ensure_concept(n, "")).id for n in names]


async def put(content: ContentDatabase, src: UUID, dst: UUID, kind: str = "prerequisite_of") -> str:
    async with content.content_tx() as uow:
        return await service.add_edge(uow, src=src, dst=dst, edge_type=kind, now=NOW)  # type: ignore[arg-type]


async def test_an_edge_that_closes_a_loop_is_dropped_and_logged(content: ContentDatabase) -> None:
    a, b, c = await make_concepts(content, "A", "B", "C")
    assert await put(content, a, b) == "added"
    assert await put(content, b, c) == "added"
    with capture_logs() as logs:
        assert await put(content, c, a) == "dropped_cycle"
        assert await put(content, a, a) == "dropped_self"
    dropped = [e for e in logs if e["event"] == "edge_dropped"]
    assert [(e["reason"], e["src_id"], e["dst_id"]) for e in dropped] == [
        ("cycle", str(c), str(a)),
        ("self", str(a), str(a)),
    ]
    assert await put(content, a, b) == "duplicate"
    assert await count(content, "edges") == 2


async def test_only_prerequisite_edges_are_cycle_checked(content: ContentDatabase) -> None:
    a, b = await make_concepts(content, "A", "B")
    assert await put(content, a, b, "similar_to") == "added"
    assert await put(content, b, a, "similar_to") == "added"


async def test_edges_follow_aliases_to_the_surviving_concept(content: ContentDatabase) -> None:
    embedder = FakeEmbedder(
        {"backpropagation": unit(0), "backprop": unit(0, tilt=0.2), "calculus": unit(30)}
    )
    concepts = writer(content, embedder, same=True)
    main = await concepts.ensure_concept("Backpropagation", "")
    alias = await concepts.ensure_concept("backprop", "")
    calculus = await concepts.ensure_concept("Calculus", "")
    async with content.content_tx() as uow:
        assert await service.resolve_concept(uow.session, alias.id) == main.id
    assert await put(content, calculus.id, main.id) == "added"
    assert await put(content, main.id, calculus.id) == "dropped_cycle"
