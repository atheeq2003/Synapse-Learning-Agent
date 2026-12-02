import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.cli.main import main
from synapse.platform.maint import delete_user
from tests.integration.conftest import Stack, run_sql

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


async def count(url: str, sql: str) -> int:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return int((await connection.execute(text(sql))).scalar_one())
    finally:
        await engine.dispose()


async def seed(stack: Stack) -> None:
    await run_sql(
        stack.migrate_url,
        """
        INSERT INTO users (id, email, password_hash) VALUES
            ('00000000-0000-7000-8000-00000000000a', 'maint-a@example.com', 'x'),
            ('00000000-0000-7000-8000-00000000000b', 'maint-b@example.com', 'x')
        ON CONFLICT DO NOTHING;
        INSERT INTO email_tokens (id, user_id, purpose, token_hash, expires_at) VALUES
            ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-00000000000a',
             'confirm_email', decode(repeat('ab', 32), 'hex'), now() + interval '1 day')
        ON CONFLICT DO NOTHING
        """,
    )


async def test_delete_user_removes_the_user_and_cascades_only_theirs(stack: Stack) -> None:
    await seed(stack)
    assert await delete_user(stack.migrate_url, "maint-a@example.com") == 1
    assert (
        await count(stack.admin_url, "SELECT count(*) FROM users WHERE email LIKE 'maint-%'") == 1
    )
    assert (
        await count(
            stack.admin_url, "SELECT count(*) FROM users WHERE email = 'maint-b@example.com'"
        )
        == 1
    )
    assert (
        await count(
            stack.admin_url,
            "SELECT count(*) FROM email_tokens WHERE id = '00000000-0000-7000-8000-0000000000a1'",
        )
        == 0
    )


async def test_delete_user_twice_is_harmless(stack: Stack) -> None:
    await seed(stack)
    assert await delete_user(stack.migrate_url, "maint-b@example.com") == 1
    assert await delete_user(stack.migrate_url, "maint-b@example.com") == 0


def test_cli_delete_user_succeeds(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.env(monkeypatch)
    assert main(["maint", "delete-user", "--email", "nobody@example.com"]) == 0
    assert capsys.readouterr().out.splitlines() == ["Deleted 0 users."]


def test_cli_delete_user_normalizes_the_email(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asyncio.run(seed(stack))
    stack.env(monkeypatch)
    assert main(["maint", "delete-user", "--email", "  Maint-B@Example.com "]) == 0
    assert capsys.readouterr().out.splitlines() == ["Deleted 1 user."]
