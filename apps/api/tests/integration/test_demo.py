"""The demo account through the real app on real Postgres and Redis: a visitor starts it with no
form, reads only, and two visitors see nothing of each other.

The CI check calls every route that declares a write or an LLM call as a visitor and expects
`demo_read_only`; the read check calls every read route and expects no server error, so a read
that would write fails here rather than in a visitor's browser.
"""

import asyncio
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts
from redis import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.cli.demo import _seed
from synapse.http.effects import declared_effects
from synapse.http.session import (
    CSRF_COOKIE,
    CSRF_HEADER,
    SESSION_COOKIE,
    current_session,
    current_session_for_exit,
)
from synapse.identity.core.demo import DEMO_EMAIL, DEMO_SESSION_TTL_SECONDS, demo_session_key
from synapse.identity.tokens import csrf_value, hash_token
from synapse.platform.embedder import EMBEDDING_DIM
from tests.integration.conftest import Stack
from tests.integration.isolation import harness_client
from tests.integration.test_identity import Api

SIGN_OUT: tuple[str, str] = ("POST", "/v1/auth/sign-out")
# Write routes that never see a session: a visitor's cookie is not read by them.
PRE_AUTH_WRITES: tuple[tuple[str, str], ...] = (
    ("GET", "/v1/auth/oauth/{provider}/callback"),
    ("GET", "/v1/auth/oauth/{provider}/start"),
    ("POST", "/v1/auth/confirm-email"),
    ("POST", "/v1/auth/confirm-email/resend"),
    ("POST", "/v1/auth/demo"),
    ("POST", "/v1/auth/password-reset"),
    ("POST", "/v1/auth/password-reset/confirm"),
    ("POST", "/v1/auth/sign-in"),
    ("POST", "/v1/auth/sign-up"),
    ("POST", "/v1/reminders/unsubscribe"),
)


@dataclass(frozen=True)
class Visitor:
    """A visitor's cookies, as the browser sends them."""

    token: str

    def headers(self) -> dict[str, str]:
        csrf = csrf_value(self.token)
        return {
            "Cookie": f"{SESSION_COOKIE}={self.token}; {CSRF_COOKIE}={csrf}",
            CSRF_HEADER: csrf,
        }


def visit(api: Api) -> Visitor:
    response = api.client.post("/v1/auth/demo")
    assert response.status_code == 200, response.text
    token = response.cookies[SESSION_COOKIE]
    # The client's jar would send the last visit's cookies over each visitor's own header.
    api.client.cookies.clear()
    return Visitor(token=token)


