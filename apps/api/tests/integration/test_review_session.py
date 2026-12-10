"""The review session through the real app: the order and cap of the session, reviews that are left
out, MCQ-only grading, the answer that reschedules a card, and the rules for repeats and for
reviews that are not due."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI

from tests.integration.conftest import Stack
from tests.integration.isolation import MADE_CONCEPTS, Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_map_stream import vector

pytestmark = pytest.mark.integration


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@contextmanager
def no_model(api: Api) -> Iterator[None]:
    """The app with no model configured: grading cannot run. The model comes back at the end, so
    the app shuts down as it started."""
    app = cast(FastAPI, api.client.app)
    gateway = app.state.gateway
    app.state.gateway = None
    try:
        yield
    finally:
        app.state.gateway = gateway


@pytest.fixture
def budgeted(stack: Stack) -> Iterator[Api]:
    """The app with budgets on (the hosted default), so the breaker and the monthly limit apply."""
    yield from harness_client(stack, feature_budgets="true")


def concept(api: Api, *, mcq: int = 1, free_text: bool = False) -> UUID:
    """A shared concept with checked questions: `mcq` multiple-choice ones (right answer 1) and
    optionally one free-text question. Each question names its own key point."""
    new = uuid4()
    MADE_CONCEPTS.append(new)
    api.owner(
        "INSERT INTO concepts (id, name, description, embedding, created_at)"
        " VALUES (:id, :n, 'About it', CAST(:v AS vector), now())",
        id=new,
        n=f"Review {new.hex[:8]}",
        v=vector(),
    )
    levels = ["recall", "apply", "transfer"]
    for index in range(mcq):
        api.owner(
            "INSERT INTO questions (id, concept_id, status, level, kind, stem, options,"
            " answer_index, rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
            " VALUES (:id, :c, 'checked', :level, 'mcq', :stem, CAST(:o AS jsonb), 1,"
            " CAST('[]' AS jsonb), ARRAY['kp_review'], 'question_generate@v1', 'fixture',"
            " now(), now())",
            id=uuid4(),
            c=new,
            level=levels[index % 3],
            stem=f"Review question {index}?",
            o='["a","b","c"]',
        )
    if free_text:
        api.owner(
            "INSERT INTO questions (id, concept_id, status, level, kind, stem, options,"
            " answer_index, rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
            " VALUES (:id, :c, 'checked', 'apply', 'free_text', 'Explain it.', NULL, NULL,"
            " CAST(:r AS jsonb), ARRAY['kp_review'], 'question_generate@v1', 'fixture',"
            " now(), now())",
            id=uuid4(),
            c=new,
            r='[{"key_point_id": "kp_review", "text": "It does the thing."}]',
        )
    return UUID(str(new))


def card(
    api: Api,
    user: User,
    concept_id: UUID,
    *,
    due_in_days: float,
    reviewed_days_ago: float = 30,
) -> None:
    """A review card for the user on the concept (written as the owner, as the learning rules
    would have written it): Learned, with stability 5 days, due `due_in_days` from now."""
    now = datetime.now(UTC)
    last = now - timedelta(days=reviewed_days_ago)
    api.owner(
        "INSERT INTO knowledge_states (user_id, concept_id, mastery, cleared, applied,"
        " once_learned, config_version, updated_seq, updated_at, stability_days, fsrs_difficulty,"
        " due_at, last_review, card_started_at)"
        " VALUES (:u, :c, 900000, false, true, true, 1, 1, now(), 5.0, 5.0, :due, :last, :started)",
        u=user.id,
        c=concept_id,
        due=now + timedelta(days=due_in_days),
        last=last,
        started=last - timedelta(days=1),
    )


def due_at(api: Api, user: User, concept_id: UUID) -> datetime:
    rows = api.owner(
        "SELECT due_at FROM knowledge_states WHERE user_id = :u AND concept_id = :c",
        u=user.id,
        c=concept_id,
    )
    return rows[0].due_at  # type: ignore[no-any-return]


def evidence(api: Api, user: User) -> list[Any]:
    return api.owner(
        "SELECT kind, passed, concept_id FROM evidence_events WHERE user_id = :u ORDER BY seq",
        u=user.id,
    )


def session(api: Api, user: User) -> dict[str, Any]:
    response = api.client.get("/v1/reviews", headers=user.headers())
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def answer(
    api: Api,
    user: User,
    concept_id: UUID,
    question_id: str,
    *,
    index: int | None = 1,
    text: str | None = None,
    key: str | None = None,
) -> Any:
    body: dict[str, Any] = {"idempotency_key": key or uuid4().hex}
    if index is not None:
        body["selected_index"] = index
    if text is not None:
        body["text"] = text
    return api.client.post(
        f"/v1/reviews/{concept_id}/questions/{question_id}/answer",
        json=body,
        headers=user.headers(),
    )


def test_the_session_serves_the_most_overdue_twenty_of_all_the_due_reviews(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    concepts = [concept(api) for _ in range(22)]
    for days_overdue, c in enumerate(concepts, start=1):
        card(api, user, c, due_in_days=-days_overdue)
    body = session(api, user)
    assert body["due_total"] == 22
    assert body["cap"] == 20
    assert len(body["items"]) == 20
    assert body["left_out"] == 0
    assert body["next_due_at"] is None
    served = [item["concept_id"] for item in body["items"]]
    assert served == [str(c) for c in reversed(concepts)][:20]  # the most overdue first
    first = body["items"][0]
    assert first["last_reviewed_days_ago"] == 30
    assert first["start_state"] == "fading"
    assert first["question"]["kind"] == "mcq"
    assert "answer_index" not in first["question"] and "rubric" not in first["question"]
    assert len(first["question"]["options"]) == 3


def test_a_due_review_with_no_checked_question_is_left_out_and_stays_due(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    ready = concept(api)
    bare = concept(api, mcq=0)
    card(api, user, ready, due_in_days=-2)
    card(api, user, bare, due_in_days=-3)
    body = session(api, user)
    assert body["due_total"] == 2
    assert [item["concept_id"] for item in body["items"]] == [str(ready)]
    assert body["left_out"] == 1
    summary = api.client.get("/v1/reviews/summary", headers=user.headers()).json()
    assert summary["due"] == 2  # left out, not done: still due


def test_nothing_due_says_when_the_next_review_is(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    c = concept(api)
    card(api, user, c, due_in_days=6)
    body = session(api, user)
    assert body["due_total"] == 0
    assert body["items"] == []
    assert body["next_due_at"] is not None
    summary = api.client.get("/v1/reviews/summary", headers=user.headers()).json()
    assert summary == {"due": 0, "next_due_at": body["next_due_at"]}


def test_without_a_model_only_multiple_choice_questions_are_served(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    mixed = concept(api, free_text=True)
    only_free = concept(api, mcq=0, free_text=True)
    card(api, user, mixed, due_in_days=-1)
    card(api, user, only_free, due_in_days=-2)
    with no_model(api):
        body = session(api, user)
    assert body["grading_available"] is False
    assert body["grading_resets_on"] is None
    assert [item["question"]["kind"] for item in body["items"]] == ["mcq"]
    assert body["left_out"] == 1


def test_a_refused_breaker_serves_only_multiple_choice_and_names_the_reset_day(
    budgeted: Api, stack: Stack
) -> None:
    api = budgeted
    user = Harness(api).user(confirm=True)
    mixed = concept(api, free_text=True)
    card(api, user, mixed, due_in_days=-1)
    # Today's settled spend is above the instance limit, so the breaker is open.
    today = datetime.now(UTC).date()
    api.owner(
        "INSERT INTO instance_settings (id, breaker_limit_musd, updated_at)"
        " VALUES (1, 1, now()) ON CONFLICT (id) DO UPDATE"
        " SET breaker_limit_musd = 1, updated_at = now()"
    )
    api.owner(
        "INSERT INTO budget_daily_totals (day, settled_musd, reserved_musd, updated_at)"
        " VALUES (:d, 5, 0, now()) ON CONFLICT (day) DO UPDATE SET settled_musd = 5",
        d=today,
    )
    try:
        body = session(api, user)
    finally:
        api.owner("DELETE FROM budget_daily_totals WHERE day = :d", d=today)
        api.owner("UPDATE instance_settings SET breaker_limit_musd = NULL WHERE id = 1")
    assert body["grading_available"] is False
    assert body["grading_resets_on"] is not None
    assert [item["question"]["kind"] for item in body["items"]] == ["mcq"]


def test_grading_is_available_while_the_breaker_is_closed(budgeted: Api) -> None:
    user = Harness(budgeted).user(confirm=True)
    card(budgeted, user, concept(budgeted, mcq=0, free_text=True), due_in_days=-1)
    body = session(budgeted, user)
    assert body["grading_available"] is True
    assert body["grading_resets_on"] is None
    assert [item["question"]["kind"] for item in body["items"]] == ["free_text"]


def test_a_correct_answer_reschedules_the_card_and_is_recorded_as_a_review(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    c = concept(api)
    card(api, user, c, due_in_days=-10)
    before = due_at(api, user, c)
    item = session(api, user)["items"][0]
    response = answer(api, user, c, item["question"]["id"], index=1)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "graded"
    assert body["passed"] is True
    assert body["state"] == "learned"
    assert due_at(api, user, c) > before
    assert [(e.kind, e.passed) for e in evidence(api, user)] == [("review", True)]
    assert session(api, user)["due_total"] == 0


def test_a_wrong_answer_is_a_recorded_lapse_and_the_card_is_due_again(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    c = concept(api)
    card(api, user, c, due_in_days=-10)
    item = session(api, user)["items"][0]
    response = answer(api, user, c, item["question"]["id"], index=0)
    assert response.status_code == 200, response.text
    assert response.json()["passed"] is False
    assert [(e.kind, e.passed) for e in evidence(api, user)] == [("review", False)]
    assert due_at(api, user, c) < datetime.now(UTC) + timedelta(days=2)


def test_a_repeated_answer_returns_the_first_result_and_writes_nothing(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    c = concept(api)
    card(api, user, c, due_in_days=-10)
    question = session(api, user)["items"][0]["question"]["id"]
    key = uuid4().hex
    first = answer(api, user, c, question, index=1, key=key).json()
    again = answer(api, user, c, question, index=0, key=key)
    assert again.status_code == 200, again.text
    assert again.json() == first
    assert len(evidence(api, user)) == 1


def test_a_review_that_is_not_due_is_refused_and_writes_nothing(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    c = concept(api)
    card(api, user, c, due_in_days=3)
    question = api.owner(
        "SELECT id FROM questions WHERE concept_id = :c AND status = 'checked'", c=c
    )[0].id
    response = answer(api, user, c, str(question), index=1)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "review_not_due"
    assert evidence(api, user) == []


def test_a_question_of_another_concept_is_not_found(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    due_one = concept(api)
    other = concept(api)
    card(api, user, due_one, due_in_days=-1)
    other_question = api.owner(
        "SELECT id FROM questions WHERE concept_id = :c AND status = 'checked'", c=other
    )[0].id
    response = answer(api, user, due_one, str(other_question), index=1)
    assert response.status_code == 404, response.text
    assert evidence(api, user) == []


def test_free_text_without_a_model_is_refused_and_nothing_is_written(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    c = concept(api, mcq=0, free_text=True)
    card(api, user, c, due_in_days=-1)
    question = api.owner(
        "SELECT id FROM questions WHERE concept_id = :c AND kind = 'free_text'", c=c
    )[0].id
    with no_model(api):
        response = answer(api, user, c, str(question), index=None, text="It does the thing.")
    assert response.status_code == 503, response.text
    assert response.json()["code"] == "grader_unavailable"
    assert evidence(api, user) == []


@contextmanager
def breaker_open(api: Api) -> Iterator[None]:
    """Trip the instance breaker for today (a settled spend over a limit of 1), then reset it."""
    today = datetime.now(UTC).date()
    api.owner(
        "INSERT INTO instance_settings (id, breaker_limit_musd, updated_at)"
        " VALUES (1, 1, now()) ON CONFLICT (id) DO UPDATE"
        " SET breaker_limit_musd = 1, updated_at = now()"
    )
    api.owner(
        "INSERT INTO budget_daily_totals (day, settled_musd, reserved_musd, updated_at)"
        " VALUES (:d, 5, 0, now()) ON CONFLICT (day) DO UPDATE SET settled_musd = 5",
        d=today,
    )
    try:
        yield
    finally:
        api.owner("DELETE FROM budget_daily_totals WHERE day = :d", d=today)
        api.owner("UPDATE instance_settings SET breaker_limit_musd = NULL WHERE id = 1")


def test_a_free_text_review_the_breaker_refuses_waits_as_a_pending_review(budgeted: Api) -> None:
    api = budgeted
    user = Harness(api).user(confirm=True)
    c = concept(api, mcq=0, free_text=True)
    card(api, user, c, due_in_days=-1)
    question = api.owner(
        "SELECT id FROM questions WHERE concept_id = :c AND kind = 'free_text'", c=c
    )[0].id
    with breaker_open(api):
        response = answer(api, user, c, str(question), index=None, text="It does the thing.")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "pending"
    pending = api.owner("SELECT evidence, status FROM pending_grades WHERE user_id = :u", u=user.id)
    assert [(p.evidence, p.status) for p in pending] == [("review", "pending")]
    assert evidence(api, user) == []
    assert due_at(api, user, c) < datetime.now(UTC)  # still due: nothing was graded


def test_an_unknown_concept_is_not_found(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    response = answer(api, user, uuid4(), str(uuid4()), index=1)
    assert response.status_code == 404, response.text
    assert evidence(api, user) == []


def test_a_second_review_waits_while_the_first_one_is_still_pending(budgeted: Api) -> None:
    api = budgeted
    user = Harness(api).user(confirm=True)
    c = concept(api, mcq=1, free_text=True)
    card(api, user, c, due_in_days=-1)
    free_text = api.owner(
        "SELECT id FROM questions WHERE concept_id = :c AND kind = 'free_text'", c=c
    )[0].id
    mcq = api.owner("SELECT id FROM questions WHERE concept_id = :c AND kind = 'mcq'", c=c)[0].id
    with breaker_open(api):
        first = answer(api, user, c, str(free_text), index=None, text="It does the thing.")
    assert first.json()["status"] == "pending", first.text
    # The breaker is closed again, but the first review is not graded yet: the card is still due,
    # so a second review must not reschedule it ahead of the first.
    second = answer(api, user, c, str(mcq), index=1)
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "review_not_due"
    assert evidence(api, user) == []
