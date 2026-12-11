"""The home page read through the real app: next steps and their order, the review card, the graph
clusters computed from `states_for`, the grade queue, isolation between learners, and the time a
dashboard takes with 150 concepts."""

import statistics
import time
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_map_stream import concept_row, new_topic
from tests.integration.test_review_session import card
from tests.integration.test_topic_list import know, topic_with
from tests.integration.topic_fakes import unique

pytestmark = pytest.mark.integration


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def user(api: Api) -> User:
    return Harness(api).user(confirm=True)


def dashboard(api: Api, user: User) -> dict[str, Any]:
    response = api.client.get("/v1/dashboard", headers=user.headers())
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def owed_grade(api: Api, user: User, concept_id: UUID) -> None:
    """A free-text answer still waiting for its grade (a checked question and a pending row)."""
    question = uuid4()
    api.owner(
        "INSERT INTO questions (id, concept_id, status, level, kind, stem, options, answer_index,"
        " rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
        " VALUES (:id, :c, 'checked', 'apply', 'free_text', 'Explain it.', NULL, NULL,"
        " CAST(:r AS jsonb), ARRAY['kp_dash'], 'question_generate@v1', 'fixture', now(), now())",
        id=question,
        c=concept_id,
        r='[{"key_point_id": "kp_dash", "text": "It does the thing."}]',
    )
    api.owner(
        "INSERT INTO pending_grades (id, user_id, question_id, concept_id, answer_text,"
        " idempotency_key, status, next_attempt_at, created_at)"
        " VALUES (:id, :u, :q, :c, 'my answer', :k, 'pending', now(), now())",
        id=uuid4(),
        u=user.id,
        q=question,
        c=concept_id,
        k=uuid4().hex,
    )


def test_a_new_learner_has_an_empty_home_page(api: Api, user: User) -> None:
    body = dashboard(api, user)
    assert body["due_reviews"] == 0
    assert body["next_review_at"] is None
    assert body["next_steps"] == []
    assert body["topics"] == []
    assert body["graph"] == []
    assert body["pending_grades"] == []


def test_a_topic_offers_the_first_concept_left_on_its_path(api: Api, user: User) -> None:
    prereq_done, prereq_next = (concept_row(api, unique(n)) for n in ("Done", "Next"))
    topic, _ = topic_with(api, user, [prereq_done, prereq_next])
    know(api, user, prereq_done)

    body = dashboard(api, user)
    (step,) = body["next_steps"]
    assert step["kind"] == "learn"
    assert step["action"] == "start"
    assert step["state"] == "unknown"
    assert step["topic_id"] == topic
    assert step["concept_id"] == str(prereq_next)
    assert (
        step["concept_name"]
        == api.owner("SELECT name FROM concepts WHERE id = :c", c=prereq_next)[0].name
    )


def test_a_concept_being_learned_says_continue(api: Api, user: User) -> None:
    only = concept_row(api, unique("Started"))
    topic, _ = topic_with(api, user, [only])
    api.owner(
        "INSERT INTO knowledge_states (user_id, concept_id, mastery, applied, config_version,"
        " updated_seq, updated_at) VALUES (:u, :c, 300000, false, '1', 1, now())",
        u=user.id,
        c=only,
    )
    (step,) = dashboard(api, user)["next_steps"]
    assert step["action"] == "continue"
    assert step["state"] == "learning"
    assert step["topic_id"] == topic


def test_due_reviews_lead_with_a_review_card(api: Api, user: User) -> None:
    due_concept = concept_row(api, unique("Due"))
    topic, _ = topic_with(api, user, [concept_row(api, unique("Next"))])
    card(api, user, due_concept, due_in_days=-1)

    body = dashboard(api, user)
    assert body["due_reviews"] == 1
    assert body["next_review_at"] is None  # nothing later is scheduled yet
    first, second = body["next_steps"]
    assert first["kind"] == "review" and first["action"] == "review"
    assert first["count"] == 1 and first["topic_id"] is None
    assert second["kind"] == "learn" and second["topic_id"] == topic


def test_the_graph_has_every_concept_with_its_state_clustered_by_topic(
    api: Api, user: User
) -> None:
    shared, only = concept_row(api, unique("Shared")), concept_row(api, unique("Only"))
    topic_a, root_a = topic_with(api, user, [shared])
    topic_b, root_b = topic_with(api, user, [shared, only])
    know(api, user, shared)

    graph = dashboard(api, user)["graph"]
    assert [c["topic_id"] for c in graph] == [topic_b, topic_a]  # newest first
    newest, older = graph
    # `shared` sits in the newer cluster only.
    assert {n["concept_id"] for n in older["concepts"]} == {str(root_a)}
    by_id = {n["concept_id"]: n for n in newest["concepts"]}
    assert set(by_id) == {str(shared), str(only), str(root_b)}
    assert by_id[str(shared)]["state"] == "learned"
    assert by_id[str(shared)]["score"] is not None
    assert by_id[str(only)]["state"] == "unknown"
    assert by_id[str(only)]["score"] is None
    assert newest["name"] and older["name"]


def test_a_pending_grade_is_listed_with_its_topic(api: Api, user: User) -> None:
    concept = concept_row(api, unique("Explained"))
    topic, _ = topic_with(api, user, [concept])
    owed_grade(api, user, concept)

    (grade,) = dashboard(api, user)["pending_grades"]
    assert grade["concept_id"] == str(concept)
    assert grade["topic_id"] == topic
    assert grade["concept_name"]


def test_a_learner_only_sees_their_own_home_page(api: Api, user: User) -> None:
    other = Harness(api).user(confirm=True)
    concept = concept_row(api, unique("Mine"))
    topic, _ = topic_with(api, other, [concept])
    card(api, other, concept, due_in_days=-1)
    owed_grade(api, other, concept)
    new_topic(api, other, unique("Theirs"))

    body = dashboard(api, user)
    assert body["topics"] == []
    assert body["graph"] == []
    assert body["next_steps"] == []
    assert body["pending_grades"] == []
    assert body["due_reviews"] == 0
    assert topic not in str(body)


def test_a_dashboard_with_150_concepts_answers_within_300_ms_at_p95(api: Api, user: User) -> None:
    for topic_index in range(5):
        held = [concept_row(api, unique(f"Load {topic_index}-{i}")) for i in range(30)]
        topic_with(api, user, held)
        for concept in held[::3]:
            know(api, user, concept)
    assert dashboard(api, user)["graph"]  # warm up, and the page really has the graph

    timings = []
    for _ in range(20):
        started = time.perf_counter()
        response = api.client.get("/v1/dashboard", headers=user.headers())
        timings.append(time.perf_counter() - started)
        assert response.status_code == 200
    p95 = statistics.quantiles(timings, n=20)[18]
    assert p95 < 0.3, f"p95 {p95:.3f}s"
