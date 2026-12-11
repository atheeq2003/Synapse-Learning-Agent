"""The weak-prerequisite refresh through the real app: which prerequisite is offered, that a
prerequisite never Learned is not, that the earliest on the path comes first, that the refresh
review's answer is evidence on the prerequisite, and that looking at the offer or skipping it writes
nothing."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.integration.conftest import Stack
from tests.integration.isolation import MADE_CONCEPTS, Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_review_session import (
    answer,
    card,
    concept,
    due_at,
    evidence,
    no_model,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def edge(api: Api, prerequisite: UUID, dependent: UUID) -> None:
    """A `prerequisite_of` edge, written as the owner (the graph's writes are not under test)."""
    api.owner(
        "INSERT INTO edges (id, src_id, dst_id, type, created_at)"
        " VALUES (:id, :s, :d, 'prerequisite_of', now())",
        id=uuid4(),
        s=prerequisite,
        d=dependent,
    )


def knowledge(api: Api, user: User, concept_id: UUID, *, mastery: int, once_learned: bool) -> None:
    """A knowledge row with no review card (so the concept never fades)."""
    api.owner(
        "INSERT INTO knowledge_states (user_id, concept_id, mastery, cleared, applied,"
        " once_learned, config_version, updated_seq, updated_at)"
        " VALUES (:u, :c, :m, false, false, :o, 1, 1, now())",
        u=user.id,
        c=concept_id,
        m=mastery,
        o=once_learned,
    )
    MADE_CONCEPTS.append(concept_id)


def offer(api: Api, user: User, concept_id: UUID) -> dict[str, Any]:
    response = api.client.get(f"/v1/concepts/{concept_id}/refresh-offer", headers=user.headers())
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def review(api: Api, user: User, prerequisite: UUID) -> dict[str, Any]:
    response = api.client.get(f"/v1/concepts/{prerequisite}/refresh-review", headers=user.headers())
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_a_fading_prerequisite_is_offered_with_its_state(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    prerequisite, dependent = concept(api), concept(api)
    edge(api, prerequisite, dependent)
    card(api, user, prerequisite, due_in_days=-20, reviewed_days_ago=30)
    found = offer(api, user, dependent)["offer"]
    assert found is not None
    assert found["concept_id"] == str(prerequisite)
    assert found["name"].startswith("Review ")
    assert found["state"] == "fading"


def test_a_concept_with_nothing_weak_before_it_offers_nothing(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    dependent = concept(api)
    assert offer(api, user, dependent) == {"offer": None}
    fresh, needs_fresh = concept(api), concept(api)
    edge(api, fresh, needs_fresh)
    card(api, user, fresh, due_in_days=4, reviewed_days_ago=1)
    assert offer(api, user, needs_fresh) == {"offer": None}


def test_a_prerequisite_never_learned_is_not_offered(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    prerequisite, dependent = concept(api), concept(api)
    edge(api, prerequisite, dependent)
    knowledge(api, user, prerequisite, mastery=400_000, once_learned=False)
    assert offer(api, user, dependent) == {"offer": None}


def test_a_learned_prerequisite_below_the_threshold_without_a_due_review_is_not_offered(
    api: Api,
) -> None:
    user = Harness(api).user(confirm=True)
    prerequisite, dependent = concept(api), concept(api)
    edge(api, prerequisite, dependent)
    knowledge(api, user, prerequisite, mastery=400_000, once_learned=True)
    assert offer(api, user, dependent) == {"offer": None}


def test_the_earliest_weak_prerequisite_on_the_path_is_offered(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    first, second, dependent = concept(api), concept(api), concept(api)
    edge(api, first, second)
    edge(api, second, dependent)
    edge(api, first, dependent)
    card(api, user, first, due_in_days=-20, reviewed_days_ago=30)
    card(api, user, second, due_in_days=-10, reviewed_days_ago=30)
    found = offer(api, user, dependent)["offer"]
    assert found is not None and found["concept_id"] == str(first)


def test_a_weak_prerequisite_with_no_question_to_serve_is_not_offered(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    prerequisite, dependent = concept(api, mcq=0), concept(api)
    edge(api, prerequisite, dependent)
    card(api, user, prerequisite, due_in_days=-20, reviewed_days_ago=30)
    assert offer(api, user, dependent) == {"offer": None}


def test_the_refresh_review_is_the_prerequisites_one_question_and_its_answer_is_evidence(
    api: Api,
) -> None:
    user = Harness(api).user(confirm=True)
    prerequisite, dependent = concept(api), concept(api)
    edge(api, prerequisite, dependent)
    card(api, user, prerequisite, due_in_days=-20, reviewed_days_ago=30)
    before = due_at(api, user, prerequisite)

    found = review(api, user, prerequisite)
    assert found["grading_available"] is True
    item = found["item"]
    assert item is not None
    assert item["concept_id"] == str(prerequisite)
    assert item["question"]["kind"] == "mcq"
    assert "answer_index" not in item["question"]

    done = answer(api, user, prerequisite, item["question"]["id"], index=1)
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "graded"
    assert done.json()["passed"] is True
    assert ("review", True, prerequisite) in [
        (row.kind, row.passed, row.concept_id) for row in evidence(api, user)
    ]
    assert due_at(api, user, prerequisite) > before

    # The card is rescheduled, so the refresh is over and the concept is not offered again.
    assert review(api, user, prerequisite)["item"] is None
    assert offer(api, user, dependent)["offer"] is None


def test_looking_at_the_offer_or_skipping_it_writes_nothing(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    prerequisite, dependent = concept(api), concept(api)
    edge(api, prerequisite, dependent)
    card(api, user, prerequisite, due_in_days=-20, reviewed_days_ago=30)
    before_due = due_at(api, user, prerequisite)
    before_evidence = evidence(api, user)

    assert offer(api, user, dependent)["offer"] is not None
    assert offer(api, user, dependent)["offer"] is not None
    assert review(api, user, prerequisite)["item"] is not None  # shown, then skipped

    assert evidence(api, user) == before_evidence
    assert due_at(api, user, prerequisite) == before_due
    assert offer(api, user, dependent)["offer"] is not None  # still offered next visit


def test_without_a_model_a_free_text_only_prerequisite_is_not_refreshed(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    prerequisite, dependent = concept(api, mcq=0, free_text=True), concept(api)
    edge(api, prerequisite, dependent)
    card(api, user, prerequisite, due_in_days=-20, reviewed_days_ago=30)
    with no_model(api):
        found = review(api, user, prerequisite)
        assert found == {"item": None, "grading_available": False, "grading_resets_on": None}
        assert offer(api, user, dependent) == {"offer": None}


def test_an_unknown_concept_is_not_found(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    missing = uuid4()
    offer_response = api.client.get(f"/v1/concepts/{missing}/refresh-offer", headers=user.headers())
    review_response = api.client.get(
        f"/v1/concepts/{missing}/refresh-review", headers=user.headers()
    )
    assert offer_response.status_code == 404
    assert review_response.status_code == 404
