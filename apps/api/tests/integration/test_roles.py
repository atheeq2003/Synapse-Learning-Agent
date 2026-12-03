from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.cli.main import main
from synapse.platform.roles import APP_ROLE, CONTENT_ROLE, MIGRATE_ROLE, bootstrap_roles
from tests.integration.conftest import Stack, as_role

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

ROLE_ATTRIBUTES = text(
    """
    SELECT rolname, rolcanlogin, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole
    FROM pg_roles WHERE rolname IN ('synapse_app', 'synapse_migrate') ORDER BY rolname
    """
)
EXPECTED_ATTRIBUTES = [
    (APP_ROLE, True, False, False, False, False),
    (MIGRATE_ROLE, True, False, False, False, False),
]


async def fetch(url: str, sql: str) -> list[tuple[Any, ...]]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return [tuple(row) for row in await connection.execute(text(sql))]
    finally:
        await engine.dispose()


async def role_attributes(stack: Stack) -> list[tuple[Any, ...]]:
    return await fetch(stack.admin_url, str(ROLE_ATTRIBUTES))


async def test_roles_have_no_special_powers(stack: Stack) -> None:
    assert await role_attributes(stack) == EXPECTED_ATTRIBUTES


async def test_app_role_owns_nothing_and_migrate_owns_the_schema(stack: Stack) -> None:
    owned = await fetch(
        stack.admin_url,
        "SELECT count(*) FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner"
        " WHERE r.rolname = 'synapse_app'",
    )
    assert owned == [(0,)]
    schema_owner = await fetch(
        stack.admin_url, "SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname = 'public'"
    )
    assert schema_owner == [(MIGRATE_ROLE,)]
    extension = await fetch(
        stack.admin_url, "SELECT extname FROM pg_extension WHERE extname = 'vector'"
    )
    assert extension == [("vector",)]


async def test_public_schema_is_closed_to_other_roles(stack: Stack) -> None:
    privileges = await fetch(
        stack.admin_url,
        "SELECT has_schema_privilege('public', 'public', 'USAGE'),"
        " has_schema_privilege('public', 'public', 'CREATE'),"
        " has_schema_privilege('synapse_app', 'public', 'USAGE'),"
        " has_schema_privilege('synapse_app', 'public', 'CREATE')",
    )
    assert privileges == [(False, False, True, False)]


async def test_app_role_cannot_create_tables(stack: Stack) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        await fetch(stack.app_url, "CREATE TABLE intruder (id int)")


async def test_app_role_cannot_change_the_version_table(stack: Stack) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        await fetch(stack.app_url, "DELETE FROM alembic_version RETURNING version_num")


async def test_bootstrap_twice_updates_passwords_and_keeps_attributes(stack: Stack) -> None:
    # Non-ASCII, with a no-break space: the verifier must match asyncpg's SASLprep at login.
    new_app_url = as_role(stack.app_url, APP_ROLE, "rotated-pässwörd\u00a0pw")
    try:
        await bootstrap_roles(stack.settings(database_url=new_app_url))
        assert await fetch(new_app_url, "SELECT current_user") == [(APP_ROLE,)]
        with pytest.raises(DBAPIError, match="password authentication failed"):
            await fetch(stack.app_url, "SELECT 1")
        assert await role_attributes(stack) == EXPECTED_ATTRIBUTES
    finally:
        await bootstrap_roles(stack.settings())
    assert await fetch(stack.app_url, "SELECT current_user") == [(APP_ROLE,)]
    assert await fetch(stack.migrate_url, "SELECT current_user") == [(MIGRATE_ROLE,)]


async def test_bootstrap_without_a_content_url_keeps_the_role_but_no_one_can_log_in(
    stack: Stack,
) -> None:
    try:
        await bootstrap_roles(stack.settings(content_database_url=None))  # type: ignore[arg-type]
        attributes = await fetch(
            stack.admin_url,
            "SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole"
            " FROM pg_roles WHERE rolname = 'synapse_content'",
        )
        assert attributes == [(True, False, False, False, False)]
        with pytest.raises(DBAPIError, match="password authentication failed"):
            await fetch(stack.content_url, "SELECT 1")
    finally:
        await bootstrap_roles(stack.settings())
    assert await fetch(stack.content_url, "SELECT current_user") == [(CONTENT_ROLE,)]


def test_cli_bootstrap_succeeds(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.env(monkeypatch)
    assert main(["roles", "bootstrap"]) == 0
    assert "ready" in capsys.readouterr().out
