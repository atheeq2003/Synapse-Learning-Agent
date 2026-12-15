"""The read-only agent tools on Postgres: each tool with two users, and no tool writes a row.

Every tool runs in the caller's user-scoped unit of work, so user B asking about user A's concept,
topic, note or due review gets nothing of A's. A topic that is not B's is a 404, the same as a
missing one. The no-write check fingerprints every public table before and after all the tools.
"""

import asyncio
import contextlib
import hashlib
import json
import math
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from synapse.agents.tools import TOOLS, ToolContext, execute, parse_arguments, tool_named
from synapse.errors import NotFoundError
from synapse.platform.db import Database
from synapse.platform.embedder import EMBEDDING_DIM
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_relate_finder import fading, learned, reply_on
from tests.integration.test_review_session import concept as checked_concept
from tests.integration.test_tutor_level import edge, know, topic_on
from tests.integration.topic_fakes import unique

pytestmark = pytest.mark.integration

NOW = datetime.now(UTC)


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def vector() -> str:
    """A shared embedding: any vector will do, the tools here do not search by it."""
    return "[" + ",".join("1.0" if i == 1 else "0.0" for i in range(EMBEDDING_DIM)) + "]"


def direction() -> str:
    """A fresh unit vector. Concepts sharing it are each other's nearest neighbours, and no other
    concept of the shared database is close to it, so the nearest-neighbour limit keeps them."""
    seed = uuid4().int % 1_000_003 + 1
    values = [math.sin(seed * (i + 1)) for i in range(EMBEDDING_DIM)]
    norm = math.sqrt(sum(v * v for v in values))
    return "[" + ",".join(repr(v / norm) for v in values) + "]"


def concept(api: Api, name: str, embedding: str | None = None) -> UUID:
    concept_id = uuid4()
    api.owner(
        "INSERT INTO concepts (id, name, description, embedding, created_at)"
        " VALUES (:id, :n, :d, CAST(:v AS vector), now())",
        id=concept_id,
        n=unique(name),
        d=f"About {name}",
        v=embedding or vector(),
    )
    return concept_id


