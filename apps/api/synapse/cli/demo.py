"""`synapse seed-demo`: make the demo account if it is missing (connects as MIGRATE_DATABASE_URL).

Idempotent: a second run changes nothing. The account gets a password nobody keeps, so it can only
be used through a visitor's session. Its learner's history is added by the demo seed command.
"""

import asyncio
import sys
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from synapse.identity import service as identity
from synapse.platform.maint import migrate_url_from_env
from synapse.platform.settings import SettingsError


def seed_demo(*, now: datetime | None = None) -> int:
    try:
        url = migrate_url_from_env()
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    try:
        account = asyncio.run(_seed(url, now or datetime.now(UTC)))
    except (DBAPIError, OSError) as error:
        # Only the class name: database error text can quote statements.
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Demo seed failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    if account is None:
        print("The demo address belongs to another account.", file=sys.stderr)
        return 1
    print("The demo account is ready.")
    return 0


async def _seed(url: str, now: datetime) -> UUID | None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session, session.begin():
            return await identity.seed_demo_account(session, now=now)
    finally:
        await engine.dispose()
