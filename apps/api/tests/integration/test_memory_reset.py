"""Delete memory on real Postgres: the request, the job under the maintenance role, what it clears
and keeps, cancelling pending jobs first, idempotency, retries and the sweep.

The routes run on the real app. The job runs through `memory.reset` with the database objects the
worker uses.
"""

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from synapse.http.session import SESSION_COOKIE
from synapse.learning import service as learning
from synapse.memory import reset as resets
from synapse.memory.core import exports as archives
from synapse.memory.core import resets as rules
from synapse.memory.core.registry import ENTRIES, reset_sequence
from synapse.memory.storage import LocalStore
from synapse.platform.db import Database, MaintDatabase, SchedDatabase
from synapse.platform.jobs import RESET_TASK
from tests.integration.conftest import EXPORT_DIR, Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_account_deletion import rows_of, seeded_user
from tests.integration.test_identity import PASSWORD, Api
from tests.telemetry import LogCapture

pytestmark = pytest.mark.integration

CLEARED = {entry.table for entry in reset_sequence()}
KEPT = {entry.table for entry in ENTRIES} - CLEARED


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def logs(api: Api) -> LogCapture:
    return LogCapture(api.settings)


class Recorder:
    """Stands in for the Celery app: records the messages the routes send."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, list[str]]] = []

    def send_task(self, name: str, args: list[str], **_: Any) -> None:
        self.sent.append((name, args))

    def close(self) -> None: ...


def recorder(api: Api) -> Recorder:
    found = Recorder()
    api.client.app.state.celery = found  # type: ignore[attr-defined]
    return found


def request_reset(api: Api, user: User, key: str | None = None, confirm: str = "delete") -> Any:
    return api.client.post(
        "/v1/memory/reset",
        json={"confirm": confirm, "idempotency_key": key or uuid4().hex},
        headers=user.headers(),
    )


def run_job(stack: Stack, reset_id: str, now: datetime | None = None) -> resets.Attempt:
    async def go() -> resets.Attempt:
        maint, sched = MaintDatabase(stack.maint_url), SchedDatabase(stack.sched_url)
        try:
            return await resets.run(
                sched_db=sched,
                maint=maint,
                store=LocalStore(EXPORT_DIR, base_url="http://test.invalid", secret=b"test-secret"),
                reset_id=UUID(reset_id),
                now=now or datetime.now(UTC),
            )
        finally:
            await maint.dispose()
            await sched.dispose()

    return asyncio.run(go())


def reset_events(api: Api, user: User) -> list[Any]:
    return api.owner(
        "SELECT actor_user_id, actor_kind, ip_hash, result FROM audit_events"
        " WHERE actor_user_id = :u AND event_type = 'memory_reset'",
        u=user.id,
    )


def job_statuses(api: Api, user: User) -> set[str]:
    rows = api.owner(
        "SELECT status FROM memory_extractions WHERE user_id = :u"
        " UNION ALL SELECT status FROM pending_grades WHERE user_id = :u",
        u=user.id,
    )
    return {row.status for row in rows}


def stream_a_reply(api: Api, user: User) -> None:
    """A tutor reply still streaming in one of the learner's threads, updated just now."""
    (thread,) = api.owner("SELECT id FROM tutor_threads WHERE user_id = :u LIMIT 1", u=user.id)
    api.owner(
        "INSERT INTO messages (id, thread_id, user_id, role, content, status, created_at,"
        " updated_at) VALUES (:id, :t, :u, 'assistant', 'partial', 'streaming', now(), now())",
        id=uuid4(),
        t=thread.id,
        u=user.id,
    )


def test_a_reset_clears_the_memory_and_keeps_the_account(api: Api, logs: LogCapture) -> None:
    sent = recorder(api)
    a, b = seeded_user(api), seeded_user(api)
    (concept,) = api.owner(
        "SELECT DISTINCT concept_id FROM evidence_events WHERE user_id = :u", u=a.id
    )
    other_before = rows_of(api, b.id)

    response = request_reset(api, a)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "queued"
    assert sent.sent == [(RESET_TASK, [body["id"]])]

    assert run_job(api.stack, body["id"]).outcome == "done"

    after = rows_of(api, a.id)
    assert {table: after[table] for table in CLEARED} == dict.fromkeys(CLEARED, 0)
    assert all(after[table] for table in KEPT), after  # account, sessions, topics... stay
    assert rows_of(api, b.id) == other_before  # nobody else's data was touched
    status = api.client.get(f"/v1/memory/reset/{body['id']}", headers=a.headers()).json()
    assert status["status"] == "done"
    assert status["ended_at"] is not None

    # Every concept is Unknown again, and the Memory page is empty.
    async def states() -> dict[UUID, learning.EffectiveState]:
        database = Database(api.stack.app_url)
        try:
            async with database.user_tx(a.id) as uow:
                return await learning.states_for(uow, [concept.concept_id], now=datetime.now(UTC))
        finally:
            await database.dispose()

    assert asyncio.run(states()) == {concept.concept_id: "unknown"}
    memory = api.client.get("/v1/memory", headers=a.headers())
    assert memory.status_code == 200
    assert memory.json()["items"] == []

    # The account stays: the session still works and the password still signs in.
    assert api.client.get("/v1/me", headers=a.headers()).status_code == 200
    signed_in = api.post("sign-in", {"email": a.email, "password": PASSWORD})
    assert signed_in.status_code == 200, signed_in.text
    api.client.cookies.clear()

    (event,) = reset_events(api, a)
    assert (event.actor_kind, event.ip_hash, event.result) == ("user", None, "success")
    (done,) = logs.events("memory_reset_done")
    assert done["rows"] > 0
    assert str(a.id) not in logs.text
    assert a.email not in logs.text


