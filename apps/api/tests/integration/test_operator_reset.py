"""`synapse users reset-password` against the real schema: the new password works, every session
of the account is signed out, and the action is audited as an operator action."""

import asyncio
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.cli.accounts import reset_password
from synapse.identity.passwords import hash_password, verify_password
from tests.integration.conftest import Stack

pytestmark = pytest.mark.integration

OLD_PASSWORD = "old-password-for-the-test-1"
NEW_PASSWORD = "new-password-for-the-test-2"


async def execute(url: str, sql: str, params: dict[str, Any] | None = None) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(sql), params or {})
    finally:
        await engine.dispose()


async def scalar(url: str, sql: str, params: dict[str, Any] | None = None) -> Any:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return (await connection.execute(text(sql), params or {})).scalar_one()
    finally:
        await engine.dispose()


async def seed(stack: Stack, email: str, user_id: UUID) -> None:
    """An account with an old password and one working session."""
    password_hash = await hash_password(OLD_PASSWORD)
    await execute(
        stack.migrate_url,
        "INSERT INTO users (id, email, password_hash) VALUES (:id, :email, :hash)",
        {"id": user_id, "email": email, "hash": password_hash},
    )
    await execute(
        stack.migrate_url,
        "INSERT INTO sessions (id, user_id, token_hash, created_at, last_seen_at) "
        "VALUES (:id, :user, decode(repeat('cd', 32), 'hex'), now(), now())",
        {"id": uuid4(), "user": user_id},
    )


def test_reset_sets_the_password_signs_out_and_is_audited(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    email = f"reset-{uuid4().hex[:8]}@example.com"
    user_id = uuid4()
    asyncio.run(seed(stack, email, user_id))
    monkeypatch.setenv("MIGRATE_DATABASE_URL", stack.migrate_url)

    assert reset_password(email, password=NEW_PASSWORD) == 0
    assert "signed out everywhere" in capsys.readouterr().out

    async def check() -> None:
        new_hash = await scalar(
            stack.admin_url, "SELECT password_hash FROM users WHERE id = :id", {"id": user_id}
        )
        assert isinstance(new_hash, str)
        assert await verify_password(new_hash, NEW_PASSWORD)
        assert not await verify_password(new_hash, OLD_PASSWORD)
        live = await scalar(
            stack.admin_url,
            "SELECT count(*) FROM sessions WHERE user_id = :id AND revoked_at IS NULL",
            {"id": user_id},
        )
        assert live == 0
        audited = await scalar(
            stack.admin_url,
            "SELECT count(*) FROM audit_events "
            "WHERE event_type = 'password_reset_by_operator' AND actor_kind = 'operator' "
            "AND actor_user_id IS NULL",
        )
        assert audited >= 1

    asyncio.run(check())


def test_an_unknown_email_changes_nothing(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MIGRATE_DATABASE_URL", stack.migrate_url)
    assert reset_password(f"nobody-{uuid4().hex[:8]}@example.com", password=NEW_PASSWORD) == 1
    captured = capsys.readouterr()
    assert "No account has that email address." in captured.err
    assert NEW_PASSWORD not in captured.err + captured.out
