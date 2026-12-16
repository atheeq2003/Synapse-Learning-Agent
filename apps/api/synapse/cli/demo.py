"""`synapse seed-demo`: make the demo account if it is missing (connects as MIGRATE_DATABASE_URL),
then rebuild its history from the committed fixture (connects as MAINT_DATABASE_URL).

Idempotent: a second run changes nothing but the history, which is rebuilt from the fixture with
times counted from this run. The account gets a password nobody keeps, so it can only be used
through a visitor's session.
"""

import asyncio
import os
import sys
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from synapse.demo_seed import seed as history
from synapse.demo_seed.core.fixture import FixtureError
from synapse.identity import service as identity
from synapse.platform.db import MaintDatabase
from synapse.platform.embedder import FastEmbedder
from synapse.platform.maint import maint_url_from_env, migrate_url_from_env
from synapse.platform.settings import SettingsError


def seed_demo(*, now: datetime | None = None) -> int:
    seed_time = now or datetime.now(UTC)
    try:
        url = migrate_url_from_env()
        maint_url = maint_url_from_env()
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    try:
        account = asyncio.run(_seed(url, seed_time))
    except (DBAPIError, OSError) as error:
        # Only the class name: database error text can quote statements.
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Demo seed failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    if account is None:
        print("The demo address belongs to another account.", file=sys.stderr)
        return 1
    try:
        report = asyncio.run(_history(maint_url, seed_time))
    except FixtureError as error:
        print(f"Demo history not written: {error}", file=sys.stderr)
        return 1
    except (DBAPIError, OSError) as error:
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Demo history failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    if report is None:
        print("The demo account is ready. It has no history yet.")
        return 0
    print(
        f"The demo account is ready: {report.concepts} concepts, {report.evidence} evidence rows,"
        f" {report.threads} threads, {report.sessions} sessions."
    )
    return 0


async def _history(maint_url: str, seed_time: datetime) -> history.SeedReport | None:
    """Rebuild the demo history from the committed fixture. The embedder reads the model from the
    cache directory the image bakes in (`EMBEDDING_CACHE_DIR`), if it is set."""
    fixture = history.load()
    maint = MaintDatabase(maint_url)
    try:
        embedder = FastEmbedder(cache_dir=os.environ.get("EMBEDDING_CACHE_DIR") or None)
        return await history.run(maint, embedder, fixture=fixture, seed_time=seed_time)
    finally:
        await maint.engine.dispose()


async def _seed(url: str, now: datetime) -> UUID | None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session, session.begin():
            return await identity.seed_demo_account(session, now=now)
    finally:
        await engine.dispose()
