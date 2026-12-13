"""Each operator command, run through `synapse.cli.main.main` against the real schema, writes its
audit entry with the operator as actor, and changes what it says it changes.

Seeding goes in as the schema owner (the migrate URL), which bypasses row-level security, so each
test can build exactly the graph it needs. The commands themselves run as their own roles.
"""

import asyncio
from collections.abc import Coroutine
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.cli.main import _record_bootstrap, main
from synapse.graph.core.dedup import name_key
from synapse.platform.embedder import EMBEDDING_DIM
from tests.integration.conftest import Stack

pytestmark = pytest.mark.integration

UNIT_VECTOR = "[" + ",".join(["1"] + ["0"] * (EMBEDDING_DIM - 1)) + "]"
PASSWORD_HASH = "$argon2id$v=19$m=19456,t=2,p=1$c2FsdHNhbHRzYWx0$aGFzaGhhc2hoYXNoaGFzaGhhc2g"


async def execute(url: str, sql: str, params: dict[str, Any] | None = None) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(sql), params or {})
    finally:
        await engine.dispose()


async def scalar(url: str, sql: str, params: dict[str, Any] | None = None) -> Any:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return (await connection.execute(text(sql), params or {})).scalar_one()
    finally:
        await engine.dispose()


def run_sync(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


def operator_entries(stack: Stack, event: str) -> int:
    count = run_sync(
        scalar(
            stack.admin_url,
            "SELECT count(*) FROM audit_events WHERE event_type = :event "
            "AND actor_kind = 'operator' AND actor_user_id IS NULL",
            {"event": event},
        )
    )
    return int(count)


def make_concept(stack: Stack, label: str) -> UUID:
    concept = uuid4()
    run_sync(
        execute(
            stack.migrate_url,
            "INSERT INTO concepts (id, name, description, embedding, created_at) "
            "VALUES (:id, :name, 'Seeded for a test', CAST(:v AS vector), now())",
            {"id": concept, "name": f"{label} {concept.hex[:10]}", "v": UNIT_VECTOR},
        )
    )
    return concept


def make_user(stack: Stack) -> UUID:
    user = uuid4()
    run_sync(
        execute(
            stack.migrate_url,
            "INSERT INTO users (id, email, password_hash) VALUES (:id, :email, :hash)",
            {"id": user, "email": f"op-{user.hex[:10]}@example.com", "hash": PASSWORD_HASH},
        )
    )
    return user


def add_edge(stack: Stack, src: UUID, dst: UUID, kind: str = "prerequisite_of") -> None:
    run_sync(
        execute(
            stack.migrate_url,
            "INSERT INTO edges (id, src_id, dst_id, type, created_at) "
            "VALUES (:id, :src, :dst, :type, now())",
            {"id": uuid4(), "src": src, "dst": dst, "type": kind},
        )
    )


def add_thread(stack: Stack, user: UUID, concept: UUID) -> None:
    run_sync(
        execute(
            stack.migrate_url,
            "INSERT INTO tutor_threads (id, user_id, concept_id, created_at, updated_at) "
            "VALUES (:id, :user, :concept, now(), now())",
            {"id": uuid4(), "user": user, "concept": concept},
        )
    )


def test_basemap_rebuild_drops_the_map_keeps_concepts_in_use_and_is_audited(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.env(monkeypatch)
    topic = make_concept(stack, "Topic")
    loose = make_concept(stack, "Loose")
    in_use = make_concept(stack, "In use")
    learner = make_user(stack)
    map_id = uuid4()
    run_sync(
        execute(
            stack.migrate_url,
            "INSERT INTO base_maps (id, root_concept_id, prompt_id, model, policy_version, "
            "created_at) VALUES (:id, :root, 'map.v1', 'test-model', 'policy.v1', now())",
            {"id": map_id, "root": topic},
        )
    )
    for position, (concept, depth) in enumerate([(topic, 0), (loose, 1), (in_use, 1)]):
        run_sync(
            execute(
                stack.migrate_url,
                "INSERT INTO base_map_nodes (base_map_id, concept_id, depth, position) "
                "VALUES (:map, :concept, :depth, :position)",
                {"map": map_id, "concept": concept, "depth": depth, "position": position},
            )
        )
    add_edge(stack, loose, topic)
    run_sync(
        execute(
            stack.migrate_url,
            "INSERT INTO knowledge_states (user_id, concept_id, mastery, config_version, "
            "updated_seq, updated_at) VALUES (:user, :concept, 900, 1, 1, now())",
            {"user": learner, "concept": in_use},
        )
    )
    before = operator_entries(stack, "basemap_rebuilt")

    assert main(["basemap", "rebuild", "--topic", str(topic)]) == 0

    out = capsys.readouterr().out
    assert "1 concept(s) removed, 1 kept" in out
    assert operator_entries(stack, "basemap_rebuilt") == before + 1
    assert (
        run_sync(
            scalar(stack.admin_url, "SELECT count(*) FROM base_maps WHERE id = :id", {"id": map_id})
        )
        == 0
    )
    assert (
        run_sync(
            scalar(stack.admin_url, "SELECT count(*) FROM concepts WHERE id = :id", {"id": loose})
        )
        == 0
    )
    assert (
        run_sync(
            scalar(stack.admin_url, "SELECT count(*) FROM concepts WHERE id = :id", {"id": in_use})
        )
        == 1
    )
    assert (
        run_sync(
            scalar(stack.admin_url, "SELECT count(*) FROM concepts WHERE id = :id", {"id": topic})
        )
        == 1
    )


def test_basemap_rebuild_with_no_cached_map_says_so_and_is_still_audited(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.env(monkeypatch)
    topic = make_concept(stack, "No map yet")
    before = operator_entries(stack, "basemap_rebuilt")

    assert main(["basemap", "rebuild", "--topic", str(topic)]) == 0

    assert "nothing to drop" in capsys.readouterr().out
    assert operator_entries(stack, "basemap_rebuilt") == before + 1


def test_basemap_rebuild_refuses_a_map_a_learner_has_extended_and_changes_nothing(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.env(monkeypatch)
    topic = make_concept(stack, "Extended topic")
    learner = make_user(stack)
    map_id = uuid4()
    run_sync(
        execute(
            stack.migrate_url,
            "INSERT INTO base_maps (id, root_concept_id, prompt_id, model, policy_version, "
            "created_at) VALUES (:id, :root, 'map.v1', 'test-model', 'policy.v1', now())",
            {"id": map_id, "root": topic},
        )
    )
    # The learner's extension is row-level secured: the maintenance role cannot see it, so the
    # command must refuse rather than fail on the foreign key.
    run_sync(
        execute(
            stack.migrate_url,
            "INSERT INTO map_extensions (id, user_id, base_map_id, parent_concept_id, depth, "
            "status, lease_until, error_code, created_at, ended_at) VALUES (:id, :user, :map, "
            ":parent, 1, 'failed', now(), 'generation_failed', now(), now())",
            {"id": uuid4(), "user": learner, "map": map_id, "parent": topic},
        )
    )
    before = operator_entries(stack, "basemap_rebuilt")

    assert main(["basemap", "rebuild", "--topic", str(topic)]) == 1

    assert "learner extensions" in capsys.readouterr().err
    assert (
        run_sync(
            scalar(stack.admin_url, "SELECT count(*) FROM base_maps WHERE id = :id", {"id": map_id})
        )
        == 1
    )
    assert operator_entries(stack, "basemap_rebuilt") == before


def test_concepts_merge_keeps_both_users_threads_rescores_and_is_audited(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.env(monkeypatch)
    old = make_concept(stack, "Old form")
    new = make_concept(stack, "New form")
    middle = make_concept(stack, "Between")
    first, second = make_user(stack), make_user(stack)
    for user in (first, second):
        add_thread(stack, user, old)
        add_thread(stack, user, new)
    # old is a prerequisite of middle, and middle a prerequisite of new: once old becomes new,
    # the two edges close a loop, so the merge keeps one of them and drops the other.
    add_edge(stack, old, middle)
    add_edge(stack, middle, new)
    old_name = run_sync(
        scalar(stack.admin_url, "SELECT name FROM concepts WHERE id = :id", {"id": old})
    )
    merged_before = operator_entries(stack, "concepts_merged")
    rescored_before = operator_entries(stack, "rescore_run")

    assert main(["concepts", "merge", str(old), str(new)]) == 0

    out = capsys.readouterr().out
    assert f"Merged {old} into {new}" in out
    assert "1 dropped" in out
    alias = run_sync(
        scalar(
            stack.admin_url,
            "SELECT new_id FROM concept_aliases WHERE old_id = :old",
            {"old": old},
        )
    )
    assert alias == new
    assert run_sync(
        scalar(
            stack.admin_url,
            "SELECT alias_name FROM concept_aliases WHERE old_id = :old",
            {"old": old},
        )
    ) == name_key(old_name)
    # Evidence and threads are never rewritten: both users keep a thread on each concept.
    thread_count = run_sync(
        scalar(
            stack.admin_url,
            "SELECT count(*) FROM tutor_threads WHERE concept_id IN (:old, :new) "
            "AND user_id IN (:first, :second)",
            {"old": old, "new": new, "first": first, "second": second},
        )
    )
    assert thread_count == 4
    # The graph is acyclic again: exactly one of the two opposing edges survives.
    # Scoped to this test's concepts: the database is shared with other tests.
    loops = run_sync(
        scalar(
            stack.admin_url,
            "SELECT count(*) FROM edges a JOIN edges b ON a.src_id = b.dst_id "
            "AND a.dst_id = b.src_id WHERE a.type = 'prerequisite_of' "
            "AND b.type = 'prerequisite_of' AND a.src_id IN (:old, :new, :middle)",
            {"old": old, "new": new, "middle": middle},
        )
    )
    assert loops == 0
    rescore_status = run_sync(
        scalar(
            stack.admin_url,
            "SELECT status FROM rescores WHERE scope_key = :key ORDER BY created_at DESC LIMIT 1",
            {"key": "concepts:" + ",".join(sorted(str(c) for c in (old, new)))},
        )
    )
    assert rescore_status == "done"
    assert operator_entries(stack, "concepts_merged") == merged_before + 1
    assert operator_entries(stack, "rescore_run") == rescored_before + 1


def test_concepts_merge_refuses_a_concept_into_itself(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.env(monkeypatch)
    concept = make_concept(stack, "Same")

    assert main(["concepts", "merge", str(concept), str(concept)]) == 1

    assert "cannot be merged into itself" in capsys.readouterr().err


def test_concepts_merge_of_an_unknown_id_names_it_and_writes_nothing(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.env(monkeypatch)
    known = make_concept(stack, "Known")
    merged_before = operator_entries(stack, "concepts_merged")

    assert main(["concepts", "merge", str(uuid4()), str(known)]) == 1

    assert "No concept has one of those ids." in capsys.readouterr().err
    assert operator_entries(stack, "concepts_merged") == merged_before


def test_embeddings_reembed_writes_every_vector_records_the_model_and_is_audited(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.env(monkeypatch)

    class FakeEmbedder:
        model = "fake/operator-test"
        dim = EMBEDDING_DIM

        def __init__(self, cache_dir: str | None = None) -> None:
            self.cache_dir = cache_dir

        async def embed(self, texts: list[str]) -> list[list[float]]:
            return [[0.5] * EMBEDDING_DIM for _ in texts]

    monkeypatch.setattr("synapse.cli.main.FastEmbedder", FakeEmbedder)
    # The shared test database keeps its vectors and model record; put both back afterwards.
    saved = run_sync(_saved_embeddings(stack))
    concept = make_concept(stack, "To embed")
    before = operator_entries(stack, "embeddings_reembedded")
    try:
        assert main(["embeddings", "reembed"]) == 0

        out = capsys.readouterr().out
        assert "with fake/operator-test" in out
        vector = run_sync(
            scalar(
                stack.admin_url,
                "SELECT embedding::text FROM concepts WHERE id = :id",
                {"id": concept},
            )
        )
        assert vector.startswith("[0.5,0.5,")
        assert operator_entries(stack, "embeddings_reembedded") == before + 1
    finally:
        run_sync(_restore_embeddings(stack, saved))


async def _saved_embeddings(stack: Stack) -> tuple[list[tuple[UUID, str]], str, int]:
    engine = create_async_engine(stack.admin_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            rows = (
                await connection.execute(text("SELECT id, embedding::text FROM concepts"))
            ).all()
            settings = (
                await connection.execute(
                    text("SELECT embedding_model, embedding_dim FROM instance_settings")
                )
            ).one()
    finally:
        await engine.dispose()
    return [(row[0], row[1]) for row in rows], str(settings[0]), int(settings[1])


async def _restore_embeddings(stack: Stack, saved: tuple[list[tuple[UUID, str]], str, int]) -> None:
    rows, model, dim = saved
    engine = create_async_engine(stack.migrate_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            for concept_id, vector in rows:
                await connection.execute(
                    text("UPDATE concepts SET embedding = CAST(:v AS vector) WHERE id = :id"),
                    {"v": vector, "id": concept_id},
                )
            await connection.execute(
                text("UPDATE instance_settings SET embedding_model = :model, embedding_dim = :dim"),
                {"model": model, "dim": dim},
            )
    finally:
        await engine.dispose()


def test_rescore_is_audited_for_a_scope_with_no_learners(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.env(monkeypatch)
    # A scope of one fresh concept: no learner has evidence on it, so the run touches no one and
    # leaves every other learner's scores alone.
    concept = make_concept(stack, "Rescore scope")
    before = operator_entries(stack, "rescore_run")

    assert main(["rescore", "--concept", str(concept)]) == 0

    assert "Rescore done: 0 learner(s) replayed." in capsys.readouterr().out
    assert operator_entries(stack, "rescore_run") == before + 1


def test_breaker_set_limit_is_written_through_the_maintenance_role_and_audited(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.env(monkeypatch)
    previous = run_sync(
        scalar(stack.admin_url, "SELECT breaker_limit_musd FROM instance_settings WHERE id = 1")
    )
    before = operator_entries(stack, "breaker_limit_set")
    try:
        assert main(["breaker", "set-limit", "--usd", "7.5"]) == 0

        assert "The daily limit is now $7.5." in capsys.readouterr().out
        assert (
            run_sync(
                scalar(
                    stack.admin_url,
                    "SELECT breaker_limit_musd FROM instance_settings WHERE id = 1",
                )
            )
            == 7_500_000
        )
        assert operator_entries(stack, "breaker_limit_set") == before + 1
    finally:
        run_sync(
            execute(
                stack.migrate_url,
                "UPDATE instance_settings SET breaker_limit_musd = :previous WHERE id = 1",
                {"previous": previous},
            )
        )


def test_questions_retract_is_audited_as_an_operator_action(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.env(monkeypatch)
    concept = make_concept(stack, "Retracted topic")
    question = uuid4()
    run_sync(
        execute(
            stack.migrate_url,
            "INSERT INTO questions (id, concept_id, owner_user_id, status, level, kind, stem, "
            "rubric, key_point_ids, prompt_id, model, created_at, checked_at) VALUES (:id, "
            ":concept, NULL, 'checked', 'recall', 'free_text', 'A seeded question', '{}', "
            "ARRAY['point-one'], 'q.v1', 'test-model', now(), now())",
            {"id": question, "concept": concept},
        )
    )
    before = operator_entries(stack, "question_retracted")

    assert main(["questions", "retract", str(question)]) == 0

    assert "is rejected" in capsys.readouterr().out
    assert (
        run_sync(
            scalar(
                stack.admin_url,
                "SELECT status FROM questions WHERE id = :id",
                {"id": question},
            )
        )
        == "rejected"
    )
    assert operator_entries(stack, "question_retracted") == before + 1


def test_roles_bootstrap_writes_its_audit_entry_with_the_admin_url(stack: Stack) -> None:
    before = operator_entries(stack, "roles_bootstrapped")

    asyncio.run(_record_bootstrap(stack.admin_url))

    assert operator_entries(stack, "roles_bootstrapped") == before + 1
