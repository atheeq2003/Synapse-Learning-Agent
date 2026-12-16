"""Delete my account: the registry against the real schema, the request, the job."""

import asyncio
from collections.abc import Awaitable, Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.audit.core.events import EventType
from synapse.http.session import SESSION_COOKIE
from synapse.memory import service as memory
from synapse.memory.core.registry import ENTRIES, delete_sequence, duplicate_orders, unregistered
from synapse.memory.errors import DeletionWaitError, TracesRemainError
from synapse.memory.storage import LocalStore
from synapse.platform.db import Database, MaintDatabase, SchedDatabase
from synapse.platform.telemetry.logs import user_ref
from tests.integration.conftest import EXPORT_DIR, Stack
from tests.integration.isolation import (
    Harness,
    User,
    _checked_question,
    harness_client,
    user_tables,
)
from tests.integration.test_identity import PASSWORD, Api
from tests.telemetry import LogCapture

pytestmark = pytest.mark.integration

# Created by `conftest` for the row-level security tests; not part of the product schema.
TEST_ONLY_TABLES = {"test_notes"}
SAME_MESSAGE = "Your account is being deleted. This finishes within 24 hours."


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def logs(api: Api) -> LogCapture:
    return LogCapture(api.settings)  # also sets the user-ref key the job needs


class FakeEraser:
    """Langfuse stand-in: traces per `user_ref`; they vanish after `lag` unconfirmed calls."""

    def __init__(self, lag: int = 0) -> None:
        self.traces: dict[str, int] = {}
        self.lag = lag
        self.calls: list[str] = []

    async def erase(self, user_ref: str) -> int:
        self.calls.append(user_ref)
        if self.lag > 0:
            self.lag -= 1
            return self.traces.get(user_ref, 0)
        self.traces.pop(user_ref, None)
        return 0


async def forget_nothing(run_ids: Sequence[UUID]) -> None:
    """The Redis stand-in for the job's run streams: none is kept in these tests."""


def run_job(
    stack: Stack,
    eraser: FakeEraser,
    user_id: UUID,
    *,
    now: datetime | None = None,
    forget_runs: Callable[[Sequence[UUID]], Awaitable[None]] = forget_nothing,
) -> str:
    store = LocalStore(EXPORT_DIR, base_url="http://test.invalid", secret=b"test-secret")

    async def go() -> str:
        maint = MaintDatabase(stack.maint_url)
        try:
            return await memory.run_deletion(
                maint,
                eraser,
                store,
                user_id,
                now=now or datetime.now(UTC),
                forget_runs=forget_runs,
            )
        finally:
            await maint.dispose()

    return asyncio.run(go())


def users_count(api: Api, user_id: UUID) -> int:
    return len(api.owner("SELECT id FROM users WHERE id = :u", u=user_id))


def rows_of(api: Api, user_id: UUID) -> dict[str, int]:
    """How many rows the user has in every registered table (read as the table owner)."""
    counts = {}
    for entry in ENTRIES:
        sql = f"SELECT count(*) AS n FROM {entry.table} WHERE {entry.owner_column} = :u"  # noqa: S608
        counts[entry.table] = api.owner(sql, u=user_id)[0].n
    return counts


