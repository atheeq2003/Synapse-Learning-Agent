"""`GET /v1/concepts/{id}/score` on real Postgres: the listed effects add up to the score, each
event names its source, and a learner only ever reads their own."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest

from synapse.learning.service import ChatSignal, CheckAnswer, DownstreamMistake
from synapse.memory.core.extraction import signal_key
from tests.integration.conftest import Stack
from tests.integration.isolation import User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_learning import chain
from tests.integration.test_map_stream import new_topic
from tests.integration.test_mastery import NOW, record, users
from tests.integration.test_probes_api import question, world
from tests.integration.topic_fakes import unique

pytestmark = pytest.mark.integration


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def explain(api: Api, user: User, concept: UUID) -> Any:
    return api.client.get(f"/v1/concepts/{concept}/score", headers=user.headers())


def total(body: dict[str, Any]) -> int:
    """The effects added up, in hundredths."""
    return sum(round(e["effect"] * 100) for e in body["events"])


def test_the_listed_effects_add_up_to_the_score(api: Api, stack: Stack) -> None:
    a, _ = users(api)
    c = chain(api, 2)
    record(stack, a, CheckAnswer(c[0], True, "one", NOW))
    record(stack, a, CheckAnswer(c[0], True, "two", NOW, difficulty="hard"))
    record(stack, a, DownstreamMistake(c[1], "three", NOW))

    response = explain(api, a, c[0])
    assert response.status_code == 200, response.text
    body = response.json()
    assert [e["signal"] for e in body["events"]] == [
        "downstream_mistake",
        "check_answer",
        "check_answer",
    ]
    assert [e["raised"] for e in body["events"]] == [False, True, True]
    assert total(body) == round(body["score"] * 100)
    stored = api.owner(
        "SELECT mastery FROM knowledge_states WHERE user_id = :u AND concept_id = :c",
        u=a.id,
        c=c[0],
    )[0][0]
    assert round(body["score"] * 100) == stored // 10_000
    assert body["config_version"].startswith("1")
    assert body["misconception"] is False


def test_an_answer_names_its_question_and_a_sure_wrong_one_opens_a_flag(api: Api) -> None:
    a, _ = users(api)
    c = chain(api, 1)
    asked = question(api, c[0])
    for index, confidence in ((1, "unsure"), (0, "sure")):
        answered = api.client.post(
            f"/v1/questions/{asked}/answers",
            json={
                "idempotency_key": uuid4().hex,
                "selected_index": index,
                "confidence": confidence,
            },
            headers=a.headers(),
        )
        assert answered.status_code == 200, answered.text

    body = explain(api, a, c[0]).json()
    assert body["misconception"] is True
    assert [e["source"] for e in body["events"]] == [
        {"kind": "check", "question": "Which one?", "answered_correctly": False},
        {"kind": "check", "question": "Which one?", "answered_correctly": True},
    ]
    assert total(body) == round(body["score"] * 100)

    # The same score is on the memory row.
    rows = api.client.get("/v1/memory", headers=a.headers()).json()["items"]
    assert [r["score"] for r in rows if r["concept_id"] == str(c[0])] == [body["score"]]


def test_a_chat_signal_links_to_its_tutor_message(api: Api, stack: Stack) -> None:
    a, _ = users(api)
    topic = world(api, a)
    concept = topic.p[1]
    thread, message, extraction = uuid4(), uuid4(), uuid4()
    api.owner(
        "INSERT INTO tutor_threads (id, user_id, concept_id, created_at, updated_at)"
        " VALUES (:id, :u, :c, now(), now())",
        id=thread,
        u=a.id,
        c=concept,
    )
    api.owner(
        "INSERT INTO messages (id, thread_id, user_id, role, content, status, created_at,"
        " updated_at) VALUES (:id, :t, :u, 'assistant', 'A thing.', 'complete', now(), now())",
        id=message,
        t=thread,
        u=a.id,
    )
    api.owner(
        "INSERT INTO memory_extractions (id, user_id, thread_id, last_message_id, from_seq,"
        " to_seq, quiet_since, status, next_attempt_at, created_at)"
        " VALUES (:id, :u, :t, :m, 0, 1, now(), 'pending', now(), now())",
        id=extraction,
        u=a.id,
        t=thread,
        m=message,
    )
    record(stack, a, ChatSignal(concept, True, signal_key(extraction, 0), NOW))

    expected = [{"kind": "message", "topic_id": topic.topic_id, "message_id": str(message)}]
    assert [e["source"] for e in explain(api, a, concept).json()["events"]] == expected

    # A newer topic about the concept itself has it as the root, which has no tutor panel: the
    # link still goes to the map that can show the thread.
    name = api.owner("SELECT name FROM concepts WHERE id = :c", c=concept)[0][0]
    map_id = uuid4()
    api.owner(
        "INSERT INTO base_maps (id, root_concept_id, prompt_id, model, policy_version, created_at)"
        " VALUES (:m, :r, 'map_prerequisites@v1', 'fixture', 'policy-1', now())",
        m=map_id,
        r=concept,
    )
    api.owner(
        "INSERT INTO base_map_nodes (base_map_id, concept_id, depth, position)"
        " VALUES (:m, :c, 0, 0)",
        m=map_id,
        c=concept,
    )
    assert new_topic(api, a, name)["topic_id"] != topic.topic_id
    holding = api.client.get("/v1/memory", headers=a.headers()).json()["items"][0]["topics"]
    assert len(holding) == 2
    assert [e["source"] for e in explain(api, a, concept).json()["events"]] == expected


def test_another_learner_gets_404_and_so_does_a_concept_with_no_evidence(
    api: Api, stack: Stack
) -> None:
    a, b = users(api)
    c = chain(api, 2)
    record(stack, a, CheckAnswer(c[0], True, "mine", NOW))
    for user, concept in ((b, c[0]), (a, c[1]), (a, uuid4())):
        response = explain(api, user, concept)
        assert response.status_code == 404, response.text
        assert response.json()["code"] == "not_found"


def test_a_merged_concept_explains_the_score_stored_under_the_older_id(
    api: Api, stack: Stack
) -> None:
    a, _ = users(api)
    old, new = chain(api, 1)[0], chain(api, 1)[0]
    record(stack, a, CheckAnswer(old, True, "before-merge", NOW))
    api.owner(
        "INSERT INTO concept_aliases (old_id, new_id, alias_name, created_at)"
        " VALUES (:o, :n, :name, now())",
        o=old,
        n=new,
        name=unique("Alias"),
    )
    for asked in (old, new):
        body = explain(api, a, asked).json()
        assert body["concept_id"] == str(new)
        assert body["score"] == 0.6
        assert len(body["events"]) == 1
