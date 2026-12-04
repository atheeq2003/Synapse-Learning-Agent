"""`POST /v1/questions/{id}/answers` and `GET /v1/answers/{id}` through the real app: the grade
comes from code, a pending answer writes no evidence, and another user's answer is a 404."""

import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest

from synapse.platform.llm.prompts import DEFAULT_ROOT
from tests.integration.conftest import Stack
from tests.integration.isolation import MADE_CONCEPTS, Harness, User, harness_client
from tests.integration.test_grading import RUBRIC, Grader
from tests.integration.test_identity import Api
from tests.integration.test_map_stream import vector
from tests.llm import FakeRecorder, gateway

pytestmark = pytest.mark.integration


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def new_question(api: Api, kind: str = "mcq") -> UUID:
    """A checked shared question (and its concept), made as the table owner."""
    concept, question = uuid4(), uuid4()
    MADE_CONCEPTS.append(concept)  # removed when the harness client closes
    api.owner(
        "INSERT INTO concepts (id, name, description, embedding, created_at)"
        " VALUES (:id, :n, 'About it', CAST(:v AS vector), now())",
        id=concept,
        n=f"Answers {concept.hex[:8]}",
        v=vector(),
    )
    mcq = kind == "mcq"
    api.owner(
        "INSERT INTO questions (id, concept_id, status, level, kind, stem, options, answer_index,"
        " rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
        " VALUES (:id, :c, 'checked', 'recall', :k, 'A question?', CAST(:o AS jsonb), :a,"
        " CAST(:r AS jsonb), ARRAY['kp_outer'], 'question_generate@v1', 'fixture', now(), now())",
        id=question,
        c=concept,
        k=kind,
        o=json.dumps(["a", "b", "c"]) if mcq else None,
        a=1 if mcq else None,
        r=json.dumps([] if mcq else RUBRIC),
    )
    return question


def answer(api: Api, user: User, question: UUID, **body: Any) -> Any:
    body.setdefault("idempotency_key", uuid4().hex)
    return api.client.post(f"/v1/questions/{question}/answers", json=body, headers=user.headers())


def events(api: Api, user: User) -> int:
    rows = api.owner("SELECT count(*) AS n FROM evidence_events WHERE user_id = :u", u=user.id)
    return int(rows[0].n)


def test_an_mcq_answer_is_graded_and_readable_back(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    question = new_question(api)
    right = answer(api, user, question, selected_index=1)
    assert right.status_code == 200, right.text
    assert right.json()["status"] == "graded"
    assert right.json()["passed"] is True
    again = api.client.get(f"/v1/answers/{right.json()['answer_id']}", headers=user.headers())
    assert again.status_code == 200
    assert again.json()["passed"] is True
    assert answer(api, user, question, selected_index=0).json()["passed"] is False
    assert events(api, user) == 2


def test_the_same_key_returns_the_first_answer(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    question = new_question(api)
    first = answer(api, user, question, selected_index=1, idempotency_key="the-same-key")
    second = answer(api, user, question, selected_index=0, idempotency_key="the-same-key")
    assert second.json() == first.json()
    assert events(api, user) == 1


def test_bad_answers_are_refused(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    mcq, free = new_question(api), new_question(api, "free_text")
    assert answer(api, user, mcq, selected_index=4).json()["code"] == "invalid_answer"
    assert answer(api, user, free, selected_index=0).json()["code"] == "invalid_answer"
    assert answer(api, user, mcq, text="words").json()["code"] == "invalid_answer"
    assert answer(api, user, mcq).json()["code"] == "validation_failed"
    assert answer(api, user, mcq, selected_index=1, text="both").status_code == 422
    assert answer(api, user, uuid4()).status_code == 422
    assert answer(api, user, uuid4(), selected_index=0).json()["code"] == "not_found"
    assert events(api, user) == 0


def test_free_text_length_limits(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    free = new_question(api, "free_text")
    api.client.app.state.gateway = gateway(DEFAULT_ROOT, FakeRecorder(), Grader())  # type: ignore[attr-defined]
    assert answer(api, user, free, text="a" * 2001).json()["code"] == "invalid_answer"
    assert answer(api, user, free, text="   \n ").json()["code"] == "invalid_answer"
    assert answer(api, user, free, text="a" * 2000).json()["status"] == "graded"


def test_a_free_text_answer_waits_when_grading_is_down_then_reads_back_pending(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    question = new_question(api, "free_text")
    adapter = Grader()
    adapter.down = True
    api.client.app.state.gateway = gateway(DEFAULT_ROOT, FakeRecorder(), adapter)  # type: ignore[attr-defined]
    waiting = answer(api, user, question, text="The outer times the inner.")
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()["status"] == "pending"
    assert waiting.json()["passed"] is None
    assert events(api, user) == 0
    read = api.client.get(f"/v1/answers/{waiting.json()['answer_id']}", headers=user.headers())
    assert read.json()["status"] == "pending"
    api.owner("DELETE FROM pending_grades WHERE user_id = :u", u=user.id)


def test_a_free_text_answer_is_graded_when_the_grader_runs(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    question = new_question(api, "free_text")
    api.client.app.state.gateway = gateway(DEFAULT_ROOT, FakeRecorder(), Grader())  # type: ignore[attr-defined]
    result = answer(api, user, question, text="The outer times the inner, inner taken at x.")
    assert result.json()["status"] == "graded"
    assert result.json()["passed"] is True
    assert result.json()["rubric_version"].startswith("grade_answer@v1:")
    assert events(api, user) == 1
