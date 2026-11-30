"""Run migrations as the migrate role (MIGRATE_DATABASE_URL), over asyncpg."""

import asyncio
import sys

from alembic import context
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.platform.settings import SettingsError, load_settings


def _database_url() -> str:
    # Tests and tools may pass the URL in directly; otherwise it comes from the settings.
    given = context.config.attributes.get("database_url")
    if isinstance(given, str):
        return given
    try:
        return load_settings().require("migrate_database_url")
    except SettingsError as error:
        problem = str(error)
    sys.exit(problem)


def _migrate(connection: Connection) -> None:
    context.configure(connection=connection, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()


async def _run_online() -> None:
    engine = create_async_engine(_database_url(), poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_migrate)
            await connection.commit()
    finally:
        await engine.dispose()


if context.is_offline_mode():
    sys.exit("Offline (--sql) migrations are not supported.")
asyncio.run(_run_online())