def _owner_sql(stack: Stack, sql: str) -> None:
    async def run() -> None:
        engine = create_async_engine(stack.migrate_url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.execute(text(sql))
        finally:
            await engine.dispose()

    asyncio.run(run())


def demo_id(api: Api) -> UUID:
    return UUID(str(api.owner("SELECT id FROM users WHERE is_demo")[0].id))


def redis_of(stack: Stack) -> Redis:
    return Redis.from_url(stack.redis_url)


def fill(template: str) -> str:
    """A path template with a fresh id in every placeholder."""
    return re.sub(r"\{[^}]+\}", lambda _match: str(uuid4()), template)


def walk(dependant: Dependant) -> Iterator[Dependant]:
    for sub in dependant.dependencies:
        yield sub
        yield from walk(sub)


def uses_session(route: APIRoute) -> bool:
    return any(
        sub.call in (current_session, current_session_for_exit) for sub in walk(route.dependant)
    )


def api_routes(api: Api) -> Iterator[tuple[APIRoute, str, str]]:
    """(route, METHOD, path template) for every `/v1` route the app serves."""
    app = cast(FastAPI, api.client.app)
    for context in iter_route_contexts(app.routes):
        route = context.original_route
        path = context.path or ""
        if not isinstance(route, APIRoute) or not path.startswith("/v1/"):
            continue
        for method in sorted(context.methods or ()):
            yield route, method, path


def new_concept(api: Api) -> UUID:
    """A shared concept (concepts are shared, so no user owns it)."""
    concept = uuid4()
    api.owner(
        "INSERT INTO concepts (id, name, description, embedding, created_at)"
        " VALUES (:id, :n, 'About it', CAST(:v AS vector), now())",
        id=concept,
        n=f"Demo {concept.hex[:8]}",
        v="[" + ",".join(["1"] + ["0"] * (EMBEDDING_DIM - 1)) + "]",
    )
    return concept


def count(api: Api, sql: str, **params: Any) -> int:
    return int(api.owner(sql, **params)[0].n)


@pytest.fixture
def demo(stack: Stack) -> Iterator[Api]:
    """The instance with the demo on, and the demo account seeded (the operator command's path)."""
    # Other tests mark learner accounts as demo accounts and never unmark them, and an earlier
    # demo account keeps the reserved address. Retire both: the seeded account is the visitor's.
    _owner_sql(
        stack,
        "UPDATE users SET is_demo = false, email = 'retired-' || id::text || '@example.invalid'"
        " WHERE is_demo OR email = 'demo@synapse.invalid'",
    )
    asyncio.run(_seed(stack.migrate_url, datetime.now(UTC)))
    yield from harness_client(stack, feature_demo="true")


@pytest.fixture
def instance_without_demo(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def test_the_demo_is_a_404_on_an_instance_that_does_not_offer_it(
    instance_without_demo: Api,
) -> None:
    response = instance_without_demo.client.post("/v1/auth/demo")
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_a_visitor_starts_the_demo_with_a_two_hour_session_in_redis(
    demo: Api, stack: Stack
) -> None:
    response = demo.client.post("/v1/auth/demo")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["is_demo"] is True
    assert body["email"] == DEMO_EMAIL
    token = response.cookies[SESSION_COOKIE]
    assert response.cookies.get(CSRF_COOKIE) == csrf_value(token)

    # The sync client returns an int; its typing also admits an awaitable.
    ttl = cast(int, redis_of(stack).ttl(demo_session_key(hash_token(token).hex())))
    assert 0 < ttl <= DEMO_SESSION_TTL_SECONDS
    assert ttl > DEMO_SESSION_TTL_SECONDS - 60

    # Never listed and never audited: no `sessions` row and no audit event for the demo account.
    account = demo_id(demo)
    assert count(demo, "SELECT count(*) AS n FROM sessions WHERE user_id = :u", u=account) == 0
    assert (
        count(demo, "SELECT count(*) AS n FROM audit_events WHERE actor_user_id = :u", u=account)
        == 0
    )


def test_the_demo_cannot_be_started_until_the_account_is_seeded(demo: Api) -> None:
    account = demo_id(demo)
    demo.owner("UPDATE users SET is_demo = false WHERE id = :u", u=account)
    try:
        response = demo.client.post("/v1/auth/demo")
    finally:
        demo.owner("UPDATE users SET is_demo = true WHERE id = :u", u=account)
    assert response.status_code == 503
    assert response.json()["code"] == "demo_unavailable"


def test_seeding_twice_keeps_one_demo_account(demo: Api, stack: Stack) -> None:
    first = asyncio.run(_seed(stack.migrate_url, datetime.now(UTC)))
    second = asyncio.run(_seed(stack.migrate_url, datetime.now(UTC)))
    assert first == second == demo_id(demo)
    assert count(demo, "SELECT count(*) AS n FROM users WHERE is_demo") == 1


def test_seeding_never_takes_over_another_accounts_address(demo: Api, stack: Stack) -> None:
    account = demo_id(demo)
    learner = uuid4()
    moved = f"moved-{account.hex[:8]}@example.invalid"
    # Free the reserved address from the demo account, then give it to a learner.
    demo.owner("UPDATE users SET is_demo = false, email = :e WHERE id = :u", e=moved, u=account)
    demo.owner(
        "INSERT INTO users (id, email, password_hash, email_confirmed_at, created_at, updated_at)"
        " VALUES (:id, :e, 'not-a-real-hash', now(), now(), now())",
        id=learner,
        e=DEMO_EMAIL,
    )
    try:
        assert asyncio.run(_seed(stack.migrate_url, datetime.now(UTC))) is None
        assert (
            count(demo, "SELECT count(*) AS n FROM users WHERE id = :u AND is_demo", u=learner) == 0
        )
    finally:
        demo.owner("DELETE FROM users WHERE id = :u", u=learner)
        demo.owner(
            "UPDATE users SET is_demo = true, email = :e WHERE id = :u", e=DEMO_EMAIL, u=account
        )


def test_nobody_can_sign_up_with_the_demo_address(demo: Api) -> None:
    response = demo.client.post(
        "/v1/auth/sign-up", json={"email": DEMO_EMAIL, "password": "a-long-enough-passphrase"}
    )
    assert response.status_code < 500, response.text
    assert count(demo, "SELECT count(*) AS n FROM users WHERE email = :e", e=DEMO_EMAIL) == 1
    assert count(demo, "SELECT count(*) AS n FROM users WHERE is_demo") == 1


def test_a_visitor_reads_the_account_and_lists_no_session(demo: Api) -> None:
    visitor = visit(demo)
    me = demo.client.get("/v1/me", headers=visitor.headers())
    assert me.status_code == 200
    assert me.json()["is_demo"] is True
    sessions = demo.client.get("/v1/sessions", headers=visitor.headers())
    assert sessions.status_code == 200
    assert sessions.json()["items"] == []


def test_every_write_and_llm_route_refuses_a_visitor_with_demo_read_only(demo: Api) -> None:
    visitor = visit(demo)
    refused: list[tuple[str, str]] = []
    pre_auth: list[tuple[str, str]] = []
    for route, method, path in api_routes(demo):
        if not declared_effects(route) & {"write", "llm"}:
            continue
        if not uses_session(route):
            pre_auth.append((method, path))
        elif (method, path) != SIGN_OUT:
            refused.append((method, path))
    # Every pre-auth write is listed on purpose: a new one must say why it needs no session.
    assert sorted(pre_auth) == sorted(PRE_AUTH_WRITES)
    assert len(refused) > 30

    for method, path in refused:
        response = demo.client.request(method, fill(path), json={}, headers=visitor.headers())
        assert response.status_code == 403, f"{method} {path}: {response.text}"
        assert response.json()["code"] == "demo_read_only", f"{method} {path}"


def test_sign_out_ends_a_visit_and_nothing_else(demo: Api, stack: Stack) -> None:
    first = visit(demo)
    second = visit(demo)
    response = demo.client.post("/v1/auth/sign-out", headers=first.headers())
    assert response.status_code == 204
    assert demo.client.get("/v1/me", headers=first.headers()).status_code == 401
    assert demo.client.get("/v1/me", headers=second.headers()).status_code == 200
    assert redis_of(stack).get(demo_session_key(hash_token(first.token).hex())) is None


def test_every_read_route_answers_a_visitor_without_a_server_error(demo: Api) -> None:
    visitor = visit(demo)
    checked = 0
    failed: list[str] = []
    for route, method, path in api_routes(demo):
        if method != "GET" or declared_effects(route) != {"read"}:
            continue
        if "/stream" in path:  # open streams are tested with their own routes
            continue
        if not uses_session(route):
            continue
        response = demo.client.get(fill(path), headers=visitor.headers())
        if response.status_code >= 500:
            failed.append(f"GET {path}: {response.status_code} {response.text[:200]}")
        checked += 1
    assert failed == []
    assert checked > 20


def test_a_visitor_opens_a_concept_with_no_thread_and_no_row_is_written(demo: Api) -> None:
    visitor = visit(demo)
    concept = new_concept(demo)

    panel = demo.client.get(f"/v1/concepts/{concept}/thread", headers=visitor.headers())
    assert panel.status_code == 404
    assert panel.json()["code"] == "not_found"

    opened = demo.client.post(f"/v1/concepts/{concept}/thread", headers=visitor.headers(), json={})
    assert opened.status_code == 403
    assert opened.json()["code"] == "demo_read_only"

    account = demo_id(demo)
    assert count(demo, "SELECT count(*) AS n FROM tutor_threads WHERE user_id = :u", u=account) == 0


def test_two_visitors_see_no_trace_of_each_other(demo: Api, stack: Stack) -> None:
    first = visit(demo)
    second = visit(demo)
    assert first.token != second.token

    for visitor, other in ((first, second), (second, first)):
        for path in ("/v1/me", "/v1/sessions", "/v1/dashboard"):
            response = demo.client.get(path, headers=visitor.headers())
            assert response.status_code == 200, f"{path}: {response.text}"
            assert other.token not in response.text, path
        listed = demo.client.get("/v1/sessions", headers=visitor.headers()).json()["items"]
        assert listed == []

    redis = redis_of(stack)
    account = str(demo_id(demo)).encode()
    assert redis.get(demo_session_key(hash_token(first.token).hex())) == account
    assert redis.get(demo_session_key(hash_token(second.token).hex())) == account
    assert first.token != second.token


def test_a_pending_grade_of_the_demo_account_is_not_due_to_the_grader(demo: Api) -> None:
    concept = new_concept(demo)
    account = demo_id(demo)
    learner = uuid4()
    demo.owner(
        "INSERT INTO users (id, email, password_hash, email_confirmed_at, created_at, updated_at)"
        " VALUES (:id, :e, 'not-a-real-hash', now(), now(), now())",
        id=learner,
        e=f"grader-{learner.hex[:8]}@example.invalid",
    )
    question = uuid4()
    demo.owner(
        "INSERT INTO questions (id, concept_id, status, level, kind, stem, options, answer_index,"
        " rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
        " VALUES (:id, :c, 'checked', 'apply', 'free_text', 'Explain it.', NULL, NULL,"
        " CAST(:r AS jsonb), ARRAY['kp_grade'], 'question_generate@v1', 'fixture', now(), now())",
        id=question,
        c=concept,
        r='[{"key_point_id": "kp_grade", "text": "It does the thing."}]',
    )
    grades = [uuid4(), uuid4()]
    for grade, owner in zip(grades, (account, learner), strict=True):
        demo.owner(
            "INSERT INTO pending_grades (id, user_id, question_id, concept_id, answer_text,"
            " idempotency_key, status, next_attempt_at, created_at)"
            " VALUES (:id, :u, :q, :c, 'my answer', :k, 'pending', now(), now())",
            id=grade,
            u=owner,
            q=question,
            c=concept,
            k=uuid4().hex,
        )
    try:
        due = {
            str(row.id)
            for row in demo.owner(
                "SELECT id FROM due_pending_grades WHERE id = ANY(:ids)", ids=grades
            )
        }
        assert due == {str(grades[1])}
    finally:
        demo.owner("DELETE FROM pending_grades WHERE id = ANY(:ids)", ids=grades)
        demo.owner("DELETE FROM users WHERE id = :u", u=learner)
