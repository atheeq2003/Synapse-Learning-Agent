"""Two-user isolation harness: every served route says how it keeps users' data apart.

`REGISTRY` maps each served route (`METHOD`, path template) to one kind:

- `Owned`: a session route on one resource. User B asks for user A's resource and must get
  404 `not_found`, never 200 or 403.
- `OwnOnly`: a session route with no resource id (it acts on the caller's own data). Run as B,
  the response holds nothing of A's.
- `PreAuth`: no session needed. Run with B's cookies and B's own address or token (sign-in
  with A's address and a wrong password).
- `NoUserData`: reads no user data at all.
- `SharedId`: a session route keyed by a shared id (a concept), not by a resource of one user.
  A has data under that id; B asks with it and gets `status` and B's own (empty) view: nothing
  of A's in the response, A's data unchanged.

Fields: `Owned(factory, body=None)`, where `factory(api, a)` returns the path params of A's new
resource; `OwnOnly(status, body=None)`; `PreAuth(call, status, reason)`, where `call(api, a, b)`
makes the request; `NoUserData(reason, status=200)`; `SharedId(factory, status, hidden, body=None)`,
where `hidden` is text of A's that B's response must not hold. For example:

    ("GET", "/v1/topics/{topic_id}"): Owned(lambda api, a: {"topic_id": new_topic(api, a)}),

Every case also checks that A's rows, in `users` and in every table with `user_id` or
`owner_user_id`, are the same after B's call as before. A route missing from the registry
fails `test_every_route_is_in_the_registry`: a new route that touches user data needs an
entry (and for `Owned`, a factory that creates A's resource through the API).
"""

import asyncio
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

from synapse.http.app import create_app
from synapse.http.session import CSRF_COOKIE, CSRF_HEADER, SESSION_COOKIE
from synapse.identity.tokens import csrf_value
from synapse.learning.core.reminders import unsubscribe_token
from synapse.platform.email import FakeMailer
from synapse.platform.embedder import EMBEDDING_DIM
from synapse.platform.settings import APP_ROLE
from tests.integration import fake_oauth, topic_fakes
from tests.integration.conftest import EXPORT_DIR, Stack
from tests.integration.test_identity import EMAIL_SETTINGS, PASSWORD, Api, unique_email

# Secure cookies are sent back only over HTTPS.
BASE_URL: Final = "https://testserver"
WRONG_PASSWORD: Final = "not the right password"

Key = tuple[str, str]  # (METHOD, path template)

# What the fixture LLM says for any typed topic in the isolation runs: two meanings to pick from.
TWO_SENSES: Final = ("Transformer (neural network)", "Transformer (electrical device)")


@dataclass(frozen=True)
class User:
    id: UUID
    email: str
    token: str  # session cookie
    github_subject: str = ""  # the GitHub account linked to this user
    confirm_token: str | None = None  # set while the address is unconfirmed

    def headers(self) -> dict[str, str]:
        """Both cookies and the CSRF header, as the web app sends them."""
        csrf = csrf_value(self.token)
        return {
            "Cookie": f"{SESSION_COOKIE}={self.token}; {CSRF_COOKIE}={csrf}",
            CSRF_HEADER: csrf,
        }


@dataclass(frozen=True)
class Owned:
    """`factory(api, a)` creates A's resource through the API and returns the path params."""

    factory: Callable[[Api, User], dict[str, Any]]
    body: Mapping[str, Any] | None = None
    # True for a route that answers A with a redirect (a download link) instead of a body.
    redirects: bool = False


@dataclass(frozen=True)
class OwnOnly:
    status: int
    body: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class PreAuth:
    """`call(api, a, b)` makes the request with B's cookies and B's own address or token."""

    call: Callable[[Api, User, User], Any]
    status: int
    reason: str


@dataclass(frozen=True)
class NoUserData:
    reason: str
    status: int = 200


@dataclass(frozen=True)
class SharedId:
    """`factory(api, a)` gives A data under a shared id and returns the path params."""

    factory: Callable[[Api, User], dict[str, Any]]
    status: int
    hidden: str
    body: Mapping[str, Any] | None = None


Kind = Owned | OwnOnly | PreAuth | NoUserData | SharedId


def _topic_of_a(api: Api, a: User) -> dict[str, Any]:
    response = api.client.post("/v1/topics", json={"text": "transformers"}, headers=a.headers())
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "needs_sense"
    return {"topic_id": response.json()["topic_id"]}


def _mapped_topic_of_a(api: Api, a: User) -> dict[str, Any]:
    """A resolved topic whose build already failed, so A's own stream ends with `map.failed`."""
    name = topic_fakes.unique("Streamed")
    topic_fakes.install(api.client.app, topic_fakes.answers(name))  # type: ignore[arg-type]
    response = api.client.post("/v1/topics", json={"text": name}, headers=a.headers())
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "resolved"
    api.owner(
        "UPDATE map_builds SET status = 'failed', error_code = 'lease_expired', ended_at = now()"
        " WHERE topic_concept_id = :c AND status = 'running'",
        c=UUID(response.json()["concept_id"]),
    )
    topic_fakes.install(api.client.app, topic_fakes.answers(*TWO_SENSES))  # type: ignore[arg-type]
    return {"topic_id": response.json()["topic_id"]}


# A concept with a fixed id that is on A's stored map: the body of "More depth" names it, so
# A's own request is served (the harness checks that A is served before it trusts B's 404).
EXTENDABLE_CONCEPT: Final = UUID("00000000-0000-4000-8000-000000000001")


def _extendable_topic_of_a(api: Api, a: User) -> dict[str, Any]:
    topic = _mapped_topic_of_a(api, a)
    root = api.owner("SELECT concept_id FROM user_topics WHERE id = :t", t=UUID(topic["topic_id"]))[
        0
    ].concept_id
    base_map = uuid4()
    api.owner(
        "INSERT INTO base_maps (id, root_concept_id, prompt_id, model, policy_version, created_at)"
        " VALUES (:id, :c, 'map_prerequisites@v1', 'fixture', 'policy-1', now())",
        id=base_map,
        c=root,
    )
    api.owner(
        "INSERT INTO concepts (id, name, description, embedding, created_at)"
        " VALUES (:id, :n, 'Extendable', CAST(:v AS vector), now()) ON CONFLICT DO NOTHING",
        id=EXTENDABLE_CONCEPT,
        n=f"Extendable {EXTENDABLE_CONCEPT.hex[:8]}",
        v="[" + ",".join(["1"] + ["0"] * (EMBEDDING_DIM - 1)) + "]",
    )
    for concept, depth in ((root, 0), (EXTENDABLE_CONCEPT, 1)):
        api.owner(
            "INSERT INTO base_map_nodes (base_map_id, concept_id, depth, position)"
            " VALUES (:m, :c, :d, :d) ON CONFLICT DO NOTHING",
            m=base_map,
            c=concept,
            d=depth,
        )
    return {"topic_id": topic["topic_id"], "base_map": base_map}


