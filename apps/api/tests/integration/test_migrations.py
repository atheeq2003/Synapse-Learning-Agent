import asyncio

import pytest
from alembic import command
from alembic.config import Config

from synapse.platform.db import Database, migrations_head
from tests.integration.conftest import API, Stack

pytestmark = pytest.mark.integration


def ini() -> Config:
    # No `database_url` attribute: env.py must take MIGRATE_DATABASE_URL from the settings.
    return Config(str(API / "alembic.ini"))


def test_upgrade_reads_the_migrate_url_from_settings(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.env(monkeypatch)
    command.upgrade(ini(), "head")

    async def revision() -> str | None:
        database = Database(stack.app_url)
        try:
            return await database.schema_revision()
        finally:
            await database.dispose()

    assert asyncio.run(revision()) == migrations_head()


def test_upgrade_without_migrate_url_names_it(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.env(monkeypatch)
    monkeypatch.delenv("MIGRATE_DATABASE_URL")
    with pytest.raises(SystemExit) as caught:
        command.upgrade(ini(), "head")
    assert caught.value.code == "Missing setting MIGRATE_DATABASE_URL. See .env.example."
