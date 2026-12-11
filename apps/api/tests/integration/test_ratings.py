"""Rating a tutor reply or one analogy in it: the route, the append-only rows, and what the tutor
sees next (an analogy rated not helpful is left out of the learner's later prompts)."""

from collections.abc import AsyncGenerator, Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError

from synapse.platform.llm.adapters.base import Chunk, LlmRequest
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_audit import run_as_app
from tests.integration.test_identity import Api
from tests.integration.test_probes_api import concept
from tests.integration.test_tutor_api import events, open_thread, send, use
from tests.integration.topic_fakes import unique

pytestmark = pytest.mark.integration

RECORD = "A loop is a record player: the same groove again and again."
WASHER = "A loop is a washing machine cycle: fill, spin, repeat."
REPLY = (
    "A loop repeats work.\n\n"
    f"```analogy:record-player\n{RECORD}\n```\n\n"
    f"```analogy:washer\n{WASHER}\n```\n\n"
    "Try a loop of three steps."
)


class Analogies(FixtureAdapter):
    def __init__(self) -> None:
        super().__init__({"tutor_reply@v5": REPLY})
        self.requests: list[LlmRequest] = []

    async def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
        self.requests.append(request)
        async for chunk in super().stream(request):
            yield chunk


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def rate(api: Api, user: User, message_id: str, rating: str, key: str, **extra: Any) -> Any:
    return api.client.post(
        f"/v1/messages/{message_id}/rating",
        json={"rating": rating, "idempotency_key": key, **extra},
        headers=user.headers(),
    )


def first_reply(
    api: Api, user: User, concept_id: UUID, adapter: Analogies | None = None
) -> tuple[Analogies, str, str]:
    adapter = adapter or Analogies()
    use(api, adapter)
    thread = open_thread(api, user, concept_id)
    response = send(api, user, thread["id"], content="Explain loops")
    assert events(response)[-1][0] == "msg.done"
    messages = api.client.get(f"/v1/threads/{thread['id']}", headers=user.headers()).json()
    reply = next(m for m in messages["messages"] if m["role"] == "assistant")
    return adapter, thread["id"], reply["id"]


def conversation_of_next_send(api: Api, user: User, adapter: Analogies, thread_id: str) -> str:
    response = send(api, user, thread_id, content="Another example please")
    assert events(response)[-1][0] == "msg.done"
    return adapter.requests[-1].messages[0].content


@pytest.fixture
def learner(api: Api) -> tuple[User, UUID]:
    return Harness(api).user(confirm=True), concept(api, unique("Loop"))


def test_an_unhelpful_analogy_is_left_out_of_the_next_prompt_and_a_helpful_one_stays(
    api: Api, learner: tuple[User, UUID]
) -> None:
    user, concept_id = learner
    adapter, thread_id, reply_id = first_reply(api, user, concept_id)
    first = adapter.requests[-1].messages[0].content
    assert RECORD not in first  # nothing earlier to show

    assert rate(api, user, reply_id, "not_helpful", "key-record-1", block_id="record-player")
    assert (
        rate(api, user, reply_id, "helpful", "key-washer-1", block_id="washer").status_code == 200
    )

    prompt = conversation_of_next_send(api, user, adapter, thread_id)
    assert RECORD not in prompt
    assert "analogy:record-player" not in prompt
    assert WASHER in prompt
    assert "A loop repeats work." in prompt and "Try a loop of three steps." in prompt
    # The stored reply is untouched: only the prompt is filtered.
    stored = api.owner("SELECT content FROM messages WHERE id = :i", i=UUID(reply_id))[0].content
    assert RECORD in stored


def test_a_newer_rating_wins_and_a_whole_message_rating_hides_nothing(
    api: Api, learner: tuple[User, UUID]
) -> None:
    user, concept_id = learner
    adapter, thread_id, reply_id = first_reply(api, user, concept_id)
    rate(api, user, reply_id, "not_helpful", "rating-key-1", block_id="record-player")
    rate(api, user, reply_id, "helpful", "rating-key-2", block_id="record-player")  # changed mind
    rate(api, user, reply_id, "not_helpful", "rating-key-3")  # the whole explanation
    prompt = conversation_of_next_send(api, user, adapter, thread_id)
    assert RECORD in prompt and WASHER in prompt
    rows = api.owner(
        "SELECT kind, payload FROM episodic_entries WHERE user_id = :u ORDER BY created_at, id",
        u=user.id,
    )
    assert [r.kind for r in rows] == ["rating"] * 3
    assert rows[1].payload == {"rating": "helpful", "block_id": "record-player"}
    assert rows[2].payload == {"rating": "not_helpful", "block_id": None}


