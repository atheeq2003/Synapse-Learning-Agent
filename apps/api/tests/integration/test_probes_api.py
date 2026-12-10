"""The frontier probe through the real app: the offer waits for 3 concepts with checked
questions, a pass records a `probe_answer` and an explicit `inferred_pass` row on each
prerequisite, a fail changes nothing, and nothing is another user's."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.integration.conftest import Stack
from tests.integration.isolation import MADE_CONCEPTS, Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_map_stream import new_topic, vector
from tests.integration.topic_fakes import unique

pytestmark = pytest.mark.integration


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@dataclass
class World:
    topic_id: str
    root: UUID
    # p3 -> p2 -> p1 -> root and q2 -> q1 -> root (a prerequisite first)
    p: dict[int, UUID]
    q: dict[int, UUID]
    questions: dict[UUID, UUID]  # concept -> its checked apply-level MCQ (the key is index 1)


def concept(api: Api, name: str) -> UUID:
    concept_id = uuid4()
    MADE_CONCEPTS.append(concept_id)
    api.owner(
        "INSERT INTO concepts (id, name, description, embedding, created_at)"
        " VALUES (:id, :n, :d, CAST(:v AS vector), now())",
        id=concept_id,
        n=name,
        d=f"About {name}",
        v=vector(),
    )
    return concept_id


def question(api: Api, concept_id: UUID) -> UUID:
    question_id = uuid4()
    api.owner(
        "INSERT INTO questions (id, concept_id, status, level, kind, stem, options, answer_index,"
        " rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
        " VALUES (:id, :c, 'checked', 'apply', 'mcq', 'Which one?',"
        " CAST('[\"a\",\"b\",\"c\"]' AS jsonb), 1, CAST('[]' AS jsonb), ARRAY['kp_probe'],"
        " 'question_generate@v1', 'fixture', now(), now())",
        id=question_id,
        c=concept_id,
    )
    return question_id


def world(api: Api, user: User, *, questions_on: int = 5) -> World:
    """A stored map for the user's topic: seven concepts, `questions_on` of them with a question."""
    name = unique("Probe topic")
    root = concept(api, name)
    p = {n: concept(api, unique(f"P{n}")) for n in (1, 2, 3)}
    q = {n: concept(api, unique(f"Q{n}")) for n in (1, 2)}
    map_id = uuid4()
    api.owner(
        "INSERT INTO base_maps (id, root_concept_id, prompt_id, model, policy_version, created_at)"
        " VALUES (:m, :r, 'map_prerequisites@v1', 'fixture', 'policy-1', now())",
        m=map_id,
        r=root,
    )
    nodes = [(root, 0), (p[1], 1), (p[2], 2), (p[3], 3), (q[1], 1), (q[2], 2)]
    for position, (node, depth) in enumerate(nodes):
        api.owner(
            "INSERT INTO base_map_nodes (base_map_id, concept_id, depth, position)"
            " VALUES (:m, :c, :d, :p)",
            m=map_id,
            c=node,
            d=depth,
            p=position,
        )
    for src, dst in ((p[3], p[2]), (p[2], p[1]), (p[1], root), (q[2], q[1]), (q[1], root)):
        api.owner(
            "INSERT INTO edges (id, src_id, dst_id, type, created_at)"
            " VALUES (:id, :s, :d, 'prerequisite_of', now())",
            id=uuid4(),
            s=src,
            d=dst,
        )
    topic = new_topic(api, user, name)
    api.owner(
        "UPDATE user_topics SET shown_depth = 3, calibration = CAST('{}' AS jsonb) WHERE id = :t",
        t=UUID(topic["topic_id"]),
    )
    made = {n: question(api, n) for n in [p[3], p[2], p[1], q[2], q[1]][:questions_on]}
    return World(topic["topic_id"], root, p, q, made)


def offer(api: Api, user: User, topic_id: str) -> Any:
    return api.client.get(f"/v1/topics/{topic_id}/probe", headers=user.headers())


def start(api: Api, user: User, topic_id: str, **body: Any) -> Any:
    body.setdefault("idempotency_key", uuid4().hex)
    return api.client.post(f"/v1/topics/{topic_id}/probe", json=body, headers=user.headers())


