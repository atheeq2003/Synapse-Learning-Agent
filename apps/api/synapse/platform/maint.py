"""Operator maintenance actions that run as the migrate role, outside the API process.

The app role cannot delete users, so these connect as `synapse_migrate` (the schema owner, which
row-level security does not apply to). Used by the post-deploy smoke job until account deletion
ships in the API.
"""

import os

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.platform.roles import MAINT_ROLE, MIGRATE_ROLE, role_login
from synapse.platform.settings import SettingsError

_DELETE_USER = text("DELETE FROM users WHERE email = :email")


def migrate_url_from_env() -> str:
    """Only the migrate URL is needed, so a job holding it needs none of the app's secrets.

    It is read from the environment, outside `Settings`, on purpose: see ADR 0011.
    """
    url = os.environ.get("MIGRATE_DATABASE_URL", "").strip()
    if not url:
        raise SettingsError("Missing setting MIGRATE_DATABASE_URL. See .env.example.")
    role_login(url, "MIGRATE_DATABASE_URL", MIGRATE_ROLE)
    return url


def maint_url_from_env() -> str:
    """The maintenance URL, for the operator commands that run in the maintenance role's
    transaction. Read from the environment, outside `Settings`, like the migrate URL (ADR 0011)."""
    url = os.environ.get("MAINT_DATABASE_URL", "").strip()
    if not url:
        raise SettingsError("Missing setting MAINT_DATABASE_URL. See .env.example.")
    role_login(url, "MAINT_DATABASE_URL", MAINT_ROLE)
    return url


async def delete_user(url: str, email: str) -> int:
    """Delete the user with this normalized email; dependent rows cascade. Returns 0 or 1."""
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            result = await connection.execute(_DELETE_USER, {"email": email})
            return result.rowcount
    finally:
        await engine.dispose()