def seed(api: Api, user: User) -> None:
    """Give the user at least one row in every registered table the harness has not made."""
    uid = user.id
    question = _checked_question(api)
    (row,) = api.owner("SELECT concept_id FROM questions WHERE id = :q", q=question)
    concept = row.concept_id
    topic, probe, thread = uuid4(), uuid4(), uuid4()
    api.owner(
        "INSERT INTO user_topics (id, user_id, raw_text, concept_id, status, policy_version,"
        " prompt_id, model, created_at) VALUES (:t, :u, 'a topic', :c, 'resolved', 'policy-1',"
        " 'topic_resolve@v1', 'fixture', now())",
        t=topic,
        u=uid,
        c=concept,
    )
    api.owner(
        "INSERT INTO probes (id, user_id, topic_id, status, idempotency_key, created_at,"
        " updated_at) VALUES (:p, :u, :t, 'active', :k, now(), now())",
        p=probe,
        u=uid,
        t=topic,
        k=uuid4().hex,
    )
    api.owner(
        "INSERT INTO probe_items (probe_id, user_id, position, concept_id, question_id)"
        " VALUES (:p, :u, 0, :c, :q)",
        p=probe,
        u=uid,
        c=concept,
        q=question,
    )
    quick_check = uuid4()
    api.owner(
        "INSERT INTO quick_checks (id, user_id, concept_id, status, start_state, idempotency_key,"
        " created_at, updated_at) VALUES (:q, :u, :c, 'active', 'unknown', :k, now(), now())",
        q=quick_check,
        u=uid,
        c=concept,
        k=uuid4().hex,
    )
    api.owner(
        "INSERT INTO quick_check_items (check_id, user_id, position, question_id)"
        " VALUES (:q, :u, 1, :question)",
        q=quick_check,
        u=uid,
        question=question,
    )
    api.owner(
        "INSERT INTO explain_backs (id, user_id, concept_id, idempotency_key, answer_text, grade,"
        " passed, grader_prompt_id, grader_model, evidence_seq, created_at)"
        " VALUES (:id, :u, :c, :k, 'An explanation in my own words.', CAST('[]' AS jsonb), true,"
        " 'grade_answer@v1', 'fixture', 1, now())",
        id=uuid4(),
        u=uid,
        c=concept,
        k=uuid4().hex,
    )
    api.owner(
        "INSERT INTO tutor_threads (id, user_id, concept_id, created_at, updated_at)"
        " VALUES (:t, :u, :c, now(), now())",
        t=thread,
        u=uid,
        c=concept,
    )
    # A finished relate plan, plain: it names only the concept (no anchor, no message).
    api.owner(
        "INSERT INTO relate_plans (id, user_id, concept_id, graph_version, config_version, status,"
        " kind, reason, attempts, prompt_versions, created_at, updated_at)"
        " VALUES (:id, :u, :c, 1, 1, 'done', 'plain', 'no_candidates', 1, '{}'::jsonb,"
        " now(), now())",
        id=uuid4(),
        u=uid,
        c=concept,
    )
    # An agent run that finished (no learner text), one of its steps and a study plan it proposed.
    run = uuid4()
    api.owner(
        "INSERT INTO agent_runs (id, user_id, route, status, stop_reason, cost_micro_usd,"
        " idempotency_key, created_at, updated_at, ended_at)"
        " VALUES (:id, :u, 'planner', 'finished', 'done', 0, :k, now(), now(), now())",
        id=run,
        u=uid,
        k=f"key-{run.hex}",
    )
    api.owner(
        "INSERT INTO agent_steps (id, run_id, user_id, step_no, specialist, result_chars,"
        " created_at) VALUES (:id, :r, :u, 1, 'planner', 0, now())",
        id=uuid4(),
        r=run,
        u=uid,
    )
    api.owner(
        "INSERT INTO study_plans (id, user_id, run_id, goal, plan, created_at)"
        " VALUES (:id, :u, :r, 'Learn recurrent networks', '{}'::jsonb, now())",
        id=uuid4(),
        u=uid,
        r=run,
    )
    for role in ("user", "assistant"):
        message = uuid4()
        api.owner(
            "INSERT INTO messages (id, thread_id, user_id, role, content, status, created_at,"
            " updated_at) VALUES (:id, :t, :u, :r, 'text', 'complete', now(), now())",
            id=message,
            t=thread,
            u=uid,
            r=role,
        )
    api.owner(
        "INSERT INTO memory_extractions (id, user_id, thread_id, last_message_id, from_seq,"
        " to_seq, quiet_since, status, next_attempt_at, created_at)"
        " VALUES (:id, :u, :t, :m, 0, 2, now(), 'pending', now(), now())",
        id=uuid4(),
        u=uid,
        t=thread,
        m=message,
    )
    api.owner(
        "INSERT INTO episodic_entries (id, user_id, kind, concept_id, thread_id, message_id,"
        " payload, idempotency_key, created_at) VALUES (:id, :u, 'rating', :c, :t, :m,"
        ' \'{"rating": "helpful", "block_id": null}\', :k, now())',
        id=uuid4(),
        u=uid,
        c=concept,
        t=thread,
        m=message,
        k=uuid4().hex,
    )
    # A learner's own provider key (the row holds ciphertext; these bytes are only a placeholder).
    api.owner(
        "INSERT INTO byo_keys (id, user_id, provider, key_version, nonce, ciphertext, last_four,"
        " created_at) VALUES (:id, :u, 'anthropic', 1, :n, :c, '0000', now())",
        id=uuid4(),
        u=uid,
        n=b"n" * 12,
        c=b"c" * 48,
    )
    note = uuid4()  # a memory note the learner deleted: the note and its marker both go
    for entry_id, kind, deletes in ((note, "misconception", None), (uuid4(), "deleted", note)):
        api.owner(
            "INSERT INTO episodic_entries (id, user_id, kind, concept_id, payload,"
            " deletes_entry_id, idempotency_key, created_at)"
            ' VALUES (:id, :u, :kind, :c, \'{"text": "note"}\', :d, :k, now())',
            id=entry_id,
            u=uid,
            kind=kind,
            c=concept,
            d=deletes,
            k=uuid4().hex,
        )
    api.owner(
        "INSERT INTO pending_grades (id, user_id, question_id, concept_id, answer_text,"
        " idempotency_key, status, next_attempt_at, created_at)"
        " VALUES (:id, :u, :q, :c, 'my answer', :k, 'pending', now(), now())",
        id=uuid4(),
        u=uid,
        q=question,
        c=concept,
        k=uuid4().hex,
    )
    api.owner(
        "INSERT INTO check_answers (id, user_id, question_id, concept_id, kind, selected_index,"
        " passed, idempotency_key, created_at) VALUES (:id, :u, :q, :c, 'mcq', 1, true, :k, now())",
        id=uuid4(),
        u=uid,
        q=question,
        c=concept,
        k=uuid4().hex,
    )
    api.owner(
        "INSERT INTO verifications (id, user_id, concept_id, status, idempotency_key, created_at,"
        " updated_at) VALUES (:id, :u, :c, 'preparing', :k, now(), now())",
        id=uuid4(),
        u=uid,
        c=concept,
        k=uuid4().hex,
    )
    api.owner(
        "INSERT INTO evidence_events (id, user_id, seq, concept_id, kind, passed,"
        " idempotency_key, config_version, graph_version, occurred_at, created_at)"
        " VALUES (:id, :u, 1, :c, 'check_answer', true, :k, '1', 1, now(), now())",
        id=uuid4(),
        u=uid,
        c=concept,
        k=uuid4().hex,
    )
    api.owner(
        "INSERT INTO knowledge_states (user_id, concept_id, mastery, applied,"
        " config_version, updated_seq, updated_at) VALUES (:u, :c, 900000, true, '1', 1, now())",
        u=uid,
        c=concept,
    )
    api.owner(
        "INSERT INTO misconception_flags (user_id, concept_id, key_point_id, status, updated_seq,"
        " updated_at) VALUES (:u, :c, 'kp_seed', 'open', 1, now())",
        u=uid,
        c=concept,
    )
    own = uuid4()
    api.owner(
        "INSERT INTO questions (id, concept_id, owner_user_id, status, level, kind, stem, options,"
        " answer_index, rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
        " VALUES (:id, :c, :u, 'checked', 'recall', 'mcq', 'Mine?', '[\"a\",\"b\"]', 1, '[]',"
        " ARRAY['kp_main'], 'question_generate@v1', 'fixture', now(), now())",
        id=own,
        c=concept,
        u=uid,
    )
    account, today = uuid4(), datetime.now(UTC).date().replace(day=1)
    api.owner(
        "INSERT INTO budget_accounts (id, user_id, kind, plan, period, created_at, updated_at)"
        " VALUES (:a, :u, 'user', 'free', :p, now(), now())",
        a=account,
        u=uid,
        p=today,
    )
    reserve = uuid4()
    api.owner(
        "INSERT INTO budget_ledger (id, account_id, user_id, kind, amount_musd, expires_at,"
        " created_at) VALUES (:id, :a, :u, 'reserve', 5, now() + interval '1 hour', now())",
        id=reserve,
        a=account,
        u=uid,
    )
    api.owner(
        "INSERT INTO budget_ledger (id, account_id, user_id, kind, amount_musd, reservation_id,"
        " created_at) VALUES (:id, :a, :u, 'settle', 3, :r, now())",
        id=uuid4(),
        a=account,
        u=uid,
        r=reserve,
    )
    api.owner(
        "INSERT INTO budget_map_allowance (user_id, day, used) VALUES (:u, current_date, 1)",
        u=uid,
    )
    export_id = uuid4()
    api.owner(
        "INSERT INTO exports (id, user_id, status, attempts, next_attempt_at, storage_key,"
        " size_bytes, created_at, ready_at, expires_at, ended_at) VALUES (:id, :u, 'ready', 1,"
        " now(), :k, 10, now(), now(), now() + interval '1 day', now())",
        id=export_id,
        u=uid,
        k=f"{export_id}.json",
    )
    (EXPORT_DIR / f"{export_id}.json").write_text("{}", encoding="utf-8")
    api.owner(
        "INSERT INTO memory_resets (id, user_id, status, idempotency_key, attempts,"
        " next_attempt_at, created_at, ended_at) VALUES (:id, :u, 'done', :k, 1, now(), now(),"
        " now())",
        id=uuid4(),
        u=uid,
        k=uuid4().hex,
    )
    api.owner(
        "INSERT INTO reminder_sends (id, user_id, local_date, status, due_count, created_at,"
        " ended_at) VALUES (:id, :u, current_date, 'sent', 1, now(), now())",
        id=uuid4(),
        u=uid,
    )
    # More depth: a learner-key extension with one private concept under the topic.
    base_map, extension, private = uuid4(), uuid4(), uuid4()
    api.owner(
        "INSERT INTO base_maps (id, root_concept_id, prompt_id, model, policy_version, created_at)"
        " VALUES (:m, :c, 'map_prerequisites@v1', 'fixture', 'policy-1', now())",
        m=base_map,
        c=concept,
    )
    api.owner(
        "INSERT INTO map_extensions (id, user_id, base_map_id, parent_concept_id, depth, status,"
        " key_kind, prompt_id, model, lease_until, created_at, ended_at)"
        " VALUES (:e, :u, :m, :c, 1, 'done', 'learner', 'map_extend@v1', 'fixture', now(), now(),"
        " now())",
        e=extension,
        u=uid,
        m=base_map,
        c=concept,
    )
    api.owner(
        "INSERT INTO map_extension_nodes (extension_id, node_id, user_id, concept_id, name,"
        " description, depth, position) VALUES (:e, :n, :u, NULL, 'A private step', '', 2, 0)",
        e=extension,
        n=private,
        u=uid,
    )
    api.owner(
        "INSERT INTO map_extension_edges (extension_id, user_id, src_id, dst_id)"
        " VALUES (:e, :u, :s, :d)",
        e=extension,
        u=uid,
        s=private,
        d=concept,
    )


