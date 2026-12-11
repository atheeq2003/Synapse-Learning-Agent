"""The relate callout of a tutor reply, through the real app with the fixture adapters: the stream
announces `msg.relate` with a message of the learner's own, the callout is read back with the
reply, and a callout the learner calls not helpful is never shown or used again for that concept.

The plan is made by the planner job (scripted answers), the reply by the tutor route (scripted
reply). Another learner can neither rate the callout nor see it.
"""

import random
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest

from synapse.platform.embedder import EMBEDDING_DIM
from synapse.tutor.relate.graph import BRIDGE, CHOOSE, JUDGE
from tests.integration import test_relate_finder as finder
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_probes_api import concept
from tests.integration.test_relate_finder import anchor_for, fill_up_learned, target
from tests.integration.test_relate_planner import (
    GOOD,
    Scripted,
    bridge,
    familiar,
    pick,
    request_plan,
    rubric,
    run_plan,
)
from tests.integration.test_tutor_api import Tutor, events, open_thread, send, use
from tests.integration.topic_fakes import unique

pytestmark = pytest.mark.integration

NEAR_BRIDGE = "Like Near, except it adds one step."
EMPTY_RELATE = '<data name="relate">\n\n</data>'


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture(autouse=True)
def own_plane(monkeypatch: pytest.MonkeyPatch) -> None:
    """Concepts of other tests share the database; each test gets its own two embedding axes."""
    axes = random.sample(range(1, EMBEDDING_DIM), 2)
    monkeypatch.setattr(finder, "PLANE", tuple(axes))


def plan_with_anchor(api: Api, stack: Stack, user: User, goal: UUID) -> tuple[UUID, UUID]:
    """A learner with three Learned concepts and a passed relate plan for `goal`. Returns the
    anchor concept and the learner's reply it was learned in."""
    near, reply = familiar(api, user, "Near", 0.9, seq=1)
    fill_up_learned(api, user, first_seq=2)
    adapter = Scripted({CHOOSE: [pick(near)], BRIDGE: [bridge(NEAR_BRIDGE)], JUDGE: [rubric(GOOD)]})
    plan_id = request_plan(stack, user, goal)
    assert plan_id is not None
    assert run_plan(stack, plan_id, adapter) == "done"
    return near, reply


def assistant_ids(api: Api, thread_id: str) -> list[UUID]:
    found = api.owner(
        "SELECT id FROM messages WHERE thread_id = :t AND role = 'assistant' ORDER BY seq",
        t=UUID(thread_id),
    )
    return [row.id for row in found]


def learner_id(api: Api, thread_id: str) -> UUID:
    found = api.owner(
        "SELECT id FROM messages WHERE thread_id = :t AND role = 'user'", t=UUID(thread_id)
    )
    return UUID(str(found[0].id))


def thread_json(api: Api, user: User, thread_id: str) -> dict[str, Any]:
    response = api.client.get(f"/v1/threads/{thread_id}", headers=user.headers())
    assert response.status_code == 200, response.text
    return dict(response.json())


def last_reply(thread: dict[str, Any]) -> dict[str, Any]:
    reply: dict[str, Any] = [m for m in thread["messages"] if m["role"] == "assistant"][-1]
    return reply


def test_the_stream_announces_the_anchor_and_the_message_it_was_learned_in(
    api: Api, stack: Stack
) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    near, reply = plan_with_anchor(api, stack, user, goal)
    adapter = Tutor()
    use(api, adapter)
    thread = open_thread(api, user, goal)

    response = send(api, user, thread["id"], content="Explain it")

    assert response.status_code == 200
    seen = events(response)
    kinds = [name for name, _ in seen]
    assert kinds[:2] == ["msg.start", "msg.relate"] and kinds[-1] == "msg.done"
    relate = seen[1][1]
    assert relate["anchor_concept_id"] == str(near)
    assert relate["anchor_message_id"] == str(reply)
    assert relate["message_id"] == seen[0][1]["message_id"]
    # the anchor message is the learner's own, and the draft reaches the prompt as quoted data
    owner = api.owner("SELECT user_id FROM messages WHERE id = :id", id=reply)
    assert owner[0].user_id == user.id
    prompt = adapter.requests[0].messages[0].content
    assert '<data name="relate">' in prompt and NEAR_BRIDGE in prompt
    stored = api.owner(
        "SELECT relate_concept_id, relate_message_id FROM messages WHERE id = :id",
        id=UUID(relate["message_id"]),
    )
    assert (stored[0].relate_concept_id, stored[0].relate_message_id) == (near, reply)


def test_the_callout_is_read_back_with_the_reply(api: Api, stack: Stack) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    use(api, Tutor())
    near, reply = plan_with_anchor(api, stack, user, goal)
    thread = open_thread(api, user, goal)
    send(api, user, thread["id"], content="Explain it")

    callout = last_reply(thread_json(api, user, thread["id"]))["relate"]

    assert callout["concept_id"] == str(near)
    assert callout["message_id"] == str(reply)
    assert callout["concept_name"]
    assert callout["topic_id"] is None and callout["topic_name"] is None  # no topic of theirs


