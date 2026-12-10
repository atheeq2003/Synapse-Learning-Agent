"""The quick check through the real app: a full check, a partial skip, the no-repeat rule, a check
that is still preparing, and the rules for answers to a check that has ended."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.integration.conftest import Stack
from tests.integration.isolation import MADE_CONCEPTS, Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_map_stream import vector

pytestmark = pytest.mark.integration

LEVELS = ["recall", "apply", "transfer", "recall", "apply", "transfer", "apply", "recall"]


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def concept_with(api: Api, levels: list[str]) -> UUID:
    """A shared concept with one checked MCQ per level (right answer: index 1)."""
    concept = uuid4()
    MADE_CONCEPTS.append(concept)
    api.owner(
        "INSERT INTO concepts (id, name, description, embedding, created_at)"
        " VALUES (:id, :n, 'About it', CAST(:v AS vector), now())",
        id=concept,
        n=f"Quick {concept.hex[:8]}",
        v=vector(),
    )
    for index, level in enumerate(levels):
        api.owner(
            "INSERT INTO questions (id, concept_id, status, level, kind, stem, options,"
            " answer_index, rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
            " VALUES (:id, :c, 'checked', :level, 'mcq', :stem, CAST(:o AS jsonb), 1,"
            " CAST('[]' AS jsonb), ARRAY['kp_quick'], 'question_generate@v1', 'fixture',"
            " now(), now())",
            id=uuid4(),
            c=concept,
            level=level,
            stem=f"Question {index}?",
            o='["a","b","c"]',
        )
    return concept


def start(api: Api, user: User, concept: UUID, key: str | None = None) -> Any:
    return api.client.post(
        f"/v1/concepts/{concept}/quick-check",
        json={"idempotency_key": key or uuid4().hex},
        headers=user.headers(),
    )


def answer(
    api: Api, user: User, check: str, question: str, index: int, key: str | None = None
) -> Any:
    return api.client.post(
        f"/v1/quick-checks/{check}/questions/{question}/answer",
        json={"idempotency_key": key or uuid4().hex, "selected_index": index},
        headers=user.headers(),
    )


def read(api: Api, user: User, check: str) -> Any:
    return api.client.get(f"/v1/quick-checks/{check}", headers=user.headers())


def evidence(api: Api, user: User) -> list[Any]:
    return api.owner(
        "SELECT kind, passed, difficulty, concept_id FROM evidence_events"
        " WHERE user_id = :u ORDER BY seq",
        u=user.id,
    )


def test_a_full_check_asks_four_questions_and_grades_each_at_its_level(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept = concept_with(api, LEVELS[:4])
    started = start(api, user, concept)
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["status"] == "active"
    assert body["total"] == 4
    assert body["position"] == 1
    assert body["start_state"] == "unknown"
    assert all("answer_index" not in q and "rubric" not in q for q in body["questions"])
    levels = {q["id"]: q["level"] for q in body["questions"]}
    assert sorted(levels.values()) == sorted(LEVELS[:4])
    assert set(levels.values()) == {"recall", "apply", "transfer"}

    for done, question in enumerate(body["questions"], start=1):
        result = answer(api, user, body["id"], question["id"], 1)
        assert result.status_code == 200, result.text
        assert result.json()["passed"] is True
        check = result.json()["check"]
        assert sum(q["passed"] is not None for q in check["questions"]) == done

    final = read(api, user, body["id"]).json()
    assert final["status"] == "done"
    assert final["position"] == 4
    assert final["state"] != "unknown"
    assert final["start_state"] == "unknown"
    assert final["changed"] is True
    assert final["score"] is not None and final["score"] > 0

    recorded = evidence(api, user)
    assert [e.kind for e in recorded] == ["check_answer"] * 4
    assert all(e.passed for e in recorded)
    # Each answer carries the difficulty of its level: easy for recall, hard for transfer.
    expected = {"recall": "easy", "apply": "medium", "transfer": "hard"}
    assert sorted(e.difficulty for e in recorded) == sorted(expected[lv] for lv in levels.values())


def test_skipping_partway_keeps_graded_answers_and_adds_nothing_for_the_rest(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept = concept_with(api, LEVELS[:4])
    body = start(api, user, concept).json()
    first, second = body["questions"][0], body["questions"][1]
    assert answer(api, user, body["id"], first["id"], 1).json()["passed"] is True
    assert answer(api, user, body["id"], second["id"], 0).json()["passed"] is False

    skipped = api.client.delete(f"/v1/quick-checks/{body['id']}", headers=user.headers())
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["status"] == "dropped"
    results = {q["id"]: q["passed"] for q in skipped.json()["questions"]}
    assert results[first["id"]] is True
    assert results[second["id"]] is False
    assert all(results[q["id"]] is None for q in body["questions"][2:])

    recorded = evidence(api, user)
    assert [(e.kind, e.passed) for e in recorded] == [
        ("check_answer", True),
        ("check_answer", False),
    ]
    # The skipped check is closed: a later answer is refused and adds no evidence.
    late = answer(api, user, body["id"], body["questions"][2]["id"], 1)
    assert late.status_code == 409
    assert late.json()["code"] == "quick_check_closed"
    assert len(evidence(api, user)) == 2
    # Skipping again is safe.
    again = api.client.delete(f"/v1/quick-checks/{body['id']}", headers=user.headers())
    assert again.status_code == 200 and again.json()["status"] == "dropped"


def test_the_same_key_returns_the_first_check_and_a_repeated_answer_adds_nothing(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept = concept_with(api, LEVELS[:3])
    first = start(api, user, concept, key="quick-check-key-1")
    again = start(api, user, concept, key="quick-check-key-1")
    assert again.json()["id"] == first.json()["id"]
    question = first.json()["questions"][0]["id"]
    one = answer(api, user, first.json()["id"], question, 1, key="quick-answer-key")
    two = answer(api, user, first.json()["id"], question, 0, key="quick-answer-other")
    assert one.json()["passed"] is True
    assert two.json()["passed"] is True  # the first grade stands
    assert len(evidence(api, user)) == 1


def test_a_wrong_answer_tagged_sure_opens_a_misconception_flag_and_an_unsure_one_does_not(
    api: Api,
) -> None:
    user = Harness(api).user(confirm=True)
    concept = concept_with(api, LEVELS[:3])
    body = start(api, user, concept).json()
    first, second = body["questions"][0]["id"], body["questions"][1]["id"]
    unsure = api.client.post(
        f"/v1/quick-checks/{body['id']}/questions/{first}/answer",
        json={"idempotency_key": uuid4().hex, "selected_index": 0, "confidence": "unsure"},
        headers=user.headers(),
    )
    assert unsure.status_code == 200 and unsure.json()["passed"] is False
    flagged = api.owner(
        "SELECT key_point_id FROM misconception_flags WHERE user_id = :u", u=user.id
    )
    assert flagged == []
    sure = api.client.post(
        f"/v1/quick-checks/{body['id']}/questions/{second}/answer",
        json={"idempotency_key": uuid4().hex, "selected_index": 0, "confidence": "sure"},
        headers=user.headers(),
    )
    assert sure.status_code == 200 and sure.json()["passed"] is False
    flags = api.owner(
        "SELECT key_point_id, status FROM misconception_flags WHERE user_id = :u", u=user.id
    )
    assert [(f.key_point_id, f.status) for f in flags] == [("kp_quick", "open")]


def test_a_new_check_never_repeats_the_questions_of_the_last_attempt(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept = concept_with(api, LEVELS)  # eight questions: four are left after one attempt
    first = start(api, user, concept).json()
    first_ids = {q["id"] for q in first["questions"]}
    assert len(first_ids) == 4
    api.client.delete(f"/v1/quick-checks/{first['id']}", headers=user.headers())

    second = start(api, user, concept).json()
    second_ids = {q["id"] for q in second["questions"]}
    assert len(second_ids) == 4
    assert first_ids.isdisjoint(second_ids)


def test_a_check_skipped_while_it_waited_does_not_hide_the_last_attempt(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept = concept_with(api, LEVELS)
    first = start(api, user, concept).json()
    first_ids = {q["id"] for q in first["questions"]}
    api.client.delete(f"/v1/quick-checks/{first['id']}", headers=user.headers())
    # A check skipped while it waited for questions: no items, and the newest row.
    api.owner(
        "INSERT INTO quick_checks (id, user_id, concept_id, status, start_state, idempotency_key,"
        " created_at, updated_at, ended_at)"
        " VALUES (:q, :u, :c, 'dropped', 'unknown', :k, now() + interval '1 minute', now(), now())",
        q=uuid4(),
        u=user.id,
        c=concept,
        k=uuid4().hex,
    )

    second = start(api, user, concept).json()
    assert first_ids.isdisjoint({q["id"] for q in second["questions"]})


def test_a_concept_with_too_few_checked_questions_is_preparing_until_it_has_three(
    api: Api,
) -> None:
    user = Harness(api).user(confirm=True)
    concept = concept_with(api, [])
    started = start(api, user, concept)
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["status"] == "preparing"
    assert body["questions"] == []
    fills = api.owner("SELECT count(*) AS n FROM question_fills WHERE concept_id = :c", c=concept)
    assert fills[0].n == 1

    still = read(api, user, body["id"]).json()
    assert still["status"] == "preparing"


def test_an_answer_that_does_not_fit_the_question_is_refused_and_writes_nothing(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept = concept_with(api, LEVELS[:3])
    body = start(api, user, concept).json()
    refused = answer(api, user, body["id"], body["questions"][0]["id"], 4)
    assert refused.status_code == 422
    assert refused.json()["code"] == "invalid_answer"
    assert evidence(api, user) == []


def test_an_unknown_concept_is_not_found(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    response = start(api, user, uuid4())
    assert response.status_code == 404
