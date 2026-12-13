"""The audit table's rules in the database: the event constraint lists exactly the enum, the nightly
retention job deletes only entries past the retention period, and no role can change an entry in
any other way (the app role cannot delete; the maintenance role can insert operator entries only
and can see and delete only expired ones)."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from synapse.audit import service as audit
from synapse.audit.core.events import Actor, EventType, Result
from synapse.platform.db import MaintDatabase
from tests.integration.conftest import Stack

pytestmark = pytest.mark.integration

INSERT = text(
    "INSERT INTO audit_events (id, occurred_at, event_type, actor_user_id, actor_kind, result, "
    "ip_hash) VALUES (:id, :at, :event, NULL, 'anonymous', 'failure', NULL)"
)


def engine_for(url: str) -> AsyncEngine:
    return create_async_engine(url, poolclass=NullPool)


async def count_rows(url: str, row_id: UUID) -> int:
    engine = engine_for(url)
    try:
        async with engine.connect() as connection:
            return int(
                (
                    await connection.execute(
                        text("SELECT count(*) FROM audit_events WHERE id = :id"), {"id": row_id}
                    )
                ).scalar_one()
            )
    finally:
        await engine.dispose()


async def run_as(url: str, sql: str, params: dict[str, Any]) -> int:
    engine = engine_for(url)
    try:
        async with engine.begin() as connection:
            return int((await connection.execute(text(sql), params)).rowcount)
    finally:
        await engine.dispose()


async def insert_as_admin(url: str, row_id: UUID, when: datetime, event: str) -> None:
    engine = engine_for(url)
    try:
        async with engine.begin() as connection:
            await connection.execute(INSERT, {"id": row_id, "at": when, "event": event})
    finally:
        await engine.dispose()


def test_the_constraint_lists_exactly_the_event_enum(stack: Stack) -> None:
    async def definition() -> str:
        engine = engine_for(stack.admin_url)
        try:
            async with engine.connect() as connection:
                return str(
                    (
                        await connection.execute(
                            text(
                                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                                "WHERE conname = 'audit_events_type'"
                            )
                        )
                    ).scalar_one()
                )
        finally:
            await engine.dispose()

    listed = set(re.findall(r"'([a-z_]+)'", asyncio.run(definition())))
    assert listed == {event.value for event in EventType}


def test_the_retention_job_deletes_only_entries_older_than_a_year(stack: Stack) -> None:
    now = datetime.now(UTC)
    expired, recent = uuid4(), uuid4()
    asyncio.run(insert_as_admin(stack.admin_url, expired, now - timedelta(days=400), "sign_in"))
    asyncio.run(insert_as_admin(stack.admin_url, recent, now - timedelta(days=10), "sign_in"))

    deleted = asyncio.run(audit.purge_expired(MaintDatabase(stack.maint_url), now=now))

    assert deleted >= 1
    assert asyncio.run(count_rows(stack.admin_url, expired)) == 0
    assert asyncio.run(count_rows(stack.admin_url, recent)) == 1


def test_the_maintenance_role_cannot_delete_a_recent_entry(stack: Stack) -> None:
    row = uuid4()
    asyncio.run(insert_as_admin(stack.admin_url, row, datetime.now(UTC), "sign_in"))

    deleted = asyncio.run(
        run_as(stack.maint_url, "DELETE FROM audit_events WHERE id = :id", {"id": row})
    )

    assert deleted == 0
    assert asyncio.run(count_rows(stack.admin_url, row)) == 1


def test_the_app_role_cannot_delete_or_update_any_entry(stack: Stack) -> None:
    row = uuid4()
    asyncio.run(
        insert_as_admin(stack.admin_url, row, datetime.now(UTC) - timedelta(days=400), "sign_in")
    )

    with pytest.raises(DBAPIError):
        asyncio.run(run_as(stack.app_url, "DELETE FROM audit_events WHERE id = :id", {"id": row}))
    with pytest.raises(DBAPIError):
        asyncio.run(
            run_as(
                stack.app_url,
                "UPDATE audit_events SET result = 'success' WHERE id = :id",
                {"id": row},
            )
        )
    assert asyncio.run(count_rows(stack.admin_url, row)) == 1


def test_the_maintenance_role_writes_operator_entries_only(stack: Stack) -> None:
    maint = MaintDatabase(stack.maint_url)

    async def check() -> None:
        try:
            with pytest.raises(DBAPIError):
                async with maint.system_tx() as uow:
                    await uow.session.execute(
                        text(
                            "INSERT INTO audit_events (id, occurred_at, event_type, actor_user_id, "
                            "actor_kind, result, ip_hash) VALUES (:id, now(), 'sign_in', :user, "
                            "'user', 'success', NULL)"
                        ),
                        {"id": uuid4(), "user": uuid4()},
                    )
            async with maint.system_tx() as uow:
                await audit.record(
                    uow,
                    EventType.BREAKER_LIMIT_SET,
                    Actor.operator(),
                    Result.SUCCESS,
                    None,
                    now=datetime.now(UTC),
                )
        finally:
            await maint.dispose()

    asyncio.run(check())