def seeded_user(api: Api) -> User:
    user = Harness(api).user(confirm=True)
    seed(api, user)
    counts = rows_of(api, user.id)
    assert all(counts.values()), f"the seed left a registered table empty: {counts}"
    return user


def request_deletion(api: Api, user: User, confirm: str = "delete") -> Any:
    return api.client.post("/v1/me/deletion", json={"confirm": confirm}, headers=user.headers())


# The registry against the real schema.


async def _scan(url: str) -> tuple[dict[str, str], list[tuple[str, str]], set[str]]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            owned = {t.name: t.column for t in await user_tables(connection)}
            fks = [
                (str(row[0]), str(row[1]))
                for row in await connection.execute(
                    text(
                        "SELECT conrelid::regclass::text, confrelid::regclass::text"
                        " FROM pg_constraint WHERE contype = 'f'"
                        " AND connamespace = 'public'::regnamespace"
                    )
                )
            ]
            grants = {
                str(row[0])
                for row in await connection.execute(
                    text(
                        "SELECT c.relname FROM pg_class c"
                        " WHERE c.relnamespace = 'public'::regnamespace"
                        " AND c.relkind IN ('r', 'p')"
                        " AND has_table_privilege('synapse_maint', c.oid, 'DELETE')"
                    )
                )
            }
    finally:
        await engine.dispose()
    return owned, fks, grants