def test_the_same_key_twice_writes_nothing(api: Api) -> None:
    sent = recorder(api)
    user = seeded_user(api)
    key = uuid4().hex
    first = request_reset(api, user, key).json()
    again = request_reset(api, user, key)
    assert again.status_code == 202
    assert again.json()["id"] == first["id"]
    assert len(sent.sent) == 1  # no second message

    assert run_job(api.stack, first["id"]).outcome == "done"
    late = request_reset(api, user, key)  # the same key after it finished: still the first reset
    assert late.status_code == 202
    assert late.json() == {**first, "status": "done", "ended_at": late.json()["ended_at"]}
    assert len(sent.sent) == 1
    assert run_job(api.stack, first["id"]).outcome == "skipped"  # a repeated message does nothing
    rows = api.owner(
        "SELECT id FROM memory_resets WHERE user_id = :u AND status = 'queued'", u=user.id
    )
    assert rows == []  # no second reset was queued
    (row,) = api.owner(
        "SELECT id FROM memory_resets WHERE user_id = :u AND idempotency_key = :k", u=user.id, k=key
    )
    assert str(row.id) == first["id"]
    assert len(reset_events(api, user)) == 1


def test_a_new_key_while_one_runs_returns_the_running_reset(api: Api) -> None:
    sent = recorder(api)
    user = Harness(api).user(confirm=True)
    first = request_reset(api, user).json()
    second = request_reset(api, user).json()
    assert second["id"] == first["id"]
    assert len(sent.sent) == 1


def test_a_reset_of_an_empty_memory_is_harmless(api: Api) -> None:
    recorder(api)
    user = Harness(api).user(confirm=True)
    first = request_reset(api, user).json()
    assert run_job(api.stack, first["id"]).outcome == "done"
    second = request_reset(api, user).json()  # a new key after the first finished: a new reset
    assert second["id"] != first["id"]
    assert run_job(api.stack, second["id"]).outcome == "done"
    assert len(reset_events(api, user)) == 2


@pytest.mark.parametrize("typed", ["", "Delete it", "remove"])
def test_the_confirm_word_is_required(api: Api, typed: str) -> None:
    sent = recorder(api)
    user = Harness(api).user(confirm=True)
    response = request_reset(api, user, confirm=typed)
    assert response.status_code == 422
    assert response.json()["code"] == "deletion_not_confirmed"
    assert api.owner("SELECT id FROM memory_resets WHERE user_id = :u", u=user.id) == []
    assert sent.sent == []


