"""The ask box's reads and the plan discard, on real Postgres: the daily allowance counts a
learner's own runs, a run's state is readable by its owner only, and a proposed plan can be
discarded (kept, never offered again) while an accepted one cannot.

The runs are started through the API and their plans stored by the planner run, as in the planner
tests. Nothing here writes evidence or state.
"""

from collections.abc import Iterator

import pytest

from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_agent_planner import (
    answer,
    days,
    learn,
    learner_with_map,
    plan_body,
    run_planner,
    start,
    stored_plans,
)
from tests.integration.test_identity import Api

pytestmark = pytest.mark.integration


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def user(api: Api) -> User:
    return Harness(api).user(confirm=True)


def test_the_allowance_is_available_and_counts_the_learners_own_runs(api: Api, user: User) -> None:
    before = api.client.get("/v1/agent/allowance", headers=user.headers())
    assert before.status_code == 200, before.text
    assert before.json()["available"] is True
    assert before.json()["runs_left"] == before.json()["max_runs"]
    start(api, user, "Learn derivatives", None)
    after = api.client.get("/v1/agent/allowance", headers=user.headers()).json()
    assert after["runs_left"] == before.json()["max_runs"] - 1


def test_a_run_state_is_the_owners_and_another_learner_gets_404(
    stack: Stack, api: Api, user: User
) -> None:
    other = Harness(api).user(confirm=True)
    run_id = start(api, user, "Learn derivatives", None)
    state = api.client.get(f"/v1/agent/runs/{run_id}", headers=user.headers())
    assert state.status_code == 200, state.text
    assert state.json()["run_id"] == run_id
    assert state.json()["plan_id"] is None
    assert api.client.get(f"/v1/agent/runs/{run_id}", headers=other.headers()).status_code == 404


def test_a_proposed_plan_can_be_discarded_and_is_never_offered_again(
    stack: Stack, api: Api, user: User
) -> None:
    _, derivative, _ = learner_with_map(api, user)
    run_id = start(api, user, "Learn derivatives", plan_body(1, 60))
    run_planner(stack, api, user, run_id, steps=[answer(days([learn(derivative)]))])
    [stored] = stored_plans(api, run_id)
    discarded = api.client.post(f"/v1/plans/{stored.id}/discard", headers=user.headers())
    assert discarded.status_code == 200, discarded.text
    assert discarded.json()["status"] == "discarded"
    again = api.client.post(f"/v1/plans/{stored.id}/discard", headers=user.headers())
    assert again.json()["status"] == "discarded"
    accept = api.client.post(f"/v1/plans/{stored.id}/accept", headers=user.headers())
    assert accept.json()["status"] == "discarded"
    assert api.client.get("/v1/plans/current", headers=user.headers()).json() is None


def test_an_accepted_plan_cannot_be_discarded(stack: Stack, api: Api, user: User) -> None:
    _, derivative, _ = learner_with_map(api, user)
    run_id = start(api, user, "Learn derivatives", plan_body(1, 60))
    run_planner(stack, api, user, run_id, steps=[answer(days([learn(derivative)]))])
    [stored] = stored_plans(api, run_id)
    api.client.post(f"/v1/plans/{stored.id}/accept", headers=user.headers())
    kept = api.client.post(f"/v1/plans/{stored.id}/discard", headers=user.headers())
    assert kept.status_code == 200
    assert kept.json()["status"] == "accepted"


def test_discarding_another_learners_plan_is_not_found(stack: Stack, api: Api, user: User) -> None:
    other = Harness(api).user(confirm=True)
    _, derivative, _ = learner_with_map(api, other)
    run_id = start(api, other, "Learn derivatives", plan_body(1, 60))
    run_planner(stack, api, other, run_id, steps=[answer(days([learn(derivative)]))])
    [stored] = stored_plans(api, run_id)
    response = api.client.post(f"/v1/plans/{stored.id}/discard", headers=user.headers())
    assert response.status_code == 404