def answer(
    api: Api, user: User, probe: str, question_id: str | UUID, index: int, **extra: Any
) -> Any:
    return api.client.post(
        f"/v1/questions/{question_id}/answers",
        json={"idempotency_key": uuid4().hex, "selected_index": index, "probe_id": probe} | extra,
        headers=user.headers(),
    )


def events(api: Api, user: User) -> list[tuple[str, UUID, bool]]:
    rows = api.owner(
        "SELECT kind, concept_id, passed FROM evidence_events WHERE user_id = :u ORDER BY seq",
        u=user.id,
    )
    return [(r.kind, r.concept_id, r.passed) for r in rows]


def known(api: Api, user: User) -> set[UUID]:
    rows = api.owner(
        "SELECT concept_id FROM knowledge_states WHERE user_id = :u AND applied",
        u=user.id,
    )
    return {r.concept_id for r in rows}


def test_the_offer_waits_for_three_concepts_with_checked_questions(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    w = world(api, user, questions_on=2)
    body = offer(api, user, w.topic_id).json()
    assert (body["status"], body["ready_concepts"], body["probe"]) == ("preparing", 2, None)
    not_ready = start(api, user, w.topic_id)
    assert not_ready.status_code == 409
    assert not_ready.json()["code"] == "probe_not_ready"
    question(api, w.q[1])
    assert offer(api, user, w.topic_id).json()["status"] == "ready"


def test_start_picks_three_to_five_concepts_with_one_question_each_and_no_key(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    w = world(api, user)
    started = start(api, user, w.topic_id)
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["status"] == "active"
    assert 3 <= len(body["items"]) <= 5
    for item in body["items"]:
        assert item["outcome"] == "pending"
        assert item["question"]["level"] == "apply"
        assert "answer_index" not in item["question"] and "rubric" not in item["question"]
        assert UUID(item["question"]["id"]) == w.questions[UUID(item["concept_id"])]
    assert events(api, user) == []  # starting changes nothing
    assert offer(api, user, w.topic_id).json()["status"] == "active"


def test_the_same_key_returns_the_first_probe(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    w = world(api, user)
    first = start(api, user, w.topic_id, idempotency_key="the-same-key")
    second = start(api, user, w.topic_id, idempotency_key="the-same-key")
    assert second.json()["id"] == first.json()["id"]
    count = api.owner("SELECT count(*) AS n FROM probes WHERE user_id = :u", u=user.id)
    assert count[0].n == 1


def test_a_pass_records_a_probe_answer_and_an_explicit_inferred_pass_per_prerequisite(
    api: Api,
) -> None:
    user = Harness(api).user(confirm=True)
    w = world(api, user)
    body = start(api, user, w.topic_id).json()
    first = body["items"][0]  # the most advanced concept: p3's chain has the deepest path position
    concept_id = UUID(first["concept_id"])
    result = answer(api, user, body["id"], first["question"]["id"], 1)
    assert result.status_code == 200, result.text
    assert result.json()["passed"] is True
    recorded = events(api, user)
    assert recorded[0] == ("probe_answer", concept_id, True)
    inferred = [e for e in recorded if e[0] == "inferred_pass"]
    below = api.owner(
        "WITH RECURSIVE r(id) AS (SELECT src_id FROM edges WHERE dst_id = :c"
        " UNION SELECT e.src_id FROM edges e JOIN r ON e.dst_id = r.id) SELECT id FROM r",
        c=concept_id,
    )
    expected = {r.id for r in below}
    assert {c for _, c, _ in inferred} == expected  # one explicit row per prerequisite
    assert len(inferred) == len(expected)
    assert all(passed for _, _, passed in inferred)
    assert known(api, user) == expected | {concept_id}
    after = api.client.get(f"/v1/probes/{body['id']}", headers=user.headers()).json()
    done = after["items"][0]
    assert done["outcome"] == "passed"
    assert {UUID(c) for c in done["inferred_concept_ids"]} == expected
    skipped = {i["concept_id"] for i in after["items"] if i["outcome"] == "skipped"}
    assert skipped <= {str(c) for c in expected}


def test_a_replayed_probe_answer_adds_no_second_set_of_rows(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    w = world(api, user)
    body = start(api, user, w.topic_id).json()
    question_id = body["items"][0]["question"]["id"]
    payload = {"idempotency_key": "same-answer-key", "selected_index": 1, "probe_id": body["id"]}
    for _ in range(2):
        sent = api.client.post(
            f"/v1/questions/{question_id}/answers", json=payload, headers=user.headers()
        )
        assert sent.status_code == 200, sent.text
    kinds = [kind for kind, _, _ in events(api, user)]
    assert kinds.count("probe_answer") == 1


def test_a_failed_answer_changes_no_state_and_the_concepts_below_stay_open(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    w = world(api, user)
    body = start(api, user, w.topic_id).json()
    first = body["items"][0]
    result = answer(api, user, body["id"], first["question"]["id"], 0)
    assert result.json()["passed"] is False
    assert events(api, user) == [("probe_answer", UUID(first["concept_id"]), False)]
    assert known(api, user) == set()
    after = api.client.get(f"/v1/probes/{body['id']}", headers=user.headers()).json()
    failed = after["items"][0]
    assert failed["outcome"] == "failed"
    below = {UUID(c) for c in failed["opened_concept_ids"]}
    assert below  # the concepts below it, still Unknown
    assert not any(i["outcome"] == "skipped" for i in after["items"])


def test_a_failed_probe_answer_tagged_sure_opens_a_misconception_flag(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    w = world(api, user)
    body = start(api, user, w.topic_id).json()
    first = body["items"][0]
    result = answer(api, user, body["id"], first["question"]["id"], 0, confidence="sure")
    assert result.json()["passed"] is False
    flags = api.owner(
        "SELECT concept_id, status FROM misconception_flags WHERE user_id = :u", u=user.id
    )
    assert flags, "a wrong probe answer tagged sure opens its key points"
    assert {(r.concept_id, r.status) for r in flags} == {(UUID(first["concept_id"]), "open")}


def test_the_probe_ends_when_every_question_is_settled(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    w = world(api, user)
    body = start(api, user, w.topic_id).json()
    for _ in body["items"]:
        current = api.client.get(f"/v1/probes/{body['id']}", headers=user.headers()).json()
        pending = [i for i in current["items"] if i["outcome"] == "pending"]
        if not pending:
            break
        assert answer(api, user, body["id"], pending[0]["question"]["id"], 0).status_code == 200
    final = api.client.get(f"/v1/probes/{body['id']}", headers=user.headers()).json()
    assert final["status"] == "done"
    assert offer(api, user, w.topic_id).json()["status"] == "taken"


def test_skipping_the_probe_keeps_what_was_recorded(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    w = world(api, user)
    body = start(api, user, w.topic_id).json()
    dropped = api.client.delete(f"/v1/probes/{body['id']}", headers=user.headers())
    assert dropped.json()["status"] == "dropped"
    assert api.client.delete(f"/v1/probes/{body['id']}", headers=user.headers()).status_code == 200
    assert events(api, user) == []
    assert offer(api, user, w.topic_id).json()["status"] == "ready"


def test_a_probe_question_needs_a_choice_and_an_open_probe(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    w = world(api, user)
    body = start(api, user, w.topic_id).json()
    question_id = body["items"][0]["question"]["id"]
    text_answer = api.client.post(
        f"/v1/questions/{question_id}/answers",
        json={"idempotency_key": uuid4().hex, "text": "words", "probe_id": body["id"]},
        headers=user.headers(),
    )
    assert text_answer.status_code == 422
    other = next(i for i in body["items"] if i["question"]["id"] != question_id)["question"]["id"]
    unrelated = answer(api, user, body["id"], uuid4(), 1)
    assert unrelated.status_code == 404
    assert answer(api, user, str(uuid4()), other, 1).status_code == 404


def test_user_b_gets_404_for_user_as_topic_and_probe(api: Api) -> None:
    harness = Harness(api)
    a, b = harness.user(confirm=True), harness.user(confirm=True)
    w = world(api, a)
    body = start(api, a, w.topic_id).json()
    assert offer(api, b, w.topic_id).status_code == 404
    assert start(api, b, w.topic_id).status_code == 404
    assert api.client.get(f"/v1/probes/{body['id']}", headers=b.headers()).status_code == 404
    assert api.client.delete(f"/v1/probes/{body['id']}", headers=b.headers()).status_code == 404
    first = body["items"][0]["question"]["id"]
    assert answer(api, b, body["id"], first, 1).status_code == 404
    assert events(api, b) == []