def test_a_thread_without_a_plan_explains_as_normal(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    adapter = Tutor()
    use(api, adapter)
    thread = open_thread(api, user, concept(api, unique("Plain")))

    response = send(api, user, thread["id"], content="Explain it")

    kinds = [name for name, _ in events(response)]
    assert "msg.relate" not in kinds and kinds[-1] == "msg.done"
    assert EMPTY_RELATE in adapter.requests[0].messages[0].content
    assert last_reply(thread_json(api, user, thread["id"]))["relate"] is None


def test_not_helpful_hides_the_callout_and_the_anchor_is_not_used_again(
    api: Api, stack: Stack
) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    plan_with_anchor(api, stack, user, goal)
    adapter = Tutor()
    use(api, adapter)
    thread = open_thread(api, user, goal)
    send(api, user, thread["id"], content="Explain it")
    reply_id = assistant_ids(api, thread["id"])[-1]

    response = api.client.post(
        f"/v1/messages/{reply_id}/relate-feedback",
        json={"idempotency_key": uuid4().hex},
        headers=user.headers(),
    )

    assert response.status_code == 204
    assert last_reply(thread_json(api, user, thread["id"]))["relate"] is None
    assert anchor_for(api, user, goal) is None  # the finder no longer offers it
    # The next reply is explained as normal: no callout event, an empty relate block.
    adapter.requests.clear()
    kinds = [name for name, _ in events(send(api, user, thread["id"], content="Again"))]
    assert "msg.relate" not in kinds and kinds[-1] == "msg.done"
    assert EMPTY_RELATE in adapter.requests[0].messages[0].content


def test_removing_the_learned_message_clears_the_link_and_keeps_the_reply(
    api: Api, stack: Stack
) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    _, reply = plan_with_anchor(api, stack, user, goal)
    use(api, Tutor())
    thread = open_thread(api, user, goal)
    send(api, user, thread["id"], content="Explain it")
    reply_id = assistant_ids(api, thread["id"])[-1]

    # The learner's message the callout names is removed (its plan goes with it): the delete must
    # succeed, and the reply keeps its text with no callout.
    api.owner("DELETE FROM messages WHERE id = :id", id=reply)

    kept = api.owner("SELECT relate_message_id FROM messages WHERE id = :id", id=reply_id)
    assert kept[0].relate_message_id is None
    assert last_reply(thread_json(api, user, thread["id"]))["relate"] is None
    gone = api.client.post(
        f"/v1/messages/{reply_id}/relate-feedback",
        json={"idempotency_key": uuid4().hex},
        headers=user.headers(),
    )
    assert (gone.status_code, gone.json()["code"]) == (404, "not_found")


def test_feedback_needs_the_learners_own_reply_with_a_callout(api: Api, stack: Stack) -> None:
    user = Harness(api).user(confirm=True)
    other = Harness(api).user(confirm=True)
    goal = target(api)
    use(api, Tutor())
    plan_with_anchor(api, stack, user, goal)
    thread = open_thread(api, user, goal)
    send(api, user, thread["id"], content="Explain it")
    body = {"idempotency_key": uuid4().hex}

    # The learner's own message has no callout, and an unknown id is not found.
    for message_id in (learner_id(api, thread["id"]), uuid4()):
        response = api.client.post(
            f"/v1/messages/{message_id}/relate-feedback", json=body, headers=user.headers()
        )
        assert (response.status_code, response.json()["code"]) == (404, "not_found")
    # Another learner cannot rate this reply's callout.
    refused = api.client.post(
        f"/v1/messages/{assistant_ids(api, thread['id'])[-1]}/relate-feedback",
        json=body,
        headers=other.headers(),
    )
    assert (refused.status_code, refused.json()["code"]) == (404, "not_found")


def test_another_learner_cannot_open_the_anchor_message(api: Api, stack: Stack) -> None:
    user = Harness(api).user(confirm=True)
    other = Harness(api).user(confirm=True)
    goal = target(api)
    use(api, Tutor())
    near, reply = plan_with_anchor(api, stack, user, goal)
    thread = open_thread(api, user, goal)
    send(api, user, thread["id"], content="Explain it")

    # The thread that holds the anchor message is not theirs to read.
    assert api.client.get(f"/v1/threads/{thread['id']}", headers=other.headers()).status_code == 404
    # Opening the anchor concept gives them their own, empty thread, never the learner's reply.
    theirs = open_thread(api, other, near)
    assert theirs["messages"] == []
    assert (
        str(reply)
        not in api.client.get(f"/v1/threads/{theirs['id']}", headers=other.headers()).text
    )
