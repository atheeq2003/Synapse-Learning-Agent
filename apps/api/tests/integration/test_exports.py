"""Export everything on real Postgres: request, job, ready, download and audit; expiry; retries.

The routes run on the real app. The job runs through `memory.export` with the database objects the
worker uses, and a store that writes to the folder the app's download links point at.
"""

import asyncio
import json
from collections.abc import Coroutine, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.memory import export as exports
from synapse.memory import export_archive
from synapse.memory.core import exports as rules
from synapse.memory.core.registry import ENTRIES
from synapse.memory.storage import LocalStore
from synapse.platform.db import Database, SchedDatabase
from synapse.platform.jobs import EXPORT_TASK
from tests.integration.conftest import (
    API_BASE_URL,
    EXPORT_DIR,
    EXPORT_LINK_SECRET,
    Stack,
)
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_map_stream import vector

pytestmark = pytest.mark.integration

STORE = LocalStore(EXPORT_DIR, base_url=API_BASE_URL, secret=EXPORT_LINK_SECRET.encode())


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


class Recorder:
    """Stands in for the Celery app: records the messages the routes send."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, list[str]]] = []

    def send_task(self, name: str, args: list[str], **_: Any) -> None:
        self.sent.append((name, args))

    def close(self) -> None: ...


class FailingStore:
    """A store that is down: every write fails with a transient error."""

    async def put(self, key: str, body: bytes, *, now: datetime) -> None:
        raise OSError("the store is unreachable")

    async def delete(self, key: str, *, now: datetime) -> None:
        raise OSError("the store is unreachable")

    def download_url(self, key: str, *, now: datetime) -> str:
        raise OSError("the store is unreachable")


def run_async[T](work: Coroutine[Any, Any, T]) -> T:
    """Run one coroutine that opens its own database objects (one event loop per call)."""
    return asyncio.run(work)


async def with_databases(stack: Stack, work: Any) -> Any:
    database = Database(stack.app_url)
    sched = SchedDatabase(stack.sched_url)
    try:
        return await work(database, sched)
    finally:
        await database.dispose()
        await sched.dispose()


def owner(stack: Stack, sql: str, **params: Any) -> list[Any]:
    async def go() -> list[Any]:
        engine = create_async_engine(stack.migrate_url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                result = await connection.execute(text(sql), params)
                return list(result.fetchall()) if result.returns_rows else []
        finally:
            await engine.dispose()

    return run_async(go())


def run_job(stack: Stack, export_id: UUID, now: datetime, store: Any = STORE) -> exports.Attempt:
    async def work(database: Database, sched: SchedDatabase) -> exports.Attempt:
        return await exports.run(
            sched_db=sched,
            database=database,
            store=store,
            export_id=export_id,
            now=now,
        )

    result: exports.Attempt = run_async(with_databases(stack, work))
    return result


def sweep(stack: Stack, now: datetime) -> int:
    """One sweep. Nothing is sent again: the claim refuses every message."""

    async def allow(_: UUID) -> bool:
        return False

    async def dispatch(*_: Any) -> None:
        raise AssertionError("the claim refused every message")

    async def work(database: Database, sched: SchedDatabase) -> int:
        return await exports.sweep(
            sched_db=sched,
            database=database,
            store=STORE,
            claim=allow,
            dispatch=dispatch,
            now=now,
        )

    total: int = run_async(with_databases(stack, work))
    return total


def request_export(api: Api, user: User) -> Any:
    return api.client.post("/v1/exports", headers=user.headers())


def status_of(api: Api, user: User, export_id: str) -> Any:
    return api.client.get(f"/v1/exports/{export_id}", headers=user.headers())


def audit_types(stack: Stack, user: User) -> list[str]:
    rows_found = owner(
        stack,
        "SELECT event_type FROM audit_events WHERE actor_user_id = :u"
        " AND event_type IN ('export_requested', 'export_downloaded') ORDER BY occurred_at",
        u=user.id,
    )
    return [row.event_type for row in rows_found]


def add_learning_history(stack: Stack, user: User) -> str:
    """A topic the learner started, so the archive has something to hold. Returns its text."""
    text = f"exports {uuid4().hex[:8]}"
    owner(
        stack,
        "INSERT INTO user_topics (id, user_id, raw_text, status, policy_version, prompt_id,"
        " model, senses, created_at) VALUES (:id, :u, :t, 'needs_sense', 'test', 'test', 'test',"
        " CAST('[]' AS jsonb), now())",
        id=uuid4(),
        u=user.id,
        t=text,
    )
    return text


def test_request_ready_download_and_audit(api: Api, stack: Stack) -> None:
    recorder = Recorder()
    api.client.app.state.celery = recorder  # type: ignore[attr-defined]
    harness = Harness(api)
    user, other = harness.user(confirm=True), harness.user(confirm=True)
    own_topic = add_learning_history(stack, user)
    other_topic = add_learning_history(stack, other)

    first = request_export(api, user)
    assert first.status_code == 202, first.text
    body = first.json()
    assert body["status"] == "queued"
    assert recorder.sent == [(EXPORT_TASK, [body["id"]])]

    again = request_export(api, user)
    assert again.json()["id"] == body["id"]  # the queued export is returned, not doubled
    assert len(recorder.sent) == 1  # and no second message is sent

    export_id = UUID(body["id"])
    now = datetime.now(UTC)
    assert run_job(stack, export_id, now).outcome == "done"

    ready = status_of(api, user, body["id"]).json()
    assert ready["status"] == "ready"
    assert ready["expires_at"] is not None

    redirect = api.client.get(
        f"/v1/exports/{body['id']}/download", headers=user.headers(), follow_redirects=False
    )
    assert redirect.status_code == 302, redirect.text
    link = urlsplit(redirect.headers["location"])
    assert link.path.startswith("/v1/exports/files/")
    archive = api.client.get(f"{link.path}?{link.query}")
    assert archive.status_code == 200, archive.text
    document = json.loads(archive.content)
    assert document["export_version"] == rules.EXPORT_VERSION
    assert sorted(document["sections"]) == sorted(rules.ARCHIVE_SECTIONS)
    assert other_topic not in archive.text  # only the learner's own rows
    assert str(other.id) not in archive.text
    assert str(user.id) not in archive.text
    assert own_topic in archive.text  # the topic the learner started is in the archive
    assert document["sections"]["topics"]

    assert audit_types(stack, user) == ["export_requested", "export_downloaded"]
    assert audit_types(stack, other) == []
    # The access log shows the same two events to the learner, and nothing of theirs to the other.
    log = [
        item["event"]
        for item in api.client.get("/v1/audit/events", headers=user.headers()).json()["items"]
    ]
    assert [event for event in reversed(log) if event.startswith("export_")] == [
        "export_requested",
        "export_downloaded",
    ]
    other_log = api.client.get("/v1/audit/events", headers=other.headers()).json()["items"]
    assert not [item for item in other_log if item["event"].startswith("export_")]


def test_the_download_of_a_queued_export_is_not_ready(api: Api, stack: Stack) -> None:
    api.client.app.state.celery = Recorder()  # type: ignore[attr-defined]
    user = Harness(api).user(confirm=True)
    export_id = request_export(api, user).json()["id"]
    response = api.client.get(f"/v1/exports/{export_id}/download", headers=user.headers())
    assert response.status_code == 409
    assert response.json()["code"] == "export_not_ready"
    assert audit_types(stack, user) == ["export_requested"]  # the refused download is not audited


def test_an_expired_archive_is_deleted_and_its_download_is_gone(api: Api, stack: Stack) -> None:
    api.client.app.state.celery = Recorder()  # type: ignore[attr-defined]
    user = Harness(api).user(confirm=True)
    export_id = request_export(api, user).json()["id"]
    made = datetime.now(UTC)
    assert run_job(stack, UUID(export_id), made).outcome == "done"
    stored = rows_of_export(stack, export_id)
    assert stored and stored[0].storage_key is not None
    path = EXPORT_DIR / stored[0].storage_key
    assert path.is_file()

    # Before 24 hours the sweep leaves it alone.
    sweep(stack, made + timedelta(hours=23))
    assert path.is_file()

    sweep(stack, made + timedelta(hours=25))
    assert not path.exists()
    assert rows_of_export(stack, export_id)[0].status == "expired"
    response = api.client.get(f"/v1/exports/{export_id}/download", headers=user.headers())
    assert response.status_code == 410
    assert response.json()["code"] == "export_expired"


def test_transient_failures_retry_with_backoff_then_fail_the_row(api: Api, stack: Stack) -> None:
    api.client.app.state.celery = Recorder()  # type: ignore[attr-defined]
    user = Harness(api).user(confirm=True)
    export_id = UUID(request_export(api, user).json()["id"])
    now = datetime.now(UTC)
    countdowns: list[int | None] = []
    for attempt in range(1, len(rules.RETRY_COUNTDOWNS) + 2):
        result = run_job(stack, export_id, now + timedelta(minutes=attempt), FailingStore())
        countdowns.append(result.countdown)
        if result.outcome == "failed":
            break
    assert countdowns == [*rules.RETRY_COUNTDOWNS, None]
    stored = rows_of_export(stack, str(export_id))[0]
    assert stored.status == "failed"
    assert stored.attempts == len(rules.RETRY_COUNTDOWNS) + 1
    shown = status_of(api, user, str(export_id)).json()
    assert shown["status"] == "failed"
    response = api.client.get(f"/v1/exports/{export_id}/download", headers=user.headers())
    assert response.status_code == 409

    # A failed export is not queued, so asking again makes a new one.
    retried = request_export(api, user)
    assert retried.status_code == 202
    assert retried.json()["id"] != str(export_id)


def test_the_archive_has_a_section_for_every_registered_export(stack: Stack) -> None:
    """The schema test: every registry entry that is exported names a section of the archive,
    and a real archive holds exactly those sections."""
    registered = {entry.export for entry in ENTRIES if entry.export is not None}
    assert registered <= set(rules.ARCHIVE_SECTIONS)

    user = uuid4()
    owner(
        stack,
        "INSERT INTO users (id, email, password_hash, status) VALUES (:id, :e, 'x', 'active')",
        id=user,
        e=f"{user.hex}@example.test",
    )
    concept = uuid4()
    owner(
        stack,
        "INSERT INTO concepts (id, name, description, embedding, created_at)"
        " VALUES (:id, 'Schema concept', 'A thing', CAST(:v AS vector), now())",
        id=concept,
        v=vector(),
    )

    async def collect(database: Database, sched: SchedDatabase) -> dict[str, Any]:
        async with database.user_tx(user) as uow:
            return await export_archive.collect(uow, now=datetime.now(UTC))

    sections: dict[str, Any] = run_async(with_databases(stack, collect))
    assert sorted(sections) == sorted(rules.ARCHIVE_SECTIONS)
    assert sections["account"] and sections["account"][0]["created_at"]
    assert sections["knowledge_states"] == []


def rows_of_export(stack: Stack, export_id: str) -> list[Any]:
    return owner(
        stack,
        "SELECT status, storage_key, attempts FROM exports WHERE id = :id",
        id=UUID(export_id),
    )


def test_the_archive_holds_the_runs_steps_and_plans_of_the_learner(stack: Stack) -> None:
    user, run = uuid4(), uuid4()
    owner(
        stack,
        "INSERT INTO users (id, email, password_hash, status) VALUES (:id, :e, 'x', 'active')",
        id=user,
        e=f"{user.hex}@example.test",
    )
    owner(
        stack,
        "INSERT INTO agent_runs (id, user_id, route, status, stop_reason, answer, cost_micro_usd,"
        " idempotency_key, reserved_musd, created_at, updated_at, ended_at)"
        " VALUES (:id, :u, 'tutor', 'finished', 'done', 'Try the chain rule.', 120, :k, 0,"
        " now(), now(), now())",
        id=run,
        u=user,
        k=f"exp-{run.hex}",
    )
    owner(
        stack,
        "INSERT INTO agent_steps (id, run_id, user_id, step_no, specialist, tool_name,"
        " result_chars, input_tokens, output_tokens, cost_micro_usd, created_at)"
        " VALUES (:id, :r, :u, 1, 'tutor', 'prerequisite_states', 42, 300, 80, 55, now())",
        id=uuid4(),
        r=run,
        u=user,
    )
    owner(
        stack,
        "INSERT INTO study_plans (id, user_id, run_id, goal, due_on, daily_minutes, status,"
        " start_on, accepted_at, plan, created_at)"
        " VALUES (:id, :u, :r, 'Learn backpropagation', CURRENT_DATE + 7, 30, 'accepted',"
        " CURRENT_DATE, now(), '{\"days\": []}'::jsonb, now())",
        id=uuid4(),
        u=user,
        r=run,
    )

    async def collect(database: Database, sched: SchedDatabase) -> dict[str, Any]:
        async with database.user_tx(user) as uow:
            return await export_archive.collect(uow, now=datetime.now(UTC))

    sections: dict[str, Any] = run_async(with_databases(stack, collect))
    (archived_run,) = sections["agent_runs"]
    assert archived_run["answer"] == "Try the chain rule."
    assert archived_run["cost_micro_usd"] == 120
    (step,) = sections["agent_steps"]
    assert step["run_id"] == str(run)
    assert (step["tool"], step["input_tokens"], step["cost_micro_usd"]) == (
        "prerequisite_states",
        300,
        55,
    )
    assert "argument_digest" not in step and "result_digest" not in step
    (plan,) = sections["study_plans"]
    assert (plan["status"], plan["daily_minutes"], plan["accepted_at"] is not None) == (
        "accepted",
        30,
        True,
    )
