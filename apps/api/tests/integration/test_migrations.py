import asyncio

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.platform.db import Database, migrations_head
from synapse.platform.roles import bootstrap_roles
from tests.integration.conftest import API, Stack, alembic_config

pytestmark = pytest.mark.integration

IDENTITY_TABLES = {"users", "email_tokens", "sessions", "oauth_accounts", "audit_events"}
LEARNING_TABLES = {
    "evidence_events",
    "knowledge_states",
    "graph_snapshots",
    "rescores",
    "questions",
    "question_fills",
    "check_answers",
    "pending_grades",
    "verifications",
    "probes",
    "probe_items",
    "tutor_threads",
    "messages",
    "deletion_tombstones",  # account deletion (0019) goes with the same later migrations
    "episodic_entries",  # so does the memory table (0020)
    "memory_extractions",  # and the extraction rows (0021)
    "misconception_flags",  # concept states and misconception flags (0027)
    "quick_checks",  # quick checks and their items (0029)
    "quick_check_items",
    "explain_backs",  # explain it back (0030)
}
GRAPH_TABLES = {"concepts", "concept_aliases", "edges", "base_maps", "base_map_nodes"}
HEAD_TABLES = IDENTITY_TABLES | {
    "budget_accounts",
    "budget_ledger",
    "budget_daily_totals",
    "instance_settings",
    "budget_map_allowance",
    "concepts",
    "concept_aliases",
    "edges",
    "base_maps",
    "base_map_nodes",
    "user_topics",
    "map_builds",
    "evidence_events",
    "knowledge_states",
    "questions",
    "question_fills",
    "check_answers",
    "pending_grades",
    "verifications",
    "probes",
    "probe_items",
    "quick_checks",
    "quick_check_items",
    "explain_backs",
    "tutor_threads",
    "messages",
    "deletion_tombstones",
    "episodic_entries",
    "memory_extractions",
}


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


def test_identity_migration_downgrades_and_upgrades_on_a_fresh_database(stack: Stack) -> None:
    name = "synapse_fresh"
    asyncio.run(run_sql_autocommit(stack.admin_url, f"CREATE DATABASE {name}"))
    fresh = Stack(
        admin_url=with_database(stack.admin_url, name),
        app_url=with_database(stack.app_url, name),
        migrate_url=with_database(stack.migrate_url, name),
        redis_url=stack.redis_url,
        content_url=with_database(stack.content_url, name),
        sched_url=with_database(stack.sched_url, name),
        maint_url=with_database(stack.maint_url, name),
    )
    try:
        asyncio.run(bootstrap_roles(fresh.settings()))
        config = alembic_config(fresh.migrate_url)
        command.upgrade(config, "head")
        command.downgrade(config, "0004")
        assert asyncio.run(tables(fresh.migrate_url)) == IDENTITY_TABLES - {"audit_events"}
        command.downgrade(config, "0003")
        assert asyncio.run(tables(fresh.migrate_url)) == {"users", "email_tokens", "sessions"}
        command.downgrade(config, "0002")
        assert asyncio.run(tables(fresh.migrate_url)) == {"users", "email_tokens"}
        command.upgrade(config, "head")
        assert asyncio.run(tables(fresh.migrate_url)) == HEAD_TABLES | {
            "relate_plans",
            "exports",
            "memory_resets",
            "byo_keys",
            "graph_snapshots",
            "rescores",
            "misconception_flags",
            "reminder_sends",
            "map_extensions",
            "map_extension_nodes",
            "map_extension_edges",
            "agent_runs",
            "agent_steps",
            "study_plans",
        }  # exports arrive in 0023, memory resets in 0024, learner keys in 0025, mastery in 0026,
        # the misconception flags in 0027, and reminder sends in 0033
        command.downgrade(config, "0010")
        assert (
            asyncio.run(tables(fresh.migrate_url)) == HEAD_TABLES - {"map_builds"} - LEARNING_TABLES
        )
        command.downgrade(config, "0009")
        assert (
            asyncio.run(tables(fresh.migrate_url))
            == HEAD_TABLES - {"map_builds", "user_topics"} - LEARNING_TABLES
        )
        command.downgrade(config, "0008")
        assert asyncio.run(tables(fresh.migrate_url)) == (
            HEAD_TABLES - GRAPH_TABLES - {"map_builds", "user_topics"} - LEARNING_TABLES
        )
        command.upgrade(config, "head")
        command.downgrade(config, "0001")
        assert asyncio.run(tables(fresh.migrate_url)) == set()
        command.upgrade(config, "head")
        assert asyncio.run(tables(fresh.migrate_url)) == HEAD_TABLES | {
            "relate_plans",
            "exports",
            "memory_resets",
            "byo_keys",
            "graph_snapshots",
            "rescores",
            "misconception_flags",
            "reminder_sends",
            "map_extensions",
            "map_extension_nodes",
            "map_extension_edges",
            "agent_runs",
            "agent_steps",
            "study_plans",
        }  # exports arrive in 0023, memory resets in 0024, learner keys in 0025, mastery in 0026,
        # the misconception flags in 0027, and reminder sends in 0033
        command.downgrade(config, "base")
    finally:
        asyncio.run(run_sql_autocommit(stack.admin_url, f"DROP DATABASE {name} WITH (FORCE)"))


def with_database(url: str, name: str) -> str:
    return make_url(url).set(database=name).render_as_string(False)


async def run_sql_autocommit(url: str, sql: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.exec_driver_sql(sql)
    finally:
        await engine.dispose()


async def tables(url: str) -> set[str]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            rows = await connection.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
            return {row.tablename for row in rows} - {"alembic_version"}
    finally:
        await engine.dispose()