def test_a_repeated_key_returns_the_first_rating_and_writes_nothing(
    api: Api, learner: tuple[User, UUID]
) -> None:
    user, concept_id = learner
    _, _, reply_id = first_reply(api, user, concept_id)
    first = rate(api, user, reply_id, "helpful", "same-key-1")
    again = rate(api, user, reply_id, "helpful", "same-key-1")
    assert first.json() == again.json() == {"rating": "helpful", "block_id": None}
    other_value = rate(api, user, reply_id, "not_helpful", "same-key-1")
    assert (other_value.status_code, other_value.json()["code"]) == (409, "idempotency_key_in_use")
    count = api.owner("SELECT count(*) AS n FROM episodic_entries WHERE user_id = :u", u=user.id)
    assert count[0].n == 1


def test_a_key_cannot_be_reused_for_another_message(api: Api, learner: tuple[User, UUID]) -> None:
    user, concept_id = learner
    _, thread_id, reply_id = first_reply(api, user, concept_id)
    send(api, user, thread_id, content="More")
    rows = api.owner(
        "SELECT id FROM messages WHERE thread_id = :t AND role = 'assistant' ORDER BY seq",
        t=UUID(thread_id),
    )
    assert rate(api, user, reply_id, "helpful", "shared-key-1").status_code == 200
    clash = rate(api, user, str(rows[1].id), "helpful", "shared-key-1")
    assert (clash.status_code, clash.json()["code"]) == (409, "idempotency_key_in_use")


def test_refusals(api: Api, learner: tuple[User, UUID]) -> None:
    user, concept_id = learner
    other = Harness(api).user(confirm=True)
    _, thread_id, reply_id = first_reply(api, user, concept_id)
    learner_message = api.owner(
        "SELECT id FROM messages WHERE thread_id = :t AND role = 'user'", t=UUID(thread_id)
    )[0].id

    assert rate(api, other, reply_id, "helpful", "other-key-1").status_code == 404
    assert rate(api, user, str(uuid4()), "helpful", "missing-key-1").status_code == 404
    assert rate(api, user, str(learner_message), "helpful", "learner-key-1").status_code == 404
    unknown = rate(api, user, reply_id, "helpful", "unknown-key-1", block_id="no-such")
    assert (unknown.status_code, unknown.json()["code"]) == (422, "unknown_block")
    assert rate(api, user, reply_id, "meh", "bad-value-1").status_code == 422
    assert rate(api, user, reply_id, "helpful", "k").status_code == 422  # key too short
    assert rate(api, user, reply_id, "helpful", "bad-id-key-1", block_id="A B").status_code == 422
    count = api.owner(
        "SELECT count(*) AS n FROM episodic_entries WHERE thread_id = :t", t=UUID(thread_id)
    )
    assert count[0].n == 0


def test_a_reply_that_is_not_finished_cannot_be_rated(api: Api, learner: tuple[User, UUID]) -> None:
    user, concept_id = learner
    thread = open_thread(api, user, concept_id)
    streaming, failed = uuid4(), uuid4()
    for message_id, status, code in ((streaming, "streaming", None), (failed, "failed", "boom")):
        api.owner(
            "INSERT INTO messages (id, thread_id, user_id, role, content, status, error_code,"
            " created_at, updated_at)"
            " VALUES (:id, :t, :u, 'assistant', '', :s, :c, now(), now())",
            id=message_id,
            t=UUID(thread["id"]),
            u=user.id,
            s=status,
            c=code,
        )
    for message_id in (streaming, failed):
        response = rate(api, user, str(message_id), "helpful", f"unfinished-{message_id.hex}")
        assert (response.status_code, response.json()["code"]) == (409, "message_not_finished")


def test_one_learners_rating_never_changes_another_learners_prompt(api: Api) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    concept_id = concept(api, unique("Loop"))
    adapter, thread_a, reply_a = first_reply(api, a, concept_id)
    _, thread_b, _ = first_reply(api, b, concept_id, adapter)
    rate(api, a, reply_a, "not_helpful", "a-rating-key-1", block_id="record-player")
    assert RECORD in conversation_of_next_send(api, b, adapter, thread_b)
    assert RECORD not in conversation_of_next_send(api, a, adapter, thread_a)


def test_the_app_role_can_add_but_never_change_or_remove_a_rating(
    api: Api, learner: tuple[User, UUID]
) -> None:
    user, concept_id = learner
    _, _, reply_id = first_reply(api, user, concept_id)
    rate(api, user, reply_id, "helpful", "append-only-1")
    for sql in (
        "UPDATE episodic_entries SET kind = 'rating'",
        "DELETE FROM episodic_entries",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            run_as_app(api, user.id, sql)
