"""Session-scoped Postgres and Redis containers, bootstrapped and migrated to head once."""

import asyncio
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer

from synapse.platform.roles import (
    APP_ROLE,
    CONTENT_ROLE,
    MAINT_ROLE,
    MIGRATE_ROLE,
    SCHED_ROLE,
    bootstrap_roles,
)
from synapse.platform.settings import Settings

API = Path(__file__).resolve().parents[2]
LENIENT_LIMITS = Path(__file__).resolve().parent / "lenient_limits.yaml"
USER_REF_SECRET = "integration-test-user-ref-secret-0123456789"
EXPORT_LINK_SECRET = "integration-test-export-link-secret-0123456789"
REMINDER_LINK_SECRET = "integration-test-reminder-link-secret-0123456789"
# Archives of the integration runs go to a folder of their own, never into the source tree.
EXPORT_DIR = Path(tempfile.mkdtemp(prefix="synapse-exports-"))
API_BASE_URL = "https://testserver"
APP_PASSWORD = "app-pw-'quoted' $1"
MIGRATE_PASSWORD = 'migrate-pw-"quoted" %s'
CONTENT_PASSWORD = "content-pw-'quoted' $2"
SCHED_PASSWORD = "sched-pw-'quoted' $3"
MAINT_PASSWORD = "maint-pw-'quoted' $4"

# A user-owned table for tests only: it shows how real tables scope rows to the current user.
NOTES_TABLE = """
CREATE TABLE test_notes (
    id serial PRIMARY KEY,
    user_id uuid NOT NULL,
    body text NOT NULL
);
ALTER TABLE test_notes ENABLE ROW LEVEL SECURITY;
CREATE POLICY test_notes_owner ON test_notes
    USING (user_id = app_current_user_id())
    WITH CHECK (user_id = app_current_user_id());
GRANT SELECT, INSERT, DELETE ON test_notes TO synapse_app;
GRANT USAGE ON SEQUENCE test_notes_id_seq TO synapse_app;
"""


@dataclass(frozen=True)
class Stack:
    admin_url: str
    app_url: str
    migrate_url: str
    redis_url: str
    content_url: str
    sched_url: str
    maint_url: str

    def settings(self, **overrides: str) -> Settings:
        values = {
            "instance_mode": "self_host",
            "database_url": self.app_url,
            "migrate_database_url": self.migrate_url,
            "admin_database_url": self.admin_url,
            "content_database_url": self.content_url,
            "sched_database_url": self.sched_url,
            "maint_database_url": self.maint_url,
            "redis_url": self.redis_url,
            "user_ref_secret": USER_REF_SECRET,
            "export_link_secret": EXPORT_LINK_SECRET,
            "reminder_link_secret": REMINDER_LINK_SECRET,
            "export_local_dir": str(EXPORT_DIR),
            "api_base_url": API_BASE_URL,
            "limits_file": str(LENIENT_LIMITS),
            **overrides,
        }
        return Settings(**values)  # type: ignore[arg-type]

    def env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name, value in {
            "INSTANCE_MODE": "self_host",
            "DATABASE_URL": self.app_url,
            "MIGRATE_DATABASE_URL": self.migrate_url,
            "ADMIN_DATABASE_URL": self.admin_url,
            "CONTENT_DATABASE_URL": self.content_url,
            "SCHED_DATABASE_URL": self.sched_url,
            "MAINT_DATABASE_URL": self.maint_url,
            "REDIS_URL": self.redis_url,
            "USER_REF_SECRET": USER_REF_SECRET,
            "EXPORT_LINK_SECRET": EXPORT_LINK_SECRET,
            "EXPORT_LOCAL_DIR": str(EXPORT_DIR),
            "API_BASE_URL": API_BASE_URL,
        }.items():
            monkeypatch.setenv(name, value)


def as_role(url: str, role: str, password: str) -> str:
    return make_url(url).set(username=role, password=password).render_as_string(False)


def alembic_config(url: str) -> Config:
    config = Config(str(API / "alembic.ini"))
    config.attributes["database_url"] = url
    return config


async def run_sql(url: str, sql: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            for statement in filter(str.strip, sql.split(";")):
                await connection.exec_driver_sql(statement)
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def stack() -> Iterator[Stack]:
    postgres = PostgresContainer(
        "pgvector/pgvector:0.8.7-pg18-trixie",
        username="postgres",
        dbname="synapse",
        driver="asyncpg",
    )
    with postgres, RedisContainer("redis:8.6.10-alpine") as redis:
        admin_url = postgres.get_connection_url()
        host = redis.get_container_host_ip()
        port = redis.get_exposed_port(redis.port)
        stack = Stack(
            admin_url=admin_url,
            app_url=as_role(admin_url, APP_ROLE, APP_PASSWORD),
            migrate_url=as_role(admin_url, MIGRATE_ROLE, MIGRATE_PASSWORD),
            redis_url=f"redis://{host}:{port}/0",
            content_url=as_role(admin_url, CONTENT_ROLE, CONTENT_PASSWORD),
            sched_url=as_role(admin_url, SCHED_ROLE, SCHED_PASSWORD),
            maint_url=as_role(admin_url, MAINT_ROLE, MAINT_PASSWORD),
        )
        asyncio.run(bootstrap_roles(stack.settings()))
        command.upgrade(alembic_config(stack.migrate_url), "head")
        asyncio.run(run_sql(stack.migrate_url, NOTES_TABLE))
        yield stack


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
