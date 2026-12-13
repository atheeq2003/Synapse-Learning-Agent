"""After a restore, the accounts deleted since the backup are deleted again (real schema)."""

import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from synapse.memory import service as memory
from synapse.platform.db import MaintDatabase
from synapse.platform.telemetry.logs import set_user_ref_secret, user_ref
from tests.integration.conftest import Stack

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


@pytest.fixture
def keyed(stack: Stack) -> Stack:
    set_user_ref_secret(stack.settings())  # the same key the restore command uses
    return stack


async def execute(url: str, sql: str, params: dict[str, Any] | None = None) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(sql), params or {})
    finally:
        await engine.dispose()


async def count(url: str, sql: str, params: dict[str, Any] | None = None) -> int:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return int((await connection.execute(text(sql), params or {})).scalar_one())
    finally:
        await engine.dispose()


async def add_user(stack: Stack, user_id: UUID) -> None:
    await execute(
        stack.migrate_url,
        "INSERT INTO users (id, email, password_hash) VALUES (:id, :email, 'x')",
        {"id": user_id, "email": f"restore-{user_id}@example.com"},
    )


async def plan(stack: Stack, listed: frozenset[str]) -> dict[UUID, str]:
    engine = create_async_engine(stack.migrate_url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session, session.begin():
            return await memory.plan_reapply_deletions(session, listed=listed)
    finally:
        await engine.dispose()


async def reapply(stack: Stack, due: dict[UUID, str]) -> int:
    maint = MaintDatabase(stack.maint_url)
    try:
        return await memory.reapply_deletions(maint, due=due, now=NOW)
    finally:
        await maint.dispose()


def test_listed_account_is_deleted_again_and_the_others_are_kept(keyed: Stack) -> None:
    gone, kept = uuid4(), uuid4()

    async def scenario() -> None:
        await add_user(keyed, gone)
        await add_user(keyed, kept)
        due = await plan(keyed, frozenset({user_ref(gone)}))
        assert due == {gone: user_ref(gone)}

        operator = (
            "SELECT count(*) FROM audit_events "
            "WHERE event_type = 'account_deleted' AND actor_kind = 'operator'"
        )
        before = await count(keyed.admin_url, operator)
        assert await reapply(keyed, due) == 1
        users = "SELECT count(*) FROM users WHERE id = :id"
        assert await count(keyed.admin_url, users, {"id": gone}) == 0
        assert await count(keyed.admin_url, users, {"id": kept}) == 1
        tombstone = "SELECT count(*) FROM deletion_tombstones WHERE user_ref = :ref"
        assert await count(keyed.admin_url, tombstone, {"ref": user_ref(gone)}) == 1
        # Exactly one operator deletion was audited for the one account deleted again.
        assert await count(keyed.admin_url, operator) == before + 1

    asyncio.run(scenario())


def test_a_tombstone_the_restored_database_holds_is_applied_without_the_list(keyed: Stack) -> None:
    gone = uuid4()

    async def scenario() -> None:
        await add_user(keyed, gone)
        await execute(
            keyed.migrate_url,
            "INSERT INTO deletion_tombstones (user_ref, requested_at, deleted_at) "
            "VALUES (:ref, now(), now())",
            {"ref": user_ref(gone)},
        )
        assert await plan(keyed, frozenset()) == {gone: user_ref(gone)}

    asyncio.run(scenario())


def test_an_account_already_gone_is_skipped(keyed: Stack) -> None:
    gone = uuid4()

    async def scenario() -> None:
        await add_user(keyed, gone)
        due = await plan(keyed, frozenset({user_ref(gone)}))
        assert due[gone] == user_ref(gone)
        # The account goes away after the plan, as the superuser (it is not the job's own role).
        await execute(keyed.admin_url, "DELETE FROM users WHERE id = :id", {"id": gone})
        users = "SELECT count(*) FROM users WHERE id = :id"
        assert await count(keyed.admin_url, users, {"id": gone}) == 0
        # The database is shared by the tests in this module, so the plan can also list accounts
        # that an earlier test left behind. Only this test's account is re-applied here.
        assert await reapply(keyed, {gone: due[gone]}) == 0

    asyncio.run(scenario())
