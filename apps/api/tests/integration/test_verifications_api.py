"""The "I know this" / "I don't know this" lifecycle through the real app: the self-report keeps
the state, the verification asks two checked questions, answers go through the answers route, and
leaving it drops it with no state change."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.integration.conftest import Stack
from tests.integration.isolation import MADE_CONCEPTS, Harness, User, harness_client
from tests.integration.test_answers_api import new_question
from tests.integration.test_identity import Api

pytestmark = pytest.mark.integration


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def concept_with(api: Api, questions: int) -> tuple[UUID, list[UUID]]:
    """A shared concept with `questions` checked MCQs (right answer: index 1)."""
    first = new_question(api)
    concept = api.owner("SELECT concept_id FROM questions WHERE id = :q", q=first)[0].concept_id
    ids = [first] if questions else []
    if not questions:
        api.owner("DELETE FROM questions WHERE id = :q", q=first)
    for _ in range(1, questions):
        qid = uuid4()
        api.owner(
            "INSERT INTO questions (id, concept_id, status, level, kind, stem, options,"
            " answer_index, rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
            " VALUES (:id, :c, 'checked', 'apply', 'mcq', 'More?',"
            " CAST('[\"a\",\"b\",\"c\"]' AS jsonb), 1, CAST('[]' AS jsonb), ARRAY['kp_outer'],"
            " 'question_generate@v1', 'fixture', now(), now())",
            id=qid,
            c=concept,
        )
        ids.append(qid)
    return UUID(str(concept)), ids


def know(api: Api, user: User, concept: UUID, **body: Any) -> Any:
    body.setdefault("idempotency_key", uuid4().hex)
    return api.client.post(f"/v1/concepts/{concept}/know", json=body, headers=user.headers())


def dont_know(api: Api, user: User, concept: UUID, key: str | None = None) -> Any:
    return api.client.post(
        f"/v1/concepts/{concept}/dont-know",
        json={"idempotency_key": key or uuid4().hex},
        headers=user.headers(),
    )


def answer(api: Api, user: User, question: str | UUID, index: int) -> Any:
    return api.client.post(
        f"/v1/questions/{question}/answers",
        json={"idempotency_key": uuid4().hex, "selected_index": index},
        headers=user.headers(),
    )


def known(api: Api, user: User, concept: UUID) -> bool:
    """Whether the learner's stored mastery on the concept is at least a medium step (0.6): one
    checked pass gives that. A self-report alone gives 0.1, which is not known."""
    rows = api.owner(
        "SELECT mastery FROM knowledge_states WHERE user_id = :u AND concept_id = :c",
        u=user.id,
        c=concept,
    )
    return bool(rows) and rows[0].mastery >= 600_000


def kinds(api: Api, user: User) -> list[str]:
    rows = api.owner("SELECT kind FROM evidence_events WHERE user_id = :u ORDER BY seq", u=user.id)
    return [r.kind for r in rows]


def test_i_know_this_records_a_self_report_and_asks_two_questions_without_changing_state(
    api: Api,
) -> None:
    user = Harness(api).user(confirm=True)
    concept, _ = concept_with(api, 2)
    started = know(api, user, concept)
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["status"] == "verifying"
    assert body["chip"] == "Verifying"
    assert len(body["questions"]) == 2
    assert all("answer_index" not in q and "rubric" not in q for q in body["questions"])
    assert kinds(api, user) == ["self_report"]
    assert not known(api, user, concept)


def test_the_same_key_returns_the_first_verification(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept, _ = concept_with(api, 2)
    first = know(api, user, concept, idempotency_key="the-same-key")
    second = know(api, user, concept, idempotency_key="the-same-key")
    assert second.json()["id"] == first.json()["id"]
    assert kinds(api, user) == ["self_report"]


def test_answers_complete_the_verification_and_a_pass_makes_the_concept_known(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept, _ = concept_with(api, 2)
    body = know(api, user, concept).json()
    for q in body["questions"]:
        assert answer(api, user, q["id"], 1).json()["passed"] is True
    done = api.client.get(f"/v1/verifications/{body['id']}", headers=user.headers()).json()
    assert done["status"] == "done"
    assert done["chip"] is None
    assert all(q["answered"] for q in done["questions"])
    assert known(api, user, concept)
    assert kinds(api, user) == ["self_report", "check_answer", "check_answer"]


def test_a_wrong_answer_leaves_the_state_unchanged(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept, _ = concept_with(api, 2)
    body = know(api, user, concept).json()
    for q in body["questions"]:
        assert answer(api, user, q["id"], 0).json()["passed"] is False
    assert not known(api, user, concept)


def test_without_checked_questions_the_verification_prepares_then_verifies(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept, _ = concept_with(api, 0)
    started = know(api, user, concept)
    assert started.json()["status"] == "preparing"
    assert started.json()["chip"] == "Preparing questions"
    assert started.json()["questions"] == []
    fills = api.owner("SELECT count(*) AS n FROM question_fills WHERE concept_id = :c", c=concept)
    assert fills[0].n == 1
    still = api.client.get(f"/v1/verifications/{started.json()['id']}", headers=user.headers())
    assert still.json()["status"] == "preparing"
    for _ in range(2):  # the fill lands: two checked questions appear
        api.owner(
            "INSERT INTO questions (id, concept_id, status, level, kind, stem, options,"
            " answer_index, rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
            " VALUES (:id, :c, 'checked', 'recall', 'mcq', 'New?', CAST('[\"a\",\"b\"]' AS jsonb),"
            " 1, CAST('[]' AS jsonb), ARRAY['kp_x'], 'question_generate@v1', 'fixture',"
            " now(), now())",
            id=uuid4(),
            c=concept,
        )
    ready = api.client.get(f"/v1/verifications/{started.json()['id']}", headers=user.headers())
    assert ready.json()["status"] == "verifying"
    assert ready.json()["chip"] == "Verifying"
    assert len(ready.json()["questions"]) == 2


def test_i_dont_know_this_puts_a_known_concept_back_on_the_path_at_once(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept, [only] = concept_with(api, 1)
    assert answer(api, user, only, 1).json()["passed"] is True
    assert known(api, user, concept)
    result = dont_know(api, user, concept)
    assert result.status_code == 200, result.text
    assert result.json() == {"concept_id": str(concept), "state": "unknown"}
    assert not known(api, user, concept)
    assert kinds(api, user)[-1] == "self_report"
    assert answer(api, user, only, 1).json()["passed"] is True  # a later pass restores it
    assert known(api, user, concept)


def test_i_dont_know_this_ends_an_open_verification(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept, _ = concept_with(api, 2)
    body = know(api, user, concept).json()
    dont_know(api, user, concept)
    after = api.client.get(f"/v1/verifications/{body['id']}", headers=user.headers())
    assert after.json()["status"] == "dropped"


def test_skip_check_drops_the_verification_and_changes_no_state(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept, _ = concept_with(api, 2)
    body = know(api, user, concept).json()
    dropped = api.client.delete(f"/v1/verifications/{body['id']}", headers=user.headers())
    assert dropped.status_code == 200
    assert dropped.json()["status"] == "dropped"
    again = api.client.delete(f"/v1/verifications/{body['id']}", headers=user.headers())
    assert again.json()["status"] == "dropped"
    assert not known(api, user, concept)
    assert kinds(api, user) == ["self_report"]


def test_a_verification_left_idle_is_dropped_when_read(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept, _ = concept_with(api, 2)
    body = know(api, user, concept).json()
    api.owner(
        "UPDATE verifications SET updated_at = now() - interval '31 minutes' WHERE id = :i",
        i=UUID(body["id"]),
    )
    back = api.client.get(f"/v1/verifications/{body['id']}", headers=user.headers())
    assert back.json()["status"] == "dropped"
    assert not known(api, user, concept)


def test_starting_again_drops_the_earlier_verification_and_picks_other_questions(
    api: Api,
) -> None:
    user = Harness(api).user(confirm=True)
    concept, _ = concept_with(api, 4)
    first = know(api, user, concept).json()
    second = know(api, user, concept).json()
    assert second["id"] != first["id"]
    old = api.client.get(f"/v1/verifications/{first['id']}", headers=user.headers())
    assert old.json()["status"] == "dropped"
    assert {q["id"] for q in first["questions"]}.isdisjoint(q["id"] for q in second["questions"])


def test_unknown_concepts_and_other_users_are_404(api: Api) -> None:
    harness = Harness(api)
    a, b = harness.user(confirm=True), harness.user(confirm=True)
    concept, _ = concept_with(api, 2)
    assert know(api, a, uuid4()).json()["code"] == "not_found"
    assert dont_know(api, a, uuid4()).json()["code"] == "not_found"
    body = know(api, a, concept).json()
    assert api.client.get(f"/v1/verifications/{body['id']}", headers=b.headers()).status_code == 404
    assert (
        api.client.delete(f"/v1/verifications/{body['id']}", headers=b.headers()).status_code == 404
    )


def test_an_unconfirmed_address_cannot_self_report(api: Api) -> None:
    user = Harness(api).user(confirm=False)
    concept, _ = concept_with(api, 2)
    assert know(api, user, concept).json()["code"] == "email_not_confirmed"
    assert dont_know(api, user, concept).json()["code"] == "email_not_confirmed"
    assert kinds(api, user) == []  # nothing was recorded
    assert MADE_CONCEPTS


def test_one_key_works_for_know_and_dont_know_separately(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept, [only] = concept_with(api, 1)
    assert answer(api, user, only, 1).json()["passed"] is True
    assert known(api, user, concept)
    shared = "one-key-for-both"
    assert know(api, user, concept, idempotency_key=shared).status_code == 200
    assert dont_know(api, user, concept, shared).json()["state"] == "unknown"
    assert not known(api, user, concept)


def test_a_replayed_dont_know_does_not_end_a_newer_verification(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept, _ = concept_with(api, 2)
    dont_know(api, user, concept, "replayed-key")
    newer = know(api, user, concept).json()
    assert dont_know(api, user, concept, "replayed-key").json()["state"] == "unknown"
    still = api.client.get(f"/v1/verifications/{newer['id']}", headers=user.headers())
    assert still.json()["status"] == "verifying"
    assert kinds(api, user).count("self_report") == 2  # the replay wrote nothing


def test_a_key_used_for_one_concept_is_not_a_verification_of_another(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    first, _ = concept_with(api, 2)
    second, _ = concept_with(api, 2)
    assert know(api, user, first, idempotency_key="key-for-first").status_code == 200
    again = know(api, user, second, idempotency_key="key-for-first")
    assert again.json()["code"] == "not_found"


def test_a_learner_who_keeps_answering_is_not_dropped_as_idle(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept, _ = concept_with(api, 2)
    body = know(api, user, concept).json()
    api.owner(
        "UPDATE verifications SET created_at = now() - interval '40 minutes',"
        " updated_at = now() - interval '40 minutes' WHERE id = :i",
        i=UUID(body["id"]),
    )
    assert answer(api, user, body["questions"][0]["id"], 1).json()["passed"] is True
    back = api.client.get(f"/v1/verifications/{body['id']}", headers=user.headers())
    assert back.json()["status"] == "verifying"  # the answer just now is activity


def test_answers_given_before_the_verification_do_not_count_for_it(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concept, ids = concept_with(api, 2)
    for q in ids:
        assert answer(api, user, q, 1).json()["passed"] is True
    body = know(api, user, concept).json()
    assert body["status"] == "verifying"
    assert not any(q["answered"] for q in body["questions"])
    back = api.client.get(f"/v1/verifications/{body['id']}", headers=user.headers())
    assert back.json()["status"] == "verifying"