def _agent_run_of_a(api: Api, a: User) -> dict[str, Any]:
    """A's agent run, ended by the owner role so A's own stream is a snapshot (no waiting). The
    start goes through the API as A, so the row is A's, with a key of its own."""
    response = api.client.post(
        "/v1/agent/runs",
        json={"request": "quiz me on transformers", "idempotency_key": f"isolation-{uuid4().hex}"},
        headers=a.headers(),
    )
    assert response.status_code == 202, response.text
    run_id = UUID(response.json()["run_id"])
    api.owner(
        "UPDATE agent_runs SET status = 'finished', stop_reason = 'done', ended_at = now(),"
        " updated_at = now() WHERE id = :id",
        id=run_id,
    )
    return {"run_id": str(run_id)}


def _plan_of_a(api: Api, a: User) -> dict[str, Any]:
    """A's study plan, stored by the owner role as the planner stores it (a proposal, no run)."""
    plan_id = uuid4()
    api.owner(
        "INSERT INTO study_plans (id, user_id, goal, daily_minutes, status, start_on, plan,"
        " created_at) VALUES (:id, :u, 'isolation goal', 60, 'proposed', CURRENT_DATE,"
        " CAST(:p AS jsonb), now())",
        id=plan_id,
        u=a.id,
        p='{"days": [{"day": 1, "items": []}]}',
    )
    return {"plan_id": str(plan_id)}


def _extension_of_a(api: Api, a: User) -> dict[str, Any]:
    """A's extension under a stored base map of A's topic, written by the owner role: A's row
    exists, so B asking for it must get 404, not a stream."""
    topic = _extendable_topic_of_a(api, a)
    base_map, concept = topic["base_map"], EXTENDABLE_CONCEPT
    extension = uuid4()
    api.owner(
        "INSERT INTO map_extensions (id, user_id, base_map_id, parent_concept_id, depth, status,"
        " lease_until, error_code, created_at, ended_at)"
        " VALUES (:id, :u, :b, :c, 1, 'failed', now(), 'generation_failed', now(), now())",
        id=extension,
        u=a.id,
        b=base_map,
        c=concept,
    )
    return {"topic_id": topic["topic_id"], "extension_id": str(extension)}


def _post(api: Api, b: User, path: str, body: dict[str, Any]) -> Any:
    return api.client.post(f"/v1/auth/{path}", json=body, headers=b.headers())


def _unsubscribe_as_b(api: Api, a: User, b: User) -> Any:
    # B's own signed link turns off B's reminders; A's settings are not reached by it.
    secret = api.settings.reminder_link_secret
    assert secret is not None
    token = unsubscribe_token(secret.get_secret_value().encode(), b.id)
    return api.client.post("/v1/reminders/unsubscribe", json={"token": token})


def _confirm_own_email(api: Api, a: User, b: User) -> Any:
    return _post(api, b, "confirm-email", {"token": b.confirm_token})


def _reset_own_password(api: Api, a: User, b: User) -> Any:
    assert _post(api, b, "password-reset", {"email": b.email}).status_code == 202
    token = api.last_token("/reset-password")
    return _post(api, b, "password-reset/confirm", {"token": token, "new_password": PASSWORD})


def _start_as_b(api: Api, a: User, b: User) -> Any:
    return fake_oauth.begin(api, "github", token=b.token)