def test_the_request_needs_the_csrf_header(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    body = {"confirm": "delete", "idempotency_key": uuid4().hex}
    assert api.client.post("/v1/memory/reset", json=body).status_code == 401
    cookie = {"Cookie": f"{SESSION_COOKIE}={user.token}"}
    response = api.client.post("/v1/memory/reset", json=body, headers=cookie)
    assert response.status_code == 403
    assert response.json()["code"] == "csrf_failed"


def test_pending_jobs_are_cancelled_first_and_stay_cancelled_while_it_waits(api: Api) -> None:
    recorder(api)
    user = seeded_user(api)
    assert job_statuses(api, user) == {"pending"}
    stream_a_reply(api, user)
    evidence_before = rows_of(api, user.id)["evidence_events"]
    reset_id = request_reset(api, user).json()["id"]

    now = datetime.now(UTC)
    attempt = run_job(api.stack, reset_id, now)
    assert attempt == resets.Attempt("retry", rules.RETRY_COUNTDOWNS[0])
    # The reply is still streaming: nothing is deleted, but no pending job can write any more.
    assert job_statuses(api, user) == {"skipped"}
    assert rows_of(api, user.id)["evidence_events"] == evidence_before
    (row,) = api.owner(
        "SELECT status, attempts, lease_until FROM memory_resets WHERE id = :i", i=UUID(reset_id)
    )
    assert (row.status, row.attempts, row.lease_until) == ("queued", 1, None)

    # Once the reply's lease has run out, the retry finishes.
    later = now + timedelta(minutes=10)
    assert run_job(api.stack, reset_id, later).outcome == "done"
    assert {t: n for t, n in rows_of(api, user.id).items() if t in CLEARED} == dict.fromkeys(
        CLEARED, 0
    )


def test_when_the_retries_run_out_the_reset_fails_and_nothing_is_deleted(api: Api) -> None:
    recorder(api)
    user = seeded_user(api)
    stream_a_reply(api, user)
    before = rows_of(api, user.id)
    reset_id = request_reset(api, user).json()["id"]
    now = datetime.now(UTC)
    outcomes = [run_job(api.stack, reset_id, now).outcome for _ in range(rules.MAX_ATTEMPTS)]
    assert outcomes == ["retry"] * len(rules.RETRY_COUNTDOWNS) + ["failed"]
    status = api.client.get(f"/v1/memory/reset/{reset_id}", headers=user.headers()).json()
    assert status["status"] == "failed"
    after = rows_of(api, user.id)
    for table in CLEARED:
        assert after[table] == before[table], table  # all or nothing: nothing half deleted
    assert reset_events(api, user) == []
    # A new request starts a new reset (the page's "Try again").
    again = request_reset(api, user).json()
    assert again["id"] != reset_id
    assert again["status"] == "queued"


def test_the_job_skips_a_learner_being_deleted(api: Api) -> None:
    recorder(api)
    user = seeded_user(api)
    reset_id = request_reset(api, user).json()["id"]
    api.owner(
        "UPDATE users SET status = 'deleting', deletion_requested_at = now() WHERE id = :u",
        u=user.id,
    )
    assert run_job(api.stack, reset_id).outcome == "skipped"
    assert rows_of(api, user.id)["evidence_events"] > 0


def test_the_sweep_sends_an_overdue_reset_once(api: Api) -> None:
    recorder(api)
    user = Harness(api).user(confirm=True)
    reset_id = UUID(request_reset(api, user).json()["id"])
    claimed: set[UUID] = set()
    sent: list[UUID] = []

    async def claim(row_id: UUID) -> bool:
        if row_id in claimed:
            return False
        claimed.add(row_id)
        return True

    async def dispatch(row_id: UUID, *_: Any) -> None:
        sent.append(row_id)

    async def sweep(now: datetime) -> int:
        sched = SchedDatabase(api.stack.sched_url)
        try:
            return await resets.sweep(sched_db=sched, claim=claim, dispatch=dispatch, now=now)
        finally:
            await sched.dispose()

    assert reset_id not in sent
    asyncio.run(sweep(datetime.now(UTC)))  # the first message's grace has not passed
    assert reset_id not in sent
    late = datetime.now(UTC) + rules.FIRST_MESSAGE_GRACE * 2
    asyncio.run(sweep(late))
    asyncio.run(sweep(late))
    assert sent.count(reset_id) == 1


def test_a_reset_removes_the_learners_archives_and_keeps_nobody_elses(api: Api) -> None:
    a, b = seeded_user(api), seeded_user(api)
    store = LocalStore(EXPORT_DIR, base_url="http://test.invalid", secret=b"test-secret")
    now = datetime.now(UTC)
    keys: dict[UUID, str] = {}
    for user in (a, b):
        export_id = uuid4()
        keys[user.id] = archives.storage_key(export_id)
        asyncio.run(store.put(keys[user.id], b"{}", now=now))
        api.owner(
            "INSERT INTO exports (id, user_id, status, next_attempt_at, storage_key, size_bytes,"
            " created_at, ready_at, expires_at, ended_at) VALUES (:id, :u, 'ready', :now, :key, 2,"
            " :now, :now, :expires, :now)",
            id=export_id,
            u=user.id,
            key=keys[user.id],
            now=now,
            expires=now + timedelta(days=1),
        )

    other_before = rows_of(api, b.id)["exports"]
    body = request_reset(api, a).json()
    assert run_job(api.stack, body["id"]).outcome == "done"

    assert not (EXPORT_DIR / keys[a.id]).exists()
    assert (EXPORT_DIR / keys[b.id]).exists()
    assert rows_of(api, a.id)["exports"] == 0
    assert rows_of(api, b.id)["exports"] == other_before
    (EXPORT_DIR / keys[b.id]).unlink()