def test_every_table_with_an_owner_column_is_in_the_registry(stack: Stack) -> None:
    owned, _, _ = asyncio.run(_scan(stack.migrate_url))
    schema = {t: c for t, c in owned.items() if t not in TEST_ONLY_TABLES}
    assert unregistered(schema) == [], (
        "add the table to synapse/memory/core/registry.py with its delete order, and grant DELETE"
        " to synapse_maint in its migration"
    )


def test_a_table_missing_from_the_registry_is_named() -> None:
    owned = {entry.table: entry.owner_column for entry in ENTRIES} | {"new_things": "user_id"}
    assert unregistered(owned) == ["new_things: has user_id but is not in memory.registry"]


def test_delete_order_follows_the_foreign_keys(stack: Stack) -> None:
    _, fks, _ = asyncio.run(_scan(stack.migrate_url))
    order = {entry.table: entry.delete_order for entry in ENTRIES}
    assert duplicate_orders() == []
    for child, parent in fks:
        if child in order and parent in order and child != parent:
            assert order[child] < order[parent], f"{child} must be deleted before {parent}"
    assert delete_sequence()[-1].table == "users"


def test_the_maintenance_role_can_delete_every_registered_table(stack: Stack) -> None:
    _, _, deletable = asyncio.run(_scan(stack.migrate_url))
    assert {entry.table for entry in ENTRIES} <= deletable


def test_only_byo_keys_is_deleted_by_the_app_role(stack: Stack) -> None:
    _, _, deletable = asyncio.run(_scan(stack.migrate_url))
    engine_url = stack.app_url

    async def app_may() -> set[str]:
        engine = create_async_engine(engine_url, poolclass=NullPool)
        try:
            async with engine.connect() as connection:
                rows = await connection.execute(
                    text(
                        "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace"
                        " AND relkind = 'r' AND relname IN (SELECT unnest(CAST(:t AS text[])))"
                        " AND has_table_privilege('synapse_app', oid, 'DELETE')"
                    ),
                    {"t": [e.table for e in ENTRIES]},
                )
                return {str(row[0]) for row in rows}
        finally:
            await engine.dispose()

    # The learner's own key row is deleted by the app role: the DELETE route removes it under
    # row-level security. So is the learner's own provider link, when a password reset unlinks an
    # address that was never proven. Every other user table goes through the maintenance role.
    assert asyncio.run(app_may()) == {"byo_keys", "oauth_accounts"}
    assert deletable  # the maintenance role holds them


# The request.


def test_requesting_deletion_marks_the_account_and_ends_every_session(
    api: Api, logs: LogCapture
) -> None:
    user = Harness(api).user(confirm=True)
    second = api.post("sign-in", {"email": user.email, "password": PASSWORD})
    assert second.status_code == 200
    api.client.cookies.clear()

    response = request_deletion(api, user)
    assert response.status_code == 202
    assert response.json() == {"status": "deleting"}
    assert SESSION_COOKIE in response.headers["set-cookie"]  # cleared
    (row,) = api.owner("SELECT status, deletion_requested_at FROM users WHERE id = :u", u=user.id)
    assert row.status == "deleting"
    assert row.deletion_requested_at is not None
    live = api.owner(
        "SELECT count(*) AS n FROM sessions WHERE user_id = :u AND revoked_at IS NULL", u=user.id
    )
    assert live[0].n == 0
    assert api.client.get("/v1/me", headers=user.headers()).status_code == 401
    audit = api.owner(
        "SELECT event_type FROM audit_events WHERE actor_user_id = :u AND event_type = :e",
        u=user.id,
        e=EventType.ACCOUNT_DELETION_REQUESTED,
    )
    assert len(audit) == 1
    (event,) = logs.events("account_deletion_requested")
    assert event["user_ref"] == user_ref(user.id)
    assert user.email not in logs.text
    assert str(user.id) not in logs.text


@pytest.mark.parametrize("typed", ["", "remove", "delet", "yes"])
def test_the_confirm_word_is_required(api: Api, typed: str) -> None:
    user = Harness(api).user(confirm=True)
    response = request_deletion(api, user, typed)
    assert response.status_code == 422
    assert response.json()["code"] == "deletion_not_confirmed"
    assert api.client.get("/v1/me", headers=user.headers()).status_code == 200