def _second_session_of_a(api: Api, a: User) -> dict[str, Any]:
    """A signs in again (a second device); the factory returns that new session's id."""
    response = api.post("sign-in", {"email": a.email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    api.client.cookies.clear()
    listing = api.client.get("/v1/sessions", headers=a.headers())
    return {"session_id": next(s["id"] for s in listing.json()["items"] if not s["current"])}


def _link_the_github_account_of_a(api: Api, a: User, b: User) -> Any:
    """Every user has a linked GitHub account; B, signed in, tries to link A's."""
    provider: fake_oauth.FakeProvider = api.client.app.state.fake_oauth  # type: ignore[attr-defined]
    code = provider.grant("github", a.github_subject, b.email)
    response = fake_oauth.flow(api, "github", code, token=b.token)
    # A successful link also answers 303: only the sign-in error tells a refusal from a link.
    assert response.headers["location"].endswith("/sign-in?error=oauth_account_in_use")
    return response


# Concepts the answer cases made; `harness_client` removes them and what points at them, so tests
# that empty the shared graph later are not blocked by foreign keys.
MADE_CONCEPTS: list[UUID] = []


def purge_concepts(api: Api, ids: list[UUID]) -> None:
    """Delete test concepts, their questions and the answers and evidence that cite them."""
    if not ids:
        return
    for table in (
        "episodic_entries",
        "tutor_threads",  # its messages go with it
        "probe_items",
        "quick_checks",  # its items go with it
        "explain_backs",
        "verifications",
        "check_answers",
        "pending_grades",
        "evidence_events",
        "knowledge_states",
        "misconception_flags",
    ):
        api.owner(f"DELETE FROM {table} WHERE concept_id = ANY(:ids)", ids=ids)  # noqa: S608
    api.owner("DELETE FROM questions WHERE concept_id = ANY(:ids)", ids=ids)
    api.owner("DELETE FROM question_fills WHERE concept_id = ANY(:ids)", ids=ids)
    # Maps and topics a test built around these concepts (a topic's probes go with it).
    api.owner("DELETE FROM user_topics WHERE concept_id = ANY(:ids)", ids=ids)
    api.owner("DELETE FROM edges WHERE src_id = ANY(:ids) OR dst_id = ANY(:ids)", ids=ids)
    api.owner("DELETE FROM base_map_nodes WHERE concept_id = ANY(:ids)", ids=ids)
    # Extensions a test made on these maps (their nodes and edges go with them).
    extended = (
        "SELECT id FROM map_extensions WHERE parent_concept_id = ANY(:ids)"
        " OR base_map_id IN (SELECT id FROM base_maps WHERE root_concept_id = ANY(:ids))"
    )
    api.owner(f"DELETE FROM map_extension_edges WHERE extension_id IN ({extended})", ids=ids)  # noqa: S608
    api.owner(f"DELETE FROM map_extension_nodes WHERE extension_id IN ({extended})", ids=ids)  # noqa: S608
    api.owner(f"DELETE FROM map_extensions WHERE id IN ({extended})", ids=ids)  # noqa: S608
    api.owner("DELETE FROM map_extension_nodes WHERE concept_id = ANY(:ids)", ids=ids)
    api.owner("DELETE FROM base_maps WHERE root_concept_id = ANY(:ids)", ids=ids)
    api.owner("DELETE FROM concept_aliases WHERE old_id = ANY(:ids) OR new_id = ANY(:ids)", ids=ids)
    api.owner(
        "DELETE FROM relate_plans WHERE concept_id = ANY(:ids) OR anchor_concept_id = ANY(:ids)",
        ids=ids,
    )
    api.owner("DELETE FROM concepts WHERE id = ANY(:ids)", ids=ids)
    ids.clear()


def _answer_of_a(api: Api, a: User) -> dict[str, Any]:
    """A answers a checked shared question; the factory returns that answer's id."""
    response = api.client.post(
        f"/v1/questions/{_checked_question(api)}/answers",
        json={"idempotency_key": uuid4().hex, "selected_index": 1},
        headers=a.headers(),
    )
    assert response.status_code == 200, response.text
    return {"answer_id": response.json()["answer_id"]}


def _checked_question(api: Api) -> UUID:
    """A checked shared MCQ (questions are shared, so any user may answer it)."""
    concept, question = uuid4(), uuid4()
    MADE_CONCEPTS.append(concept)
    api.owner(
        "INSERT INTO concepts (id, name, description, embedding, created_at)"
        " VALUES (:id, :n, 'About it', CAST(:v AS vector), now())",
        id=concept,
        n=f"Isolation {concept.hex[:8]}",
        v="[" + ",".join(["1"] + ["0"] * (EMBEDDING_DIM - 1)) + "]",
    )
    api.owner(
        "INSERT INTO questions (id, concept_id, status, level, kind, stem, options, answer_index,"
        " rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
        " VALUES (:id, :c, 'checked', 'recall', 'mcq', 'A question?', '[\"a\",\"b\"]', 1, '[]',"
        " ARRAY['kp_main'], 'question_generate@v1', 'fixture', now(), now())",
        id=question,
        c=concept,
    )
    return question


def _concept_with_questions(api: Api) -> UUID:
    """A shared concept with two checked MCQs (concepts and questions are shared)."""
    question = _checked_question(api)
    concept = api.owner("SELECT concept_id FROM questions WHERE id = :q", q=question)[0].concept_id
    second = uuid4()
    api.owner(
        "INSERT INTO questions (id, concept_id, status, level, kind, stem, options, answer_index,"
        " rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
        " VALUES (:id, :c, 'checked', 'apply', 'mcq', 'Another?', '[\"a\",\"b\"]', 0, '[]',"
        " ARRAY['kp_other'], 'question_generate@v1', 'fixture', now(), now())",
        id=second,
        c=concept,
    )
    return UUID(str(concept))


def _verification_of_a(api: Api, a: User) -> dict[str, Any]:
    response = api.client.post(
        f"/v1/concepts/{_concept_with_questions(api)}/know",
        json={"idempotency_key": uuid4().hex},
        headers=a.headers(),
    )
    assert response.status_code == 200, response.text
    return {"verification_id": response.json()["id"]}


def _quick_check_concept(api: Api) -> UUID:
    """A shared concept with three checked MCQs, enough for a quick check to start."""
    concept = uuid4()
    MADE_CONCEPTS.append(concept)
    api.owner(
        "INSERT INTO concepts (id, name, description, embedding, created_at)"
        " VALUES (:id, :n, 'About it', CAST(:v AS vector), now())",
        id=concept,
        n=f"Quick check {concept.hex[:8]}",
        v="[" + ",".join(["1"] + ["0"] * (EMBEDDING_DIM - 1)) + "]",
    )
    for level in ("recall", "apply", "transfer"):
        api.owner(
            "INSERT INTO questions (id, concept_id, status, level, kind, stem, options,"
            " answer_index, rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
            " VALUES (:id, :c, 'checked', :level, 'mcq', 'Quick?', '[\"a\",\"b\"]', 1, '[]',"
            " ARRAY['kp_quick'], 'question_generate@v1', 'fixture', now(), now())",
            id=uuid4(),
            c=concept,
            level=level,
        )
    return UUID(str(concept))


def _start_quick_check(api: Api, user: User, concept: UUID) -> dict[str, Any]:
    response = api.client.post(
        f"/v1/concepts/{concept}/quick-check",
        json={"idempotency_key": uuid4().hex},
        headers=user.headers(),
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _quick_check_of_a(api: Api, a: User) -> dict[str, Any]:
    """A's active quick check and one of its questions."""
    started = _start_quick_check(api, a, _quick_check_concept(api))
    assert started["status"] == "active", started
    return {"check_id": started["id"], "question_id": started["questions"][0]["id"]}


def _probe_ready_topic_of_a(api: Api, a: User) -> dict[str, Any]:
    """A's topic with a stored map and checked questions, so A can start the check."""
    from tests.integration.test_probes_api import world

    return {"topic_id": world(api, a).topic_id}


def _probe_of_a(api: Api, a: User) -> dict[str, Any]:
    """A's open probe (written by the owner role with no items: only ownership counts)."""
    topic = _probe_ready_topic_of_a(api, a)
    probe_id = uuid4()
    api.owner(
        "INSERT INTO probes (id, user_id, topic_id, status, idempotency_key, created_at,"
        " updated_at) VALUES (:id, :u, :t, 'active', :k, now(), now())",
        id=probe_id,
        u=a.id,
        t=UUID(topic["topic_id"]),
        k=uuid4().hex,
    )
    return {"probe_id": str(probe_id), "topic_id": topic["topic_id"]}


def _thread_of_a(api: Api, a: User) -> dict[str, Any]:
    """A's tutor thread with one exchange (written by the owner role: only ownership counts)."""
    concept = _concept_with_questions(api)
    thread_id = uuid4()
    api.owner(
        "INSERT INTO tutor_threads (id, user_id, concept_id, created_at, updated_at)"
        " VALUES (:id, :u, :c, now(), now())",
        id=thread_id,
        u=a.id,
        c=concept,
    )
    for role, content in (("user", "What is it?"), ("assistant", "A thing.")):
        api.owner(
            "INSERT INTO messages (id, thread_id, user_id, role, content, status, created_at,"
            " updated_at) VALUES (:id, :t, :u, :r, :c, 'complete', now(), now())",
            id=uuid4(),
            t=thread_id,
            u=a.id,
            r=role,
            c=content,
        )
    return {"thread_id": str(thread_id)}


def _concept_of_a_thread(api: Api, a: User) -> dict[str, Any]:
    """The concept of A's tutor thread, so B asks for a concept A has a thread on."""
    thread_id = UUID(_thread_of_a(api, a)["thread_id"])
    rows = api.owner("SELECT concept_id FROM tutor_threads WHERE id = :t", t=thread_id)
    return {"concept_id": str(rows[0].concept_id)}


def _reply_of_a(api: Api, a: User) -> dict[str, Any]:
    """The finished tutor reply in A's thread."""
    thread_id = _thread_of_a(api, a)["thread_id"]
    rows = api.owner(
        "SELECT id FROM messages WHERE thread_id = :t AND role = 'assistant'", t=UUID(thread_id)
    )
    return {"message_id": str(rows[0].id)}


def _relate_reply_of_a(api: Api, a: User) -> dict[str, Any]:
    """A's finished tutor reply with a relate callout that names A's own learner message (written
    by the owner role: only ownership counts)."""
    reply = _reply_of_a(api, a)
    thread_id = UUID(_thread_of_a(api, a)["thread_id"])
    learner = api.owner(
        "SELECT id FROM messages WHERE thread_id = :t AND role = 'user'", t=thread_id
    )
    api.owner(
        "UPDATE messages SET relate_concept_id = :c, relate_message_id = :m WHERE id = :id",
        c=_concept_with_questions(api),
        m=learner[0].id,
        id=UUID(reply["message_id"]),
    )
    return reply


def _open_thread_as_b(api: Api, a: User, b: User) -> Any:
    return api.client.post(
        f"/v1/concepts/{_concept_with_questions(api)}/thread", headers=b.headers()
    )


def _self_report_as_b(api: Api, a: User, b: User) -> Any:
    assert _post(api, b, "confirm-email", {"token": b.confirm_token}).status_code == 204
    return api.client.post(
        f"/v1/concepts/{_concept_with_questions(api)}/know",
        json={"idempotency_key": uuid4().hex},
        headers=b.headers(),
    )


def _quick_check_as_b(api: Api, a: User, b: User) -> Any:
    assert _post(api, b, "confirm-email", {"token": b.confirm_token}).status_code == 204
    return api.client.post(
        f"/v1/concepts/{_quick_check_concept(api)}/quick-check",
        json={"idempotency_key": uuid4().hex},
        headers=b.headers(),
    )


def _review_as_b(api: Api, a: User, b: User) -> Any:
    """B answers a review of a shared concept with a checked question. B has no card on it, so it
    is not due for B: refused, and nothing of A's is graded or rescheduled."""
    assert _post(api, b, "confirm-email", {"token": b.confirm_token}).status_code == 204
    concept = _quick_check_concept(api)
    question = api.owner(
        "SELECT id FROM questions WHERE concept_id = :c AND status = 'checked' LIMIT 1", c=concept
    )[0].id
    return api.client.post(
        f"/v1/reviews/{concept}/questions/{question}/answer",
        json={"idempotency_key": uuid4().hex, "selected_index": 1},
        headers=b.headers(),
    )


def _explain_as_b(api: Api, a: User, b: User) -> Any:
    """B explains a shared concept in one word: refused before grading, so nothing is written."""
    assert _post(api, b, "confirm-email", {"token": b.confirm_token}).status_code == 204
    return api.client.post(
        f"/v1/concepts/{_quick_check_concept(api)}/explain-back",
        json={"idempotency_key": uuid4().hex, "text": "entropy"},
        headers=b.headers(),
    )


def _dont_know_as_b(api: Api, a: User, b: User) -> Any:
    assert _post(api, b, "confirm-email", {"token": b.confirm_token}).status_code == 204
    return api.client.post(
        f"/v1/concepts/{_concept_with_questions(api)}/dont-know",
        json={"idempotency_key": uuid4().hex},
        headers=b.headers(),
    )


def _answer_as_b(api: Api, a: User, b: User) -> Any:
    assert _post(api, b, "confirm-email", {"token": b.confirm_token}).status_code == 204
    return api.client.post(
        f"/v1/questions/{_checked_question(api)}/answers",
        json={"idempotency_key": uuid4().hex, "selected_index": 1},
        headers=b.headers(),
    )


A_REFRESH_HIDDEN: Final = "A-PRIVATE-REFRESH"


def _fading_prerequisite_of_a(api: Api, a: User) -> tuple[UUID, UUID]:
    """A's Fading prerequisite (learned once, its review due long ago) and a shared concept that
    needs it. Returns (prerequisite, dependent)."""
    prerequisite, dependent = uuid4(), uuid4()
    MADE_CONCEPTS.extend([prerequisite, dependent])
    for concept, name in ((prerequisite, A_REFRESH_HIDDEN), (dependent, "Isolation dependent")):
        api.owner(
            "INSERT INTO concepts (id, name, description, embedding, created_at)"
            " VALUES (:id, :n, 'About it', CAST(:v AS vector), now())",
            id=concept,
            n=f"{name} {concept.hex[:8]}",
            v="[" + ",".join(["1"] + ["0"] * (EMBEDDING_DIM - 1)) + "]",
        )
    api.owner(
        "INSERT INTO questions (id, concept_id, status, level, kind, stem, options, answer_index,"
        " rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
        " VALUES (:id, :c, 'checked', 'recall', 'mcq', 'A refresh question?', '[\"a\",\"b\"]', 1,"
        " '[]', ARRAY['kp_main'], 'question_generate@v1', 'fixture', now(), now())",
        id=uuid4(),
        c=prerequisite,
    )
    api.owner(
        "INSERT INTO edges (id, src_id, dst_id, type, created_at)"
        " VALUES (:id, :s, :d, 'prerequisite_of', now())",
        id=uuid4(),
        s=prerequisite,
        d=dependent,
    )
    now = datetime.now(UTC)
    last = now - timedelta(days=30)
    api.owner(
        "INSERT INTO knowledge_states (user_id, concept_id, mastery, cleared, applied,"
        " once_learned, config_version, updated_seq, updated_at, stability_days, fsrs_difficulty,"
        " due_at, last_review, card_started_at)"
        " VALUES (:u, :c, 900000, false, true, true, 1, 1, now(), 5.0, 5.0, :due, :last, :started)",
        u=a.id,
        c=prerequisite,
        due=now - timedelta(days=25),
        last=last,
        started=last - timedelta(days=1),
    )
    return UUID(str(prerequisite)), UUID(str(dependent))


def _refresh_offer_of_a(api: Api, a: User) -> dict[str, Any]:
    """A opens a concept that needs a Fading prerequisite of A's: the offer names it."""
    _, dependent = _fading_prerequisite_of_a(api, a)
    response = api.client.get(f"/v1/concepts/{dependent}/refresh-offer", headers=a.headers())
    assert response.status_code == 200, response.text
    assert response.json()["offer"] is not None, response.text
    return {"concept_id": str(dependent)}


def _refresh_review_of_a(api: Api, a: User) -> dict[str, Any]:
    """The Fading prerequisite of A's, asked for its refresh review."""
    prerequisite, _ = _fading_prerequisite_of_a(api, a)
    return {"concept_id": str(prerequisite)}


def _score_of_a(api: Api, a: User) -> dict[str, Any]:
    """A concept A has a score on, made by A's own "I don't know this"."""
    concept = _concept_with_questions(api)
    response = api.client.post(
        f"/v1/concepts/{concept}/dont-know",
        json={"idempotency_key": uuid4().hex},
        headers=a.headers(),
    )
    assert response.status_code == 200, response.text
    assert api.client.get(f"/v1/concepts/{concept}/score", headers=a.headers()).status_code == 200
    return {"concept_id": str(concept)}


A_NOTE: Final = "A-PRIVATE-NOTE adds the slopes"


def _note_of_a(api: Api, a: User) -> dict[str, Any]:
    """A memory note of A on a concept (written by the owner role: only ownership counts)."""
    concept = _concept_with_questions(api)
    note_id = uuid4()
    api.owner(
        "INSERT INTO episodic_entries (id, user_id, kind, concept_id, payload, idempotency_key,"
        " created_at) VALUES (:id, :u, 'misconception', :c, CAST(:p AS jsonb), :k, now())",
        id=note_id,
        u=a.id,
        c=concept,
        p=f'{{"text": "{A_NOTE}"}}',
        k=f"isolation:{note_id}",
    )
    return {"note_id": str(note_id), "concept_id": str(concept)}


def _export_of_a(api: Api, a: User) -> dict[str, Any]:
    """A ready memory export of A (written by the owner role; its archive is not needed to
    answer the status and download routes, which only sign a link)."""
    export_id = uuid4()
    api.owner(
        "INSERT INTO exports (id, user_id, status, attempts, next_attempt_at, storage_key,"
        " size_bytes, created_at, ready_at, expires_at, ended_at) VALUES (:id, :u, 'ready', 1,"
        " now(), :k, 10, now(), now(), now() + interval '1 day', now())",
        id=export_id,
        u=a.id,
        k=f"{export_id}.json",
    )
    # The download's redirect target is served by the file route, which needs the file.
    (EXPORT_DIR / f"{export_id}.json").write_text("{}", encoding="utf-8")
    return {"export_id": str(export_id)}


def _reset_of_a(api: Api, a: User) -> dict[str, Any]:
    """A memory reset A asked for (queued; no job runs in the harness)."""
    response = api.client.post(
        "/v1/memory/reset",
        json={"confirm": "delete", "idempotency_key": f"isolation-{uuid4().hex}"},
        headers=a.headers(),
    )
    assert response.status_code == 202, response.text
    return {"reset_id": response.json()["id"]}


# A learner's key for the harness: an obvious fake, never a real credential.
LEARNER_KEY_BODY: Final = {
    "api_key": "sk-ant-fake-isolation-key-0000000000",  # gitleaks:allow (fake test key)
    "idempotency_key": "isolation-llm-key-save",
}
# Learner keys are on in the harness, with a fake 32-byte key-encryption key.
LEARNER_KEY_SETTINGS: Final = {
    "feature_byo_keys": "true",
    "key_encryption_key": "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",  # gitleaks:allow
}


def _learner_key_put_as_b(api: Api, a: User, b: User) -> Any:
    """B saves a key for the provider. The key lands on B's row, never A's."""
    return api.client.put("/v1/llm-keys/anthropic", json=LEARNER_KEY_BODY, headers=b.headers())


def _learner_key_of_a(api: Api, a: User) -> dict[str, Any]:
    """A learner key A saved; B asks to delete it by provider."""
    response = api.client.put("/v1/llm-keys/anthropic", json=LEARNER_KEY_BODY, headers=a.headers())
    assert response.status_code == 200, response.text
    return {"provider": "anthropic"}


def _forged_file_link(api: Api, a: User, b: User) -> Any:
    """An archive file exists on disk; B asks for it with a made-up signature. The file route
    answers 404: the signature, not the file's presence, is the check."""
    key = f"{uuid4()}.json"
    (EXPORT_DIR / key).write_text("{}", encoding="utf-8")
    return api.client.get(f"/v1/exports/files/{key}?expires=4102444800&sig=forged")


REGISTRY: Final[dict[Key, Kind]] = {
    ("GET", "/livez"): NoUserData("process check only"),
    ("GET", "/readyz"): NoUserData("dependency checks only"),
    ("GET", "/v1/instance"): NoUserData("instance flags only"),
    ("GET", "/v1/status"): NoUserData("the instance breaker only"),
    ("GET", "/v1/me"): OwnOnly(200),
    ("POST", "/v1/auth/sign-out"): OwnOnly(204),
    ("POST", "/v1/me/deletion"): OwnOnly(202, {"confirm": "delete"}),
    ("GET", "/v1/sessions"): OwnOnly(200),
    ("GET", "/v1/audit/events"): OwnOnly(200),
    ("GET", "/v1/usage"): OwnOnly(200),
    ("GET", "/v1/topics"): OwnOnly(200),
    ("GET", "/v1/dashboard"): OwnOnly(200),
    ("GET", "/v1/streak"): OwnOnly(200),
    ("GET", "/v1/memory"): OwnOnly(200),
    # Concepts are shared, but a score is one learner's: without evidence of their own it is 404.
    ("GET", "/v1/concepts/{concept_id}/score"): SharedId(_score_of_a, 404, "config_version"),
    # B has no thread on A's concept, so B's answer is the same 404 as for a concept with none.
    ("GET", "/v1/concepts/{concept_id}/thread"): SharedId(_concept_of_a_thread, 404, "A thing."),
    # A visitor's session is kept in Redis; this instance runs with the demo off, so it is a 404.
    ("POST", "/v1/auth/demo"): NoUserData(
        "starts a visitor session on the demo account; the harness runs with the demo off", 404
    ),
    ("GET", "/v1/memory/concepts/{concept_id}/notes"): SharedId(_note_of_a, 200, A_NOTE),
    ("DELETE", "/v1/memory/concepts/{concept_id}/notes"): SharedId(_note_of_a, 200, A_NOTE),
    ("DELETE", "/v1/memory/notes/{note_id}"): Owned(_note_of_a),
    ("POST", "/v1/exports"): OwnOnly(202),
    ("POST", "/v1/memory/reset"): OwnOnly(
        202, {"confirm": "delete", "idempotency_key": "isolation-reset-key"}
    ),
    ("GET", "/v1/memory/reset/{reset_id}"): Owned(_reset_of_a),
    ("GET", "/v1/llm-keys"): OwnOnly(200),
    ("PUT", "/v1/llm-keys/{provider}"): PreAuth(
        _learner_key_put_as_b, 200, "B saves B's own key; A's key is untouched"
    ),
    ("DELETE", "/v1/llm-keys/{provider}"): Owned(_learner_key_of_a),
    ("GET", "/v1/exports/{export_id}"): Owned(_export_of_a),
    ("GET", "/v1/exports/{export_id}/download"): Owned(_export_of_a, redirects=True),
    ("GET", "/v1/exports/files/{key}"): PreAuth(
        _forged_file_link, 404, "the signed link is the access check; a forged one is not served"
    ),
    ("DELETE", "/v1/sessions/{session_id}"): Owned(_second_session_of_a),
    ("POST", "/v1/topics"): OwnOnly(200, {"text": "transformers"}),
    ("POST", "/v1/topics/{topic_id}/sense"): Owned(_topic_of_a, {"index": 0}),
    ("GET", "/v1/topics/{topic_id}/map/stream"): Owned(_mapped_topic_of_a),
    ("POST", "/v1/topics/{topic_id}/map/retry"): Owned(_mapped_topic_of_a),
    ("PUT", "/v1/topics/{topic_id}/calibration"): Owned(
        _mapped_topic_of_a, {"answers": {"goal": "work", "background": "new"}}
    ),
    ("POST", "/v1/topics/{topic_id}/extensions"): Owned(
        _extendable_topic_of_a, {"concept_id": str(EXTENDABLE_CONCEPT), "depth": 1}
    ),
    ("GET", "/v1/topics/{topic_id}/extensions/{extension_id}/stream"): Owned(_extension_of_a),
    ("POST", "/v1/agent/runs"): OwnOnly(
        202, {"request": "quiz me on transformers", "idempotency_key": "isolation-agent-key"}
    ),
    ("GET", "/v1/agent/runs/{run_id}"): Owned(_agent_run_of_a),
    ("GET", "/v1/agent/allowance"): OwnOnly(200),
    ("GET", "/v1/agent/runs/{run_id}/stream"): Owned(_agent_run_of_a),
    ("POST", "/v1/agent/runs/{run_id}/cancel"): Owned(_agent_run_of_a),
    ("GET", "/v1/plans/current"): OwnOnly(200),
    ("GET", "/v1/plans/{plan_id}"): Owned(_plan_of_a),
    ("POST", "/v1/plans/{plan_id}/accept"): Owned(_plan_of_a),
    ("POST", "/v1/plans/{plan_id}/discard"): Owned(_plan_of_a),
    ("GET", "/v1/topics/{topic_id}/probe"): Owned(_probe_ready_topic_of_a),
    ("POST", "/v1/topics/{topic_id}/probe"): Owned(
        _probe_ready_topic_of_a, {"idempotency_key": "isolation-probe-key"}
    ),
    ("GET", "/v1/probes/{probe_id}"): Owned(_probe_of_a),
    ("DELETE", "/v1/probes/{probe_id}"): Owned(_probe_of_a),
    ("GET", "/v1/answers/{answer_id}"): Owned(_answer_of_a),
    ("POST", "/v1/questions/{question_id}/answers"): PreAuth(
        _answer_as_b,
        200,
        "questions are shared; the answer, grade and evidence are the caller's own rows",
    ),
    ("GET", "/v1/verifications/{verification_id}"): Owned(_verification_of_a),
    ("GET", "/v1/quick-checks/{check_id}"): Owned(_quick_check_of_a),
    ("DELETE", "/v1/quick-checks/{check_id}"): Owned(_quick_check_of_a),
    (
        "POST",
        "/v1/quick-checks/{check_id}/questions/{question_id}/answer",
    ): Owned(
        _quick_check_of_a, {"idempotency_key": "isolation-quick-answer-1", "selected_index": 1}
    ),
    ("GET", "/v1/reviews"): OwnOnly(200),
    ("GET", "/v1/reviews/summary"): OwnOnly(200),
    # The refresh offer and its review are the caller's own: B has no evidence on A's prerequisite.
    ("GET", "/v1/concepts/{concept_id}/refresh-offer"): SharedId(
        _refresh_offer_of_a, 200, A_REFRESH_HIDDEN
    ),
    ("GET", "/v1/concepts/{concept_id}/refresh-review"): SharedId(
        _refresh_review_of_a, 200, A_REFRESH_HIDDEN
    ),
    ("GET", "/v1/reminders"): OwnOnly(200),
    ("PATCH", "/v1/reminders"): OwnOnly(200, {"hour": 9}),
    ("POST", "/v1/reminders/unsubscribe"): PreAuth(
        _unsubscribe_as_b,
        204,
        "acts only on the user the signed token names; B's own link leaves A's settings alone",
    ),
    ("POST", "/v1/reviews/{concept_id}/questions/{question_id}/answer"): PreAuth(
        _review_as_b,
        409,
        "reviews are the caller's own; B has no card on the concept, so nothing is graded",
    ),
    ("POST", "/v1/concepts/{concept_id}/quick-check"): PreAuth(
        _quick_check_as_b,
        200,
        "concepts are shared; the quick check and its answers are the caller's own rows",
    ),
    ("DELETE", "/v1/verifications/{verification_id}"): Owned(_verification_of_a),
    ("POST", "/v1/concepts/{concept_id}/explain-back"): PreAuth(
        _explain_as_b,
        422,
        "concepts are shared; an explanation and its evidence are the caller's own rows",
    ),
    ("POST", "/v1/concepts/{concept_id}/know"): PreAuth(
        _self_report_as_b,
        200,
        "concepts are shared; the self-report and the verification are the caller's own rows",
    ),
    ("POST", "/v1/concepts/{concept_id}/dont-know"): PreAuth(
        _dont_know_as_b,
        200,
        "concepts are shared; the self-report is the caller's own event",
    ),
    ("POST", "/v1/concepts/{concept_id}/thread"): PreAuth(
        _open_thread_as_b,
        200,
        "concepts are shared; the thread and its messages are the caller's own rows",
    ),
    ("GET", "/v1/threads/{thread_id}"): Owned(_thread_of_a),
    ("POST", "/v1/threads/{thread_id}/messages"): Owned(_thread_of_a, {"content": "Hello"}),
    ("POST", "/v1/messages/{message_id}/rating"): Owned(
        _reply_of_a, {"rating": "not_helpful", "idempotency_key": "isolation-rating-1"}
    ),
    ("POST", "/v1/messages/{message_id}/relate-feedback"): Owned(
        _relate_reply_of_a, {"idempotency_key": "isolation-relate-1"}
    ),
    ("POST", "/v1/auth/sign-up"): PreAuth(
        lambda api, a, b: _post(api, b, "sign-up", {"email": b.email, "password": PASSWORD}),
        202,
        "creates a new account; an address in use only gets an email",
    ),
    ("POST", "/v1/auth/confirm-email"): PreAuth(
        _confirm_own_email, 204, "acts only on the user the secret token belongs to"
    ),
    ("POST", "/v1/auth/confirm-email/resend"): PreAuth(
        lambda api, a, b: _post(api, b, "confirm-email/resend", {"email": b.email}),
        202,
        "the link goes to the address's owner",
    ),
    ("POST", "/v1/auth/password-reset"): PreAuth(
        lambda api, a, b: _post(api, b, "password-reset", {"email": b.email}),
        202,
        "the link goes to the address's owner",
    ),
    ("POST", "/v1/auth/password-reset/confirm"): PreAuth(
        _reset_own_password, 204, "acts only on the user the secret token belongs to"
    ),
    ("GET", "/v1/auth/oauth/{provider}/start"): PreAuth(
        _start_as_b, 302, "reads only the caller's own session; stores no user data"
    ),
    ("GET", "/v1/auth/oauth/{provider}/callback"): PreAuth(
        _link_the_github_account_of_a,
        303,
        "links only to the signed-in caller; another user's linked account is refused",
    ),
    ("POST", "/v1/auth/sign-in"): PreAuth(
        lambda api, a, b: _post(api, b, "sign-in", {"email": a.email, "password": WRONG_PASSWORD}),
        401,
        "needs the account's password",
    ),
}


def served(app: FastAPI) -> set[Key]:
    """Every served API route; FastAPI's own docs routes are not `APIRoute`s."""
    keys: set[Key] = set()
    for route in iter_route_contexts(app.routes):
        if isinstance(route.original_route, APIRoute):
            methods = route.original_route.methods or set()
            keys.update((method, str(route.path)) for method in methods)
    return keys


def unregistered(app: FastAPI, registry: Mapping[Key, Kind] = REGISTRY) -> list[str]:
    return sorted(f"{method} {path}" for method, path in served(app) - set(registry))


def stale(app: FastAPI, registry: Mapping[Key, Kind] = REGISTRY) -> list[str]:
    return sorted(f"{method} {path}" for method, path in set(registry) - served(app))


# Tables whose rows may be shared: `owner_user_id IS NULL` is a shared row, readable by every user.
# Such a table may have a nullable owner column and one extra SELECT policy for the app role that
# is exactly `(owner_user_id IS NULL)`. No other table gets that allowance.
SHARED_ROW_TABLES: Final = ("questions",)

# Tables that hold user data: every table with `user_id` or `owner_user_id`, plus `users`
# (keyed by `id`). Policies that apply to the app role (directly, through PUBLIC, or through a
# role it inherits from) are OR'ed
# when permissive, so the table needs one whose USING is exactly `(<owner> =
# app_current_user_id())`, and no permissive one whose USING or WITH CHECK is anything else.
_USER_TABLES = text(
    """
    WITH tables AS (
        SELECT c.oid,
               c.relname,
               coalesce(a.attname, 'id') AS owner_column,
               coalesce(a.attnotnull, true) OR c.relname = ANY(CAST(:shared AS text[])) AS not_null,
               c.relrowsecurity AS rls
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_attribute a
               ON a.attrelid = c.oid
              AND a.attname IN ('user_id', 'owner_user_id')
              AND a.attnum > 0
              AND NOT a.attisdropped
        WHERE n.nspname = 'public'
          AND c.relkind IN ('r', 'p')
          AND (a.attname IS NOT NULL OR c.relname = 'users')
    ),
    app_policies AS (
        SELECT p.polrelid,
               p.polcmd,
               p.polpermissive,
               pg_get_expr(p.polqual, p.polrelid) AS using_expr,
               pg_get_expr(p.polwithcheck, p.polrelid) AS check_expr
        FROM pg_policy p
        WHERE EXISTS (
            SELECT 1 FROM unnest(p.polroles) AS r
            -- 0 is PUBLIC; pg_has_role fails loudly when the app role does not exist.
            WHERE CASE WHEN r = 0 THEN true
                       ELSE pg_has_role(CAST(:app_role AS name), r, 'USAGE') END
        )
    )
    SELECT t.relname,
           t.owner_column,
           t.not_null,
           t.rls,
           EXISTS (
               SELECT 1 FROM app_policies p
               WHERE p.polrelid = t.oid
                 AND p.using_expr = format('(%I = app_current_user_id())', t.owner_column)
           ) AS owner_policy,
           EXISTS (
               SELECT 1 FROM app_policies p
               WHERE p.polrelid = t.oid
                 AND p.polpermissive
                 AND NOT (
                     p.polcmd = 'r'
                     AND t.relname = ANY(CAST(:shared AS text[]))
                     AND p.using_expr = format('(%I IS NULL)', t.owner_column)
                     AND p.check_expr IS NULL
                 )
                 AND (
                     p.using_expr <> format('(%I = app_current_user_id())', t.owner_column)
                     OR p.check_expr <> format('(%I = app_current_user_id())', t.owner_column)
                 )
           ) AS open_policy
    FROM tables t
    ORDER BY t.relname, t.owner_column
    """
)


@dataclass(frozen=True)
class UserTable:
    name: str
    column: str
    not_null: bool
    rls: bool
    owner_policy: bool
    open_policy: bool

    def problems(self) -> list[str]:
        found = []
        if not self.rls:
            found.append(f"{self.name}: row-level security is off")
        if not self.owner_policy:
            found.append(f"{self.name}: no policy limits rows to app_current_user_id()")
        if self.open_policy:
            found.append(f"{self.name}: a permissive policy lets other rows through")
        if not self.not_null:
            found.append(f"{self.name}: {self.column} may be null")
        return found


async def user_tables(connection: AsyncConnection) -> list[UserTable]:
    result = await connection.execute(
        _USER_TABLES, {"app_role": APP_ROLE, "shared": list(SHARED_ROW_TABLES)}
    )
    return [UserTable(*row) for row in result]


async def rls_problems(connection: AsyncConnection) -> list[str]:
    """One line per user-owned table without RLS, a user policy, or a NOT NULL owner column."""
    return [problem for table in await user_tables(connection) for problem in table.problems()]


async def _snapshot(url: str, user_id: UUID) -> dict[str, list[str]]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            rows: dict[str, list[str]] = {}
            quote = connection.dialect.identifier_preparer.quote
            for table in await user_tables(connection):
                # Names come from pg_catalog, not from input, and are quoted as identifiers.
                sql = f"SELECT * FROM {quote(table.name)} WHERE {quote(table.column)} = :id"  # noqa: S608
                result = await connection.execute(text(sql), {"id": user_id})
                rows[f"{table.name}.{table.column}"] = sorted(repr(tuple(row)) for row in result)
            return rows
    finally:
        await engine.dispose()


def snapshot(stack: Stack, user_id: UUID) -> dict[str, list[str]]:
    """The user's rows in every user table, read as the table owner (row-level security skipped)."""
    return asyncio.run(_snapshot(stack.migrate_url, user_id))


@dataclass
class Harness:
    api: Api
    registry: dict[Key, Kind] = field(default_factory=lambda: dict(REGISTRY))

    def user(self, *, confirm: bool) -> User:
        email = unique_email()
        self.api.sign_up(email)
        confirm_token = self.api.last_token("/confirm")
        if confirm:
            response = self.api.post("confirm-email", {"token": confirm_token})
            assert response.status_code == 204, response.text
        response = self.api.post("sign-in", {"email": email, "password": PASSWORD})
        assert response.status_code == 200, response.text
        token = response.cookies.get(SESSION_COOKIE)
        self.api.client.cookies.clear()  # every call names its cookies
        assert token
        user_id = UUID(response.json()["id"])
        # A provider account linked to every user, so each user has oauth_accounts rows to protect.
        subject = str(user_id.int % 10**12)
        provider: fake_oauth.FakeProvider = self.api.client.app.state.fake_oauth  # type: ignore[attr-defined]
        linked = fake_oauth.flow(
            self.api, "github", provider.grant("github", subject, email), token=str(token)
        )
        assert linked.status_code == 303, linked.text
        return User(
            id=user_id,
            email=email,
            token=str(token),
            github_subject=subject,
            confirm_token=None if confirm else confirm_token,
        )

    def run(self, key: Key) -> str | None:
        """Run one route as B against A. None when isolated, else what went wrong."""
        method, path = key
        kind = self.registry[key]
        name = f"{method} {path}"
        a = self.user(confirm=True)
        # B is confirmed, so routes that need a confirmed address reach their ownership check;
        # pre-auth cases get an unconfirmed B, whose own confirmation token they can use.
        b = self.user(confirm=not isinstance(kind, PreAuth))
        params: dict[str, Any] = {}
        if isinstance(kind, Owned | SharedId):
            empty = snapshot(self.api.stack, a.id)
            params = kind.factory(self.api, a)
            if snapshot(self.api.stack, a.id) == empty:
                return f"{name}: the factory created nothing for A"
        before = snapshot(self.api.stack, a.id)

        if isinstance(kind, PreAuth):
            response = kind.call(self.api, a, b)
        else:
            body = None if isinstance(kind, NoUserData) else kind.body
            response = self.api.client.request(
                method, path.format(**params), json=body, headers=b.headers()
            )

        if isinstance(kind, Owned):
            is_problem = response.headers.get("content-type") == "application/problem+json"
            code = response.json().get("code") if is_problem else None
            if response.status_code != 404 or code != "not_found":
                got = f"{response.status_code} {code or 'without a problem code'}"
                return f"{name}: B got {got} for A's resource, not 404 not_found"
        elif response.status_code != kind.status:
            return f"{name}: B got {response.status_code}, expected {kind.status}"
        if isinstance(kind, SharedId) and kind.hidden in response.text:
            return f"{name}: the response to B holds A's data"
        if str(a.id) in response.text or a.email in response.text:
            return f"{name}: the response to B holds A's id or email"
        if snapshot(self.api.stack, a.id) != before:
            return f"{name}: B's call changed A's data"
        if isinstance(kind, Owned):
            # B's 404 means something only if A, asking the same way, is served.
            own = self.api.client.request(
                method, path.format(**params), json=kind.body, headers=a.headers()
            )
            served = 200 <= own.status_code < 300 or (
                kind.redirects and 300 <= own.status_code < 400
            )
            if not served:
                return f"{name}: A got {own.status_code} for A's own resource"
        return None


def harness_client(
    stack: Stack, extend: Callable[[FastAPI], None] | None = None, **overrides: str
) -> Iterator[Api]:
    """The real app (plus any test routes from `extend`), with email on and a fake mailer."""
    values = {**EMAIL_SETTINGS, **fake_oauth.OAUTH_SETTINGS, **LEARNER_KEY_SETTINGS, **overrides}
    app = create_app(stack.settings(**values))
    if extend is not None:
        extend(app)
    with TestClient(app, base_url=BASE_URL) as client:
        mailer = FakeMailer()
        app.state.mailer = mailer
        api = Api(client, mailer, app.state.settings, stack)
        fake_oauth.install(api)
        topic_fakes.install(app, topic_fakes.answers(*TWO_SENSES))
        try:
            yield api
        finally:
            # A topic typed in a test queues a build nobody runs; leave none for the sweeper tests.
            api.owner("DELETE FROM map_builds WHERE status = 'running'")
            purge_concepts(api, MADE_CONCEPTS)