def run_tool(stack: Stack, user: User, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """One tool call as the agent layer makes it: parse the arguments, run in the user's unit of
    work, read the capped result back. Domain errors propagate."""

    async def go() -> str:
        tool = tool_named(name)
        assert tool is not None
        database = Database(stack.app_url)
        try:
            async with database.user_tx(user.id) as uow:
                args = parse_arguments(tool, arguments)
                return await execute(tool, args, ToolContext(uow, NOW), max_chars=20_000)
        finally:
            await database.dispose()

    result: dict[str, Any] = json.loads(asyncio.run(go()))
    return result


def ids_in(result: dict[str, Any]) -> set[str]:
    """Every id string anywhere in a tool result (the results hold ids and names only)."""
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                if key == "id" and isinstance(inner, str):
                    found.add(inner)
                else:
                    walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    walk(result)
    return found


def test_the_registry_holds_the_ten_read_only_tools() -> None:
    assert {tool.name for tool in TOOLS} == {
        "prerequisite_states",
        "open_misconceptions",
        "search_concepts",
        "read_edges",
        "read_base_map",
        "check_cycle",
        "concept_notes",
        "due_reviews",
        "checked_question",
        "find_relate_candidates",
    }


def test_prerequisite_states_read_the_callers_own_state(stack: Stack, api: Api) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    prerequisite, dependent = concept(api, "Prereq"), concept(api, "Dependent")
    edge(api, prerequisite, dependent)
    know(api, a, prerequisite)

    mine = run_tool(stack, a, "prerequisite_states", {"concept_id": str(dependent)})
    theirs = run_tool(stack, b, "prerequisite_states", {"concept_id": str(dependent)})
    assert mine["concepts"][0]["id"] == str(prerequisite)
    assert mine["concepts"][0]["state"] == "learned"
    assert theirs["concepts"][0]["state"] == "unknown"


def test_search_finds_shared_concepts_and_treats_wildcards_as_text(stack: Stack, api: Api) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    target = concept(api, "Gradient descent")
    found = run_tool(stack, a, "search_concepts", {"query": "gradient DESCENT"})
    assert str(target) in ids_in(found)
    assert str(target) in ids_in(
        run_tool(stack, b, "search_concepts", {"query": "gradient DESCENT"})
    )
    literal = run_tool(stack, a, "search_concepts", {"query": "%"})
    assert str(target) not in ids_in(literal)  # `%` matches only a literal percent sign


def test_read_edges_gives_the_direct_prerequisites_and_dependents(stack: Stack, api: Api) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    first, middle, last = concept(api, "Step one"), concept(api, "Step two"), concept(api, "Step3")
    edge(api, first, middle)
    edge(api, middle, last)
    result = run_tool(stack, a, "read_edges", {"concept_id": str(last)})
    assert [c["id"] for c in result["prerequisites"]] == [str(middle)]  # not the transitive one
    assert result["dependents"] == []
    back = run_tool(stack, a, "read_edges", {"concept_id": str(middle)})
    assert [c["id"] for c in back["dependents"]] == [str(last)]
    # The graph is shared: another learner reads the same edges and no learner's data.
    assert run_tool(stack, b, "read_edges", {"concept_id": str(middle)}) == back


def test_read_base_map_of_another_users_topic_is_not_found(stack: Stack, api: Api) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    root, held = concept(api, "Map root"), [concept(api, "Map part")]
    topic_on(api, a, root, held, answers="{}")
    topic_id = UUID(str(api.owner("SELECT id FROM user_topics WHERE user_id = :u", u=a.id)[0].id))

    mine = run_tool(stack, a, "read_base_map", {"topic_id": str(topic_id)})
    assert str(root) in ids_in(mine)
    assert str(held[0]) in ids_in(mine)
    with pytest.raises(NotFoundError):
        run_tool(stack, b, "read_base_map", {"topic_id": str(topic_id)})


def test_check_cycle_answers_for_a_proposed_edge(stack: Stack, api: Api) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    x, y = concept(api, "Loop x"), concept(api, "Loop y")
    edge(api, x, y)
    assert run_tool(stack, a, "check_cycle", {"source_id": str(y), "target_id": str(x)})[
        "closes_cycle"
    ]
    assert not run_tool(stack, a, "check_cycle", {"source_id": str(x), "target_id": str(y)})[
        "closes_cycle"
    ]
    assert run_tool(stack, b, "check_cycle", {"source_id": str(y), "target_id": str(x)})[
        "closes_cycle"
    ]


def test_check_cycle_on_a_missing_concept_is_not_found(stack: Stack, api: Api) -> None:
    a = Harness(api).user(confirm=True)
    with pytest.raises(NotFoundError):
        run_tool(stack, a, "check_cycle", {"source_id": str(uuid4()), "target_id": str(uuid4())})


def test_concept_notes_list_only_the_callers_note_ids(stack: Stack, api: Api) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    target = concept(api, "Noted")
    note = uuid4()
    api.owner(
        "INSERT INTO episodic_entries (id, user_id, kind, concept_id, payload,"
        " idempotency_key, created_at)"
        " VALUES (:id, :u, 'analogy_worked', :c, CAST(:p AS jsonb), :k, now())",
        id=note,
        u=a.id,
        c=target,
        p=json.dumps({"text": "a private analogy about the note"}),
        k=f"note-{note}",
    )
    mine = run_tool(stack, a, "concept_notes", {"concept_id": str(target)})
    theirs = run_tool(stack, b, "concept_notes", {"concept_id": str(target)})
    assert [n["id"] for n in mine["notes"]] == [str(note)]
    assert theirs["notes"] == []
    assert "private analogy" not in json.dumps(mine)  # ids only, never the note text


def test_due_reviews_are_the_callers_own(stack: Stack, api: Api) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    due = concept(api, "Due one")
    fading(api, a, due, seq=1)
    assert str(due) in ids_in(run_tool(stack, a, "due_reviews", {"limit": 20}))
    assert str(due) not in ids_in(run_tool(stack, b, "due_reviews", {"limit": 20}))


def test_checked_question_returns_an_id_and_a_level_only(stack: Stack, api: Api) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    target = checked_concept(api, mcq=2)
    result = run_tool(stack, a, "checked_question", {"concept_id": str(target), "seed": 3})
    question = result["question"]
    assert set(question) == {"id", "level"}
    # The bank is shared content: the same question comes back for another learner.
    assert run_tool(stack, b, "checked_question", {"concept_id": str(target), "seed": 3}) == result
    assert question["level"] in {"recall", "apply", "transfer"}
    assert "stem" not in json.dumps(result)


def test_relate_candidates_for_a_user_with_no_learned_concepts_are_empty(
    stack: Stack, api: Api
) -> None:
    a = Harness(api).user(confirm=True)
    target = concept(api, "Relate target")
    result = run_tool(stack, a, "find_relate_candidates", {"concept_id": str(target)})
    assert result == {"candidates": []}


def test_relate_candidates_are_built_from_the_callers_own_learned_concepts(
    stack: Stack, api: Api
) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    near = direction()
    target = concept(api, "Relate target for two", near)
    for seq in range(1, 4):  # three Learned concepts, each with a tutor reply: the offer's minimum
        known = concept(api, f"Relate known {seq}", near)
        learned(api, a, known, seq=seq)
        reply_on(api, a, known)
    mine = run_tool(stack, a, "find_relate_candidates", {"concept_id": str(target)})
    theirs = run_tool(stack, b, "find_relate_candidates", {"concept_id": str(target)})
    assert mine["candidates"]
    assert theirs == {"candidates": []}


def fingerprint(api: Api) -> dict[str, str]:
    """A digest of every row of every public table, so an update or an insert shows as a change."""
    tables = [
        row.tablename
        for row in api.owner(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            " AND tablename <> 'alembic_version'"
        )
    ]
    digests: dict[str, str] = {}
    for table in tables:
        rows = api.owner(f'SELECT t::text AS row_text FROM "{table}" t ORDER BY 1')  # noqa: S608
        body = "\n".join(str(row.row_text) for row in rows)
        digests[table] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return digests


def test_no_read_only_tool_writes_a_row(stack: Stack, api: Api) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    root, held = concept(api, "Write root"), [concept(api, "Write part")]
    prerequisite, dependent = concept(api, "Write prereq"), concept(api, "Write dependent")
    edge(api, prerequisite, dependent)
    know(api, a, prerequisite)
    fading(api, a, dependent, seq=1)
    topic_on(api, a, root, held, answers="{}")
    topic_id = UUID(str(api.owner("SELECT id FROM user_topics WHERE user_id = :u", u=a.id)[0].id))
    checked = checked_concept(api, mcq=1)

    calls: list[tuple[User, str, dict[str, Any]]] = [
        (a, "prerequisite_states", {"concept_id": str(dependent)}),
        (a, "search_concepts", {"query": "Write"}),
        (a, "read_edges", {"concept_id": str(dependent)}),
        (a, "read_base_map", {"topic_id": str(topic_id)}),
        (a, "check_cycle", {"source_id": str(dependent), "target_id": str(prerequisite)}),
        (a, "concept_notes", {"concept_id": str(dependent)}),
        (a, "due_reviews", {"limit": 5}),
        (a, "checked_question", {"concept_id": str(checked), "seed": 1}),
        (a, "find_relate_candidates", {"concept_id": str(dependent)}),
        (b, "read_base_map", {"topic_id": str(topic_id)}),
    ]
    before = fingerprint(api)
    for user, name, arguments in calls:
        # B's refused read is part of the check: it must write nothing either.
        with contextlib.suppress(NotFoundError):
            run_tool(stack, user, name, arguments)
    after = fingerprint(api)
    assert before == after
