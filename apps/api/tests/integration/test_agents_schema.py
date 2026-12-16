"""The agent tables on Postgres: the owner column, row-level security, the composite owner keys,
the grants and the export section."""

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.memory import export_archive
from synapse.memory.core import exports as rules
from synapse.platform.db import Database
from tests.integration.conftest import Stack

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
INSERT_STEP = (
    "INSERT INTO agent_steps (id, run_id, user_id, step_no, specialist, result_chars, created_at)"
    " VALUES (:id, :r, :u, 1, 'planner', 17, now())"
)


@pytest.fixture
async def database(stack: Stack) -> AsyncIterator[Database]:
    db = Database(stack.app_url)
    yield db
    await db.dispose()


async def as_owner(stack: Stack, sql: str, **params: Any) -> list[Any]:
    """Run one statement as the migration role, which owns the tables (no row-level security)."""
    engine = create_async_engine(stack.migrate_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            result = await connection.execute(text(sql), params)
            return list(result.fetchall()) if result.returns_rows else []
    finally:
        await engine.dispose()


async def new_user(stack: Stack) -> UUID:
    user = uuid4()
    await as_owner(
        stack,
        "INSERT INTO users (id, email, password_hash, status) VALUES (:id, :e, 'x', 'active')",
        id=user,
        e=f"{user.hex}@example.test",
    )
    return user


async def new_run(stack: Stack, user: UUID) -> UUID:
    run = uuid4()
    await as_owner(
        stack,
        "INSERT INTO agent_runs (id, user_id, route, status, stop_reason, cost_micro_usd,"
        " idempotency_key, created_at, updated_at, ended_at)"
        " VALUES (:id, :u, 'planner', 'finished', 'done', 42, :k, now(), now(), now())",
        id=run,
        u=user,
        k=f"key-{run.hex}",
    )
    return run


async def test_the_tables_have_a_non_null_owner_and_row_level_security(stack: Stack) -> None:
    rows = await as_owner(
        stack,
        """
        SELECT c.relname AS name, a.attnotnull AS not_null, c.relrowsecurity AS rls,
               EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid) AS has_policy
        FROM pg_class c
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'user_id'
        WHERE c.relkind = 'r' AND c.relname IN ('agent_runs', 'agent_steps', 'study_plans')
        """,
    )
    assert {(r.name, r.not_null, r.rls, r.has_policy) for r in rows} == {
        ("agent_runs", True, True, True),
        ("agent_steps", True, True, True),
        ("study_plans", True, True, True),
    }


async def test_a_learner_sees_only_their_own_runs_steps_and_plans(
    stack: Stack, database: Database
) -> None:
    owner_a, owner_b = await new_user(stack), await new_user(stack)
    run = await new_run(stack, owner_a)
    await as_owner(stack, INSERT_STEP, id=uuid4(), r=run, u=owner_a)
    await as_owner(
        stack,
        "INSERT INTO study_plans (id, user_id, run_id, goal, plan, created_at)"
        " VALUES (:id, :u, :r, 'Learn RNNs', '{}'::jsonb, now())",
        id=uuid4(),
        u=owner_a,
        r=run,
    )
    for table in ("agent_runs", "agent_steps", "study_plans"):
        async with database.user_tx(owner_b) as uow:
            seen = (await uow.session.execute(text(f"SELECT id FROM {table}"))).all()  # noqa: S608
        assert seen == [], table
        async with database.user_tx(owner_a) as uow:
            seen = (await uow.session.execute(text(f"SELECT id FROM {table}"))).all()  # noqa: S608
        assert len(seen) == 1, table


async def test_a_step_cannot_name_another_learners_run(stack: Stack, database: Database) -> None:
    owner_a, owner_b = await new_user(stack), await new_user(stack)
    run = await new_run(stack, owner_a)
    with pytest.raises(IntegrityError):
        async with database.user_tx(owner_b) as uow:
            await uow.session.execute(text(INSERT_STEP), {"id": uuid4(), "r": run, "u": owner_b})


async def test_a_learner_cannot_write_a_row_for_another_learner(
    stack: Stack, database: Database
) -> None:
    owner_a, owner_b = await new_user(stack), await new_user(stack)
    with pytest.raises(DBAPIError):
        async with database.user_tx(owner_b) as uow:
            await uow.session.execute(
                text(
                    "INSERT INTO study_plans (id, user_id, goal, created_at)"
                    " VALUES (:id, :u, 'Not mine', now())"
                ),
                {"id": uuid4(), "u": owner_a},
            )


async def test_the_app_role_cannot_delete_runs_or_steps(stack: Stack, database: Database) -> None:
    owner = await new_user(stack)
    run = await new_run(stack, owner)
    for table in ("agent_runs", "agent_steps"):
        with pytest.raises(DBAPIError):
            async with database.user_tx(owner) as uow:
                await uow.session.execute(text(f"DELETE FROM {table}"))  # noqa: S608
    assert len(await as_owner(stack, "SELECT id FROM agent_runs WHERE id = :r", r=run)) == 1


async def test_the_archive_lists_runs_steps_and_plans_without_digests(
    stack: Stack, database: Database
) -> None:
    user = await new_user(stack)
    run = await new_run(stack, user)
    await as_owner(stack, INSERT_STEP, id=uuid4(), r=run, u=user)
    await as_owner(
        stack,
        "INSERT INTO study_plans (id, user_id, run_id, goal, due_on, plan, created_at)"
        " VALUES (:id, :u, :r, 'Learn RNNs', :due, CAST(:plan AS jsonb), now())",
        id=uuid4(),
        u=user,
        r=run,
        due=date(2027, 1, 31),
        plan='{"days": 3}',
    )
    async with database.user_tx(user) as uow:
        sections = await export_archive.collect(uow, now=NOW)

    assert set(sections) == set(rules.ARCHIVE_SECTIONS)
    assert [_without_times(row) for row in sections["agent_runs"]] == [
        {
            "route": "planner",
            "status": "finished",
            "stop_reason": "done",
            "answer": None,
            "cost_micro_usd": 42,
        }
    ]
    # Counts, tokens and cost only: the argument and result digests stay out of the archive.
    (step,) = sections["agent_steps"]
    assert step["run_id"] == str(run)
    assert "argument_digest" not in step and "result_digest" not in step
    assert [_without_times(row) for row in sections["study_plans"]] == [
        {
            "goal": "Learn RNNs",
            "due_on": "2027-01-31",
            "daily_minutes": None,
            "status": "proposed",
            "start_on": None,
            "plan": {"days": 3},
        }
    ]


def _without_times(row: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in row.items() if not key.endswith("_at")}
