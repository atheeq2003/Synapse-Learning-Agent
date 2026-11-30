from collections.abc import AsyncIterator
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from synapse.platform.db import Database, migrations_head
from tests.integration.conftest import Stack

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

USER_A = UUID("00000000-0000-4000-8000-00000000000a")
USER_B = UUID("00000000-0000-4000-8000-00000000000b")


class BoomError(Exception):
    pass


@pytest.fixture
async def database(stack: Stack) -> AsyncIterator[Database]:
    database = Database(stack.app_url)
    try:
        yield database
    finally:
        await database.dispose()


@pytest.fixture
async def notes(database: Database) -> AsyncIterator[None]:
    for user in (USER_A, USER_B):
        async with database.user_tx(user) as uow:
            await uow.session.execute(
                text("INSERT INTO test_notes (user_id, body) VALUES (:user, :body)"),
                {"user": user, "body": f"note of {user}"},
            )
    yield
    for user in (USER_A, USER_B):
        async with database.user_tx(user) as uow:
            await uow.session.execute(text("DELETE FROM test_notes"))


async def owners(database: Database, user: UUID) -> list[UUID]:
    async with database.user_tx(user) as uow:
        rows = await uow.session.execute(text("SELECT user_id FROM test_notes"))
        return [row.user_id for row in rows]


@pytest.mark.usefixtures("notes")
async def test_user_tx_sees_only_its_own_rows(database: Database) -> None:
    assert await owners(database, USER_A) == [USER_A]
    assert await owners(database, USER_B) == [USER_B]


@pytest.mark.usefixtures("notes")
async def test_transaction_without_user_sees_no_rows(database: Database) -> None:
    async with database.engine.begin() as connection:
        assert await connection.scalar(text("SELECT count(*) FROM test_notes")) == 0


async def test_user_tx_yields_the_scope(database: Database) -> None:
    async with database.user_tx(USER_A) as uow:
        assert uow.scope.user_id == USER_A
        current = await uow.session.scalar(text("SELECT app_current_user_id()"))
        assert current == USER_A


async def test_user_tx_needs_a_uuid(database: Database) -> None:
    with pytest.raises(TypeError):
        async with database.user_tx(str(USER_A)):  # type: ignore[arg-type]
            pass


async def test_policy_rejects_rows_for_another_user(database: Database) -> None:
    with pytest.raises(DBAPIError, match="row-level security"):
        async with database.user_tx(USER_A) as uow:
            await uow.session.execute(
                text("INSERT INTO test_notes (user_id, body) VALUES (:user, 'x')"),
                {"user": USER_B},
            )


async def test_user_setting_does_not_survive_in_the_pool(stack: Stack) -> None:
    database = Database(stack.app_url, pool_size=1, max_overflow=0)
    try:
        async with database.user_tx(USER_A) as uow:
            first_pid = await uow.session.scalar(text("SELECT pg_backend_pid()"))
        async with database.engine.begin() as connection:
            assert await connection.scalar(text("SELECT pg_backend_pid()")) == first_pid
            raw = await connection.scalar(text("SELECT current_setting('app.user_id', true)"))
            assert raw == ""  # reset, not NULL: hence nullif() in app_current_user_id()
            assert await connection.scalar(text("SELECT app_current_user_id()")) is None
    finally:
        await database.dispose()


async def test_error_rolls_back_and_is_reraised(database: Database) -> None:
    with pytest.raises(BoomError):
        async with database.user_tx(USER_A) as uow:
            await uow.session.execute(
                text("INSERT INTO test_notes (user_id, body) VALUES (:user, 'lost')"),
                {"user": USER_A},
            )
            raise BoomError
    assert await owners(database, USER_A) == []


async def test_success_commits(database: Database) -> None:
    async with database.user_tx(USER_A) as uow:
        await uow.session.execute(
            text("INSERT INTO test_notes (user_id, body) VALUES (:user, 'kept')"),
            {"user": USER_A},
        )
    try:
        assert await owners(database, USER_A) == [USER_A]
    finally:
        async with database.user_tx(USER_A) as uow:
            await uow.session.execute(text("DELETE FROM test_notes"))


async def test_schema_is_at_head(database: Database) -> None:
    assert await database.ping() is True
    assert await database.schema_revision() == migrations_head() == "0001"
