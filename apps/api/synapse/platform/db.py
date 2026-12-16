"""Database engine and the per-user unit of work.

Every request that touches user data runs inside `Database.user_tx(user_id)`. Its first statement
scopes row-level security to that user with `set_config('app.user_id', ..., true)`, the bind-safe
form of `SET LOCAL`, so the setting ends with the transaction and never leaks through the pool.
"""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Executable, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"

_SCOPE_TO_USER = text("SELECT set_config('app.user_id', :user_id, true)")
_READ_ONLY = text("SET TRANSACTION READ ONLY")


@dataclass(frozen=True, slots=True)
class UserScope:
    """The user a unit of work acts for. Row-level security is scoped to this id."""

    user_id: UUID


@dataclass(frozen=True, slots=True)
class UnitOfWork:
    """One transaction for one user. Services use the session; only `user_tx` commits.

    `read_only` is True for a transaction the database runs `READ ONLY` (a demo visitor's): it
    can take no lock that writes and makes no write."""

    session: AsyncSession
    scope: UserScope
    read_only: bool = False


# One fixed key: every writer of the shared graph takes this lock, so two builds never close a cycle
# between them and a dedup pass never races a merge (AD-4).
GRAPH_WRITE_LOCK_KEY = 4_204_001
_GRAPH_WRITE_LOCK = text("SELECT pg_advisory_xact_lock(:key)")


@dataclass(frozen=True, slots=True)
class ContentUnitOfWork:
    """One transaction for shared content. There is no user scope: shared tables hold none."""

    session: AsyncSession

    async def lock_graph(self) -> None:
        """Wait for the graph-write lock; it is released when the transaction ends."""
        await self.session.execute(_GRAPH_WRITE_LOCK, {"key": GRAPH_WRITE_LOCK_KEY})


class ContentDatabase:
    """Connects as `synapse_content`, which can write only the shared tables (AD-22)."""

    def __init__(self, url: str, *, pool_size: int = 3, max_overflow: int = 5) -> None:
        self.engine: AsyncEngine = create_async_engine(
            url, pool_size=pool_size, max_overflow=max_overflow, pool_pre_ping=True
        )
        self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def content_tx(self) -> AsyncIterator[ContentUnitOfWork]:
        """Commit when the body succeeds, roll back and re-raise when it fails."""
        async with self._sessions() as session, session.begin():
            yield ContentUnitOfWork(session=session)

    async def dispose(self) -> None:
        await self.engine.dispose()


@dataclass(frozen=True, slots=True)
class SystemUnitOfWork:
    """One read-only transaction for a sweeper. It sees id-only views and nothing user-owned."""

    session: AsyncSession


class SchedDatabase:
    """Connects as `synapse_sched`, which can read only the id-only job views (AD-22)."""

    def __init__(self, url: str, *, pool_size: int = 2, max_overflow: int = 2) -> None:
        self.engine: AsyncEngine = create_async_engine(
            url, pool_size=pool_size, max_overflow=max_overflow, pool_pre_ping=True
        )
        self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def system_tx(self) -> AsyncIterator[SystemUnitOfWork]:
        """Commit when the body succeeds, roll back and re-raise when it fails."""
        async with self._sessions() as session, session.begin():
            yield SystemUnitOfWork(session=session)

    async def dispose(self) -> None:
        await self.engine.dispose()


@dataclass(frozen=True, slots=True)
class MaintUnitOfWork:
    """One transaction for maintenance on one user's data. Row-level security is scoped to that
    user exactly as in `user_tx`, so even this role sees no other user's rows."""

    session: AsyncSession
    scope: UserScope


class MaintDatabase:
    """Connects as `synapse_maint`: deletion, memory reset, export, merge, rescore, seed."""

    def __init__(self, url: str, *, pool_size: int = 2, max_overflow: int = 2) -> None:
        self.engine: AsyncEngine = create_async_engine(
            url, pool_size=pool_size, max_overflow=max_overflow, pool_pre_ping=True
        )
        self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def maint_tx(self, user_id: UUID) -> AsyncIterator[MaintUnitOfWork]:
        """Commit when the body succeeds, roll back and re-raise when it fails."""
        if not isinstance(user_id, UUID):
            raise TypeError("maint_tx needs a UUID")
        async with self._sessions() as session, session.begin():
            await session.execute(_SCOPE_TO_USER, {"user_id": str(user_id)})
            yield MaintUnitOfWork(session=session, scope=UserScope(user_id=user_id))

    @asynccontextmanager
    async def system_tx(self) -> AsyncIterator[SystemUnitOfWork]:
        """One transaction with no user scope, for job rows and the id-only index of learners
        with evidence. It touches no user's rows except through those id-only views and tables
        (the rescore job's `rescores` row). Each learner's own work still runs in `maint_tx`."""
        async with self._sessions() as session, session.begin():
            yield SystemUnitOfWork(session=session)

    async def dispose(self) -> None:
        await self.engine.dispose()


class Database:
    def __init__(self, url: str, *, pool_size: int = 5, max_overflow: int = 10) -> None:
        self.engine: AsyncEngine = create_async_engine(
            url, pool_size=pool_size, max_overflow=max_overflow, pool_pre_ping=True
        )
        self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def user_tx(self, user_id: UUID, *, read_only: bool = False) -> AsyncIterator[UnitOfWork]:
        """Commit when the body succeeds, roll back and re-raise when it fails. `read_only` makes
        the whole transaction `READ ONLY` (the demo account's visitors), so a write is refused by
        the database even if a route forgot the demo guard."""
        if not isinstance(user_id, UUID):
            raise TypeError("user_tx needs a UUID")
        async with self._sessions() as session, session.begin():
            if read_only:
                await session.execute(_READ_ONLY)  # must be the transaction's first statement
            await session.execute(_SCOPE_TO_USER, {"user_id": str(user_id)})
            yield UnitOfWork(session=session, scope=UserScope(user_id=user_id), read_only=read_only)

    async def lookup(self, statement: Executable, params: Mapping[str, Any]) -> Any:
        """One read with no user scope, rolled back at the end.

        Row-level security hides every user-owned row here, so this is only useful for the
        SECURITY DEFINER lookups that find which user a request is for (and return only an id).
        """
        async with self.engine.connect() as connection:
            return await connection.scalar(statement, dict(params))

    async def ping(self) -> bool:
        async with self.engine.connect() as connection:
            return bool(await connection.scalar(text("SELECT 1")) == 1)

    async def schema_revision(self) -> str | None:
        """The revision recorded in `alembic_version`, or None when there is none."""
        async with self.engine.connect() as connection:
            revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
        return None if revision is None else str(revision)

    async def embedding_config(self) -> tuple[str, int] | None:
        """The embedding model and dimension the stored vectors were made with, if recorded."""
        async with self.engine.connect() as connection:
            row = (
                await connection.execute(
                    text(
                        "SELECT embedding_model, embedding_dim FROM instance_settings WHERE id = 1"
                    )
                )
            ).first()
        return None if row is None else (str(row[0]), int(row[1]))

    async def dispose(self) -> None:
        await self.engine.dispose()


def migrations_head(directory: Path = MIGRATIONS) -> str | None:
    """The head revision of the migrations folder, read from the files (no database)."""
    config = Config()
    config.set_main_option("script_location", str(directory))
    return ScriptDirectory.from_config(config).get_current_head()