def test_the_confirm_word_ignores_case_and_spaces(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    assert request_deletion(api, user, "  Delete ").status_code == 202


def test_the_request_needs_a_session_and_the_csrf_header(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    assert api.client.post("/v1/me/deletion", json={"confirm": "delete"}).status_code == 401
    cookie = {"Cookie": f"{SESSION_COOKIE}={user.token}"}
    response = api.client.post("/v1/me/deletion", json={"confirm": "delete"}, headers=cookie)
    assert response.status_code == 403
    assert response.json()["code"] == "csrf_failed"


def test_the_job_message_is_sent_after_the_request(api: Api) -> None:
    sent: list[tuple[str, list[str]]] = []

    class Recorder:
        def send_task(self, name: str, args: list[str], **_: Any) -> None:
            sent.append((name, args))

        def close(self) -> None: ...

    api.client.app.state.celery = Recorder()  # type: ignore[attr-defined]
    user = Harness(api).user(confirm=True)
    assert request_deletion(api, user).status_code == 202
    assert sent == [("synapse.account.delete", [str(user.id)])]


def test_signing_in_during_the_window_shows_the_message_and_creates_nothing(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    assert request_deletion(api, user).status_code == 202
    before = api.owner("SELECT count(*) AS n FROM sessions WHERE user_id = :u", u=user.id)[0].n
    audit_before = api.owner("SELECT count(*) AS n FROM audit_events")[0].n

    refused = api.post("sign-in", {"email": user.email, "password": PASSWORD})
    assert refused.status_code == 409
    assert refused.json()["code"] == "account_deleting"
    assert refused.json()["detail"] == SAME_MESSAGE
    assert SESSION_COOKIE not in refused.headers.get("set-cookie", "")
    after = api.owner("SELECT count(*) AS n FROM sessions WHERE user_id = :u", u=user.id)[0].n
    assert after == before
    assert api.owner("SELECT count(*) AS n FROM audit_events")[0].n == audit_before

    wrong = api.post("sign-in", {"email": user.email, "password": "not the right one 123"})
    assert wrong.status_code == 401  # a stranger learns nothing about the account's state


def test_signing_in_with_a_linked_provider_during_the_window_is_refused(api: Api) -> None:
    from tests.integration import fake_oauth

    user = Harness(api).user(confirm=True)
    assert request_deletion(api, user).status_code == 202
    provider: fake_oauth.FakeProvider = api.client.app.state.fake_oauth  # type: ignore[attr-defined]
    code = provider.grant("github", user.github_subject, user.email)
    response = fake_oauth.flow(api, "github", code)
    assert response.status_code == 303
    assert response.headers["location"].endswith("/sign-in?error=account_deleting")
    assert SESSION_COOKIE not in response.headers.get("set-cookie", "")
    live = api.owner(
        "SELECT count(*) AS n FROM sessions WHERE user_id = :u AND revoked_at IS NULL", u=user.id
    )
    assert live[0].n == 0


def test_new_jobs_are_refused_while_the_account_is_deleting(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    seed(api, user)
    assert request_deletion(api, user).status_code == 202
    for method, path, body in (
        ("POST", "/v1/topics", {"text": "transformers"}),
        ("POST", f"/v1/concepts/{uuid4()}/thread", None),
        ("POST", f"/v1/concepts/{uuid4()}/know", {"idempotency_key": uuid4().hex}),
    ):
        response = api.client.request(method, path, json=body, headers=user.headers())
        assert response.status_code == 401, path
    # A queued grade of a deleting user is not listed for the sweeper.
    sched = asyncio.run(_due_grades(api.stack, user.id))
    assert sched == []


def test_the_archive_files_of_a_deleted_account_are_removed(api: Api) -> None:
    user = seeded_user(api)
    (row,) = api.owner("SELECT storage_key FROM exports WHERE user_id = :u", u=user.id)
    key = row.storage_key
    assert (EXPORT_DIR / key).is_file()
    request_deletion(api, user)
    assert run_job(api.stack, FakeEraser(), user.id) == "deleted"
    assert not (EXPORT_DIR / key).exists()


def test_a_write_that_starts_before_the_sessions_are_revoked_is_still_refused(api: Api) -> None:
    user = seeded_user(api)
    # The status flips but the session is still valid: a request that began just before the
    # deletion request committed. The write itself checks the account.
    api.owner(
        "UPDATE users SET status = 'deleting', deletion_requested_at = now() WHERE id = :u",
        u=user.id,
    )
    before = rows_of(api, user.id)
    for method, path, body in (
        ("POST", "/v1/topics", {"text": "transformers"}),
        ("POST", f"/v1/concepts/{uuid4()}/thread", None),
    ):
        response = api.client.request(method, path, json=body, headers=user.headers())
        assert response.status_code == 409, path
        assert response.json()["code"] == "account_deleting"
    assert rows_of(api, user.id) == before


async def _due_grades(stack: Stack, user_id: UUID) -> list[UUID]:
    db = SchedDatabase(stack.sched_url)
    try:
        async with db.system_tx() as system:
            rows = await system.session.execute(
                text("SELECT id FROM due_pending_grades WHERE user_id = :u"), {"u": user_id}
            )
            return [row.id for row in rows]
    finally:
        await db.dispose()


# The job.


def test_the_job_leaves_no_row_keyed_to_the_user(api: Api, logs: LogCapture) -> None:
    a, b = seeded_user(api), seeded_user(api)
    assert request_deletion(api, a).status_code == 202
    ref = user_ref(a.id)
    eraser = FakeEraser()
    eraser.traces[ref] = 4
    other_before = rows_of(api, b.id)

    assert run_job(api.stack, eraser, a.id) == "deleted"

    assert rows_of(api, a.id) == {entry.table: 0 for entry in ENTRIES}
    assert users_count(api, a.id) == 0
    assert eraser.traces == {}  # Langfuse confirmed empty
    assert eraser.calls == [ref, ref]  # before the rows, and again once they are gone
    assert rows_of(api, b.id) == other_before  # nobody else's data was touched
    assert users_count(api, b.id) == 1
    (event,) = logs.events("account_deleted")
    assert event["user_ref"] == ref
    assert str(a.id) not in logs.text
    assert a.email not in logs.text


def test_the_langfuse_traces_are_erased_and_confirmed_before_any_row_is_deleted(
    api: Api,
) -> None:
    user = seeded_user(api)
    assert request_deletion(api, user).status_code == 202
    eraser = FakeEraser(lag=1)
    eraser.traces[user_ref(user.id)] = 2

    with pytest.raises(TracesRemainError):
        run_job(api.stack, eraser, user.id)
    assert users_count(api, user.id) == 1  # nothing deleted while traces remain
    assert all(rows_of(api, user.id).values())

    assert run_job(api.stack, eraser, user.id) == "deleted"
    assert len(eraser.calls) == 3
    assert users_count(api, user.id) == 0


class ScriptedEraser:
    """Answers each `erase` call with the next figure in `remaining`."""

    def __init__(self, remaining: list[int]) -> None:
        self.remaining = list(remaining)
        self.calls: list[str] = []

    async def erase(self, user_ref: str) -> int:
        self.calls.append(user_ref)
        return self.remaining.pop(0)


def test_traces_left_after_the_rows_are_gone_are_erased_by_the_retry(api: Api) -> None:
    user = seeded_user(api)
    assert request_deletion(api, user).status_code == 202
    ref = user_ref(user.id)
    # Clean before the delete, then a late trace the last pass cannot yet confirm gone.
    eraser = ScriptedEraser([0, 3, 0])

    with pytest.raises(TracesRemainError):
        run_job(api.stack, eraser, user.id)  # type: ignore[arg-type]
    assert users_count(api, user.id) == 0  # the rows are gone, the account is not yet "deleted"

    assert run_job(api.stack, eraser, user.id) == "already_deleted"  # type: ignore[arg-type]
    assert eraser.calls == [ref, ref, ref]
    assert eraser.remaining == []


def test_a_reply_that_starts_after_the_first_check_stops_the_delete(api: Api) -> None:
    user = seeded_user(api)
    (thread,) = api.owner("SELECT id FROM tutor_threads WHERE user_id = :u", u=user.id)
    assert request_deletion(api, user).status_code == 202

    class StartsAReply(FakeEraser):
        async def erase(self, user_ref: str) -> int:
            def start() -> None:
                api.owner(
                    "INSERT INTO messages (id, thread_id, user_id, role, content, status,"
                    " created_at, updated_at) VALUES (:id, :t, :u, 'assistant', '', 'streaming',"
                    " now(), now())",
                    id=uuid4(),
                    t=thread.id,
                    u=user.id,
                )

            await asyncio.to_thread(start)
            return await super().erase(user_ref)

    before = rows_of(api, user.id)
    with pytest.raises(DeletionWaitError):
        run_job(api.stack, StartsAReply(), user.id)
    assert users_count(api, user.id) == 1
    assert rows_of(api, user.id)["messages"] == before["messages"] + 1  # nothing deleted


def test_the_job_waits_for_the_running_leases_to_end(api: Api) -> None:
    user = seeded_user(api)
    (thread,) = api.owner("SELECT id FROM tutor_threads WHERE user_id = :u", u=user.id)
    api.owner(
        "INSERT INTO messages (id, thread_id, user_id, role, content, status, created_at,"
        " updated_at) VALUES (:id, :t, :u, 'assistant', 'so far', 'streaming', now(), :at)",
        id=uuid4(),
        t=thread.id,
        u=user.id,
        at=datetime.now(UTC),
    )
    assert request_deletion(api, user).status_code == 202
    eraser = FakeEraser()

    with pytest.raises(DeletionWaitError):
        run_job(api.stack, eraser, user.id)
    assert users_count(api, user.id) == 1
    assert eraser.calls == []  # nothing erased either

    # The reply goes silent for longer than its lease: the lease has ended.
    api.owner(
        "UPDATE messages SET updated_at = :at WHERE user_id = :u AND status = 'streaming'",
        u=user.id,
        at=datetime.now(UTC) - timedelta(minutes=6),
    )
    assert run_job(api.stack, eraser, user.id) == "deleted"
    assert rows_of(api, user.id) == {entry.table: 0 for entry in ENTRIES}


def test_the_job_never_deletes_an_active_account(api: Api) -> None:
    user = seeded_user(api)
    eraser = FakeEraser()
    assert run_job(api.stack, eraser, user.id) == "not_deleting"
    assert users_count(api, user.id) == 1
    assert eraser.calls == []


def test_the_job_is_idempotent(api: Api) -> None:
    a, b = seeded_user(api), seeded_user(api)
    assert request_deletion(api, a).status_code == 202
    eraser = FakeEraser()
    assert run_job(api.stack, eraser, a.id) == "deleted"
    tombstones = api.owner("SELECT user_ref, deleted_at FROM deletion_tombstones")
    deleted_events = api.owner("SELECT id FROM audit_events WHERE event_type = 'account_deleted'")

    assert run_job(api.stack, eraser, a.id) == "already_deleted"
    assert run_job(api.stack, eraser, a.id) == "already_deleted"

    assert api.owner("SELECT user_ref, deleted_at FROM deletion_tombstones") == tombstones
    assert (
        api.owner("SELECT id FROM audit_events WHERE event_type = 'account_deleted'")
        == deleted_events
    )
    assert users_count(api, b.id) == 1
    assert run_job(api.stack, eraser, uuid4()) == "unknown"  # never existed: nothing to do


def test_a_failed_database_step_rolls_everything_back_and_a_retry_finishes(api: Api) -> None:
    user = seeded_user(api)
    assert request_deletion(api, user).status_code == 202
    # A row the job's last step cannot delete: a foreign key from a table it does not know.
    api.owner("CREATE TABLE IF NOT EXISTS zz_blocker (user_id uuid REFERENCES users (id))")
    api.owner("INSERT INTO zz_blocker (user_id) VALUES (:u)", u=user.id)
    before = rows_of(api, user.id)
    eraser = FakeEraser()
    try:
        with pytest.raises(Exception, match=r"foreign key|zz_blocker|permission"):
            run_job(api.stack, eraser, user.id)
        assert rows_of(api, user.id) == before  # one transaction: nothing half deleted
        assert (
            api.owner(
                "SELECT user_ref FROM deletion_tombstones WHERE user_ref = :r", r=user_ref(user.id)
            )
            == []
        )
    finally:
        api.owner("DROP TABLE zz_blocker")
    assert run_job(api.stack, eraser, user.id) == "deleted"  # the retry succeeds
    assert users_count(api, user.id) == 0
    assert len(eraser.calls) == 3


def test_audit_entries_are_anonymised_not_deleted(api: Api) -> None:
    user = seeded_user(api)
    other = Harness(api).user(confirm=True)
    mine = api.owner("SELECT id FROM audit_events WHERE actor_user_id = :u", u=user.id)
    assert len(mine) >= 3  # sign-in, session, link, the deletion request below
    assert request_deletion(api, user).status_code == 202
    mine_ids = [
        row.id
        for row in api.owner("SELECT id FROM audit_events WHERE actor_user_id = :u", u=user.id)
    ]
    others_before = api.owner(
        "SELECT * FROM audit_events WHERE actor_user_id = :u ORDER BY id", u=other.id
    )

    assert run_job(api.stack, FakeEraser(), user.id) == "deleted"

    kept = api.owner(
        "SELECT id, actor_user_id, actor_kind, ip_hash, event_type, result, occurred_at"
        " FROM audit_events WHERE id = ANY(:ids)",
        ids=mine_ids,
    )
    assert len(kept) == len(mine_ids)  # the history stays
    assert all(r.actor_user_id is None and r.actor_kind == "anonymous" for r in kept)
    assert all(r.ip_hash is None for r in kept)
    assert {r.event_type for r in kept} >= {"sign_in", "account_deletion_requested"}
    assert api.owner("SELECT id FROM audit_events WHERE actor_user_id = :u", u=user.id) == []
    assert (
        api.owner("SELECT * FROM audit_events WHERE actor_user_id = :u ORDER BY id", u=other.id)
        == others_before
    )
    (done,) = api.owner(
        "SELECT actor_user_id, actor_kind FROM audit_events WHERE event_type = 'account_deleted'"
        " ORDER BY occurred_at DESC LIMIT 1"
    )
    assert done.actor_user_id is None


def test_a_tombstone_records_the_keyed_hash_never_the_id_or_email(api: Api) -> None:
    user = seeded_user(api)
    assert request_deletion(api, user).status_code == 202
    assert run_job(api.stack, FakeEraser(), user.id) == "deleted"
    (row,) = api.owner("SELECT * FROM deletion_tombstones WHERE user_ref = :r", r=user_ref(user.id))
    assert row.requested_at <= row.deleted_at
    stored = " ".join(str(value) for value in row)
    assert str(user.id) not in stored
    assert user.email not in stored


def test_the_same_email_signs_up_again_as_a_new_empty_account(api: Api) -> None:
    user = seeded_user(api)
    assert request_deletion(api, user).status_code == 202
    assert run_job(api.stack, FakeEraser(), user.id) == "deleted"

    api.sign_up(user.email)
    (fresh,) = api.owner("SELECT id, status FROM users WHERE email = :e", e=user.email)
    assert fresh.id != user.id
    assert fresh.status == "active"
    counts = rows_of(api, fresh.id)
    assert counts["users"] == 1
    assert counts["email_tokens"] == 1  # the new confirmation link, nothing carried over
    assert sum(n for table, n in counts.items() if table not in {"users", "email_tokens"}) == 0
    token = api.last_token("/confirm")
    assert api.post("confirm-email", {"token": token}).status_code == 204
    assert api.post("sign-in", {"email": user.email, "password": PASSWORD}).status_code == 200


def test_the_sweeper_sends_a_lost_deletion_again_once(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    assert request_deletion(api, user).status_code == 202
    sent: list[UUID] = []
    claimed: set[UUID] = set()

    async def claim(user_id: UUID) -> bool:
        if user_id in claimed:
            return False
        claimed.add(user_id)
        return True

    async def dispatch(user_id: UUID) -> None:
        sent.append(user_id)

    async def sweep(now: datetime) -> int:
        sched = SchedDatabase(api.stack.sched_url)
        try:
            return await memory.sweep_deletions(
                sched_db=sched, claim=claim, dispatch=dispatch, now=now
            )
        finally:
            await sched.dispose()

    assert asyncio.run(sweep(datetime.now(UTC))) == 0  # just requested: its message is in flight
    later = datetime.now(UTC) + timedelta(minutes=20)
    assert asyncio.run(sweep(later)) >= 1
    assert user.id in sent
    sent.clear()
    assert asyncio.run(sweep(later)) == 0  # claimed: not sent again
    assert sent == []


def test_the_app_role_cannot_delete_or_anonymise(stack: Stack) -> None:
    async def attempt(sql: str) -> str:
        db = Database(stack.app_url)
        try:
            async with db.user_tx(uuid4()) as uow:
                await uow.session.execute(text(sql))
        except Exception as error:
            return type(error).__name__
        finally:
            await db.dispose()
        return "allowed"

    assert asyncio.run(attempt("DELETE FROM users")) == "ProgrammingError"
    assert (
        asyncio.run(attempt("UPDATE audit_events SET actor_user_id = NULL")) == "ProgrammingError"
    )
    assert asyncio.run(attempt("SELECT 1 FROM deletion_tombstones")) == "ProgrammingError"


def test_the_maintenance_role_sees_one_user_at_a_time(api: Api) -> None:
    a, b = seeded_user(api), seeded_user(api)

    async def count_visible() -> tuple[int, int]:
        maint = MaintDatabase(api.stack.maint_url)
        try:
            async with maint.maint_tx(a.id) as uow:
                users = await uow.session.scalar(text("SELECT count(*) FROM users"))
                evidence = await uow.session.scalar(text("SELECT count(*) FROM evidence_events"))
            return int(users or 0), int(evidence or 0)
        finally:
            await maint.dispose()

    users, evidence = asyncio.run(count_visible())
    assert users == 1
    assert evidence == rows_of(api, a.id)["evidence_events"]
    assert b.id != a.id


def insert_run(api: Api, user_id: UUID, *, status: str, lease_until: datetime | None) -> UUID:
    run = uuid4()
    api.owner(
        "INSERT INTO agent_runs (id, user_id, route, status, cost_micro_usd, idempotency_key,"
        " reserved_musd, lease_until, created_at, updated_at)"
        " VALUES (:id, :u, 'tutor', :status, 0, :k, 0, :lease, now(), now())",
        id=run,
        u=user_id,
        status=status,
        k=f"del-{run.hex}",
        lease=lease_until,
    )
    return run


def test_a_running_agent_run_is_asked_to_stop_and_the_job_waits_for_its_worker(api: Api) -> None:
    user = seeded_user(api)
    run = insert_run(
        api, user.id, status="running", lease_until=datetime.now(UTC) + timedelta(minutes=2)
    )
    assert request_deletion(api, user).status_code == 202
    eraser = FakeEraser()

    with pytest.raises(DeletionWaitError):
        run_job(api.stack, eraser, user.id)
    assert users_count(api, user.id) == 1
    assert eraser.calls == []  # no trace is erased while the worker may still write one
    (state,) = api.owner("SELECT status, cancel_requested FROM agent_runs WHERE id = :r", r=run)
    assert (state.status, state.cancel_requested) == ("running", True)  # asked to stop, committed

    # The worker stops at its next step and ends the run; its lease is cleared with the row.
    api.owner(
        "UPDATE agent_runs SET status = 'finished', stop_reason = 'done', cancelled = true,"
        " lease_until = NULL, ended_at = now() WHERE id = :r",
        r=run,
    )
    assert run_job(api.stack, eraser, user.id) == "deleted"
    counts = rows_of(api, user.id)
    assert counts["agent_runs"] == 0 and counts["agent_steps"] == 0


def test_a_running_run_whose_lease_ran_out_does_not_hold_the_deletion(api: Api) -> None:
    user = seeded_user(api)
    insert_run(api, user.id, status="running", lease_until=datetime.now(UTC) - timedelta(minutes=1))
    assert request_deletion(api, user).status_code == 202
    assert run_job(api.stack, FakeEraser(), user.id) == "deleted"


def test_a_queued_run_ends_and_its_stream_and_request_are_forgotten(api: Api) -> None:
    user = seeded_user(api)
    queued = insert_run(api, user.id, status="queued", lease_until=None)
    assert request_deletion(api, user).status_code == 202
    forgotten: list[list[UUID]] = []

    async def forget(run_ids: Sequence[UUID]) -> None:
        forgotten.append(list(run_ids))

    assert run_job(api.stack, FakeEraser(), user.id, forget_runs=forget) == "deleted"
    assert forgotten and queued in forgotten[0]
    assert rows_of(api, user.id)["agent_runs"] == 0
