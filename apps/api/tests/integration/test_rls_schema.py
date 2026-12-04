"""Every table that holds user data has row-level security, a user policy and a NOT NULL owner."""

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from tests.integration.conftest import Stack
from tests.integration.isolation import rls_problems, user_tables

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

OWNER_POLICY = "USING (user_id = app_current_user_id())"

BAD_TABLES = {
    "rls_off": (
        "CREATE TABLE bad (id int, user_id uuid NOT NULL)",
        ["bad: row-level security is off", "bad: no policy limits rows to app_current_user_id()"],
    ),
    "no_policy": (
        "CREATE TABLE bad (id int, user_id uuid NOT NULL);"
        "ALTER TABLE bad ENABLE ROW LEVEL SECURITY",
        ["bad: no policy limits rows to app_current_user_id()"],
    ),
    "policy_allows_all": (
        "CREATE TABLE bad (id int, user_id uuid NOT NULL);"
        "ALTER TABLE bad ENABLE ROW LEVEL SECURITY;"
        "CREATE POLICY bad_all ON bad USING (true)",
        [
            "bad: no policy limits rows to app_current_user_id()",
            "bad: a permissive policy lets other rows through",
        ],
    ),
    "owner_policy_plus_open_policy": (
        "CREATE TABLE bad (id int, user_id uuid NOT NULL);"
        "ALTER TABLE bad ENABLE ROW LEVEL SECURITY;"
        f"CREATE POLICY bad_owner ON bad {OWNER_POLICY};"
        "CREATE POLICY bad_all ON bad FOR SELECT TO synapse_app USING (true)",
        ["bad: a permissive policy lets other rows through"],
    ),
    "policy_only_mentions_the_function": (
        "CREATE TABLE bad (id int, user_id uuid NOT NULL);"
        "ALTER TABLE bad ENABLE ROW LEVEL SECURITY;"
        "CREATE POLICY bad_any ON bad USING (app_current_user_id() IS NOT NULL)",
        [
            "bad: no policy limits rows to app_current_user_id()",
            "bad: a permissive policy lets other rows through",
        ],
    ),
    "open_write_check": (
        "CREATE TABLE bad (id int, user_id uuid NOT NULL);"
        "ALTER TABLE bad ENABLE ROW LEVEL SECURITY;"
        "CREATE POLICY bad_owner ON bad USING (user_id = app_current_user_id()) WITH CHECK (true)",
        ["bad: a permissive policy lets other rows through"],
    ),
    "owner_policy_for_another_role_only": (
        "CREATE TABLE bad (id int, user_id uuid NOT NULL);"
        "ALTER TABLE bad ENABLE ROW LEVEL SECURITY;"
        f"CREATE POLICY bad_owner ON bad TO synapse_migrate {OWNER_POLICY}",
        ["bad: no policy limits rows to app_current_user_id()"],
    ),
    "nullable_owner": (
        "CREATE TABLE bad (id int, user_id uuid);"
        "ALTER TABLE bad ENABLE ROW LEVEL SECURITY;"
        f"CREATE POLICY bad_owner ON bad {OWNER_POLICY}",
        ["bad: user_id may be null"],
    ),
    "owner_user_id_unprotected": (
        "CREATE TABLE bad (id int, owner_user_id uuid)",
        [
            "bad: row-level security is off",
            "bad: no policy limits rows to app_current_user_id()",
            "bad: owner_user_id may be null",
        ],
    ),
    "shared_rows_policy_on_a_table_not_allowed_it": (
        "CREATE TABLE bad (id int, owner_user_id uuid);"
        "ALTER TABLE bad ENABLE ROW LEVEL SECURITY;"
        "CREATE POLICY bad_owner ON bad USING (owner_user_id = app_current_user_id());"
        "CREATE POLICY bad_shared ON bad FOR SELECT TO synapse_app USING (owner_user_id IS NULL)",
        [
            "bad: a permissive policy lets other rows through",
            "bad: owner_user_id may be null",
        ],
    ),
    "partitioned_rls_off": (
        "CREATE TABLE bad (id int, user_id uuid NOT NULL) PARTITION BY HASH (user_id)",
        ["bad: row-level security is off", "bad: no policy limits rows to app_current_user_id()"],
    ),
}


async def test_schema_at_head_has_no_problems(stack: Stack) -> None:
    engine = create_async_engine(stack.migrate_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            assert await rls_problems(connection) == []
            tables = {(table.name, table.column) for table in await user_tables(connection)}
    finally:
        await engine.dispose()
    assert tables >= {
        ("users", "id"),
        ("email_tokens", "user_id"),
        ("oauth_accounts", "user_id"),
        ("sessions", "user_id"),
        ("test_notes", "user_id"),
        ("questions", "owner_user_id"),
    }


@pytest.mark.parametrize(("sql", "expected"), BAD_TABLES.values(), ids=BAD_TABLES)
async def test_unprotected_tables_are_reported(stack: Stack, sql: str, expected: list[str]) -> None:
    engine = create_async_engine(stack.migrate_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                for statement in sql.split(";"):
                    await connection.exec_driver_sql(statement)
                assert await rls_problems(connection) == expected
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()
