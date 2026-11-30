"""Create or update the two database roles the app and migrations log in as.

Statements are built by Postgres itself with `format('%I', '%L')`, so role names and passwords are
always quoted correctly; nothing is concatenated in Python.
"""

from dataclasses import dataclass

from sqlalchemy import TextClause, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

from synapse.platform.settings import APP_ROLE, MIGRATE_ROLE, Settings, SettingsError

__all__ = ["APP_ROLE", "MIGRATE_ROLE", "bootstrap_roles", "role_login"]

_ATTRIBUTES = "LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE"
_BUILD_ROLE = {
    exists: text(
        f"SELECT format('{verb} ROLE %I WITH {_ATTRIBUTES} PASSWORD %L',"
        " CAST(:name AS text), CAST(:password AS text))"
    )
    for exists, verb in ((False, "CREATE"), (True, "ALTER"))
}
_ROLE_EXISTS = text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :name)")
_SCHEMA_STATEMENTS = (
    text("SELECT format('ALTER SCHEMA public OWNER TO %I', CAST(:migrate AS text))"),
    text("SELECT 'REVOKE ALL ON SCHEMA public FROM PUBLIC'"),
    text("SELECT format('GRANT USAGE ON SCHEMA public TO %I', CAST(:app AS text))"),
)


@dataclass(frozen=True, slots=True)
class RoleLogin:
    name: str
    password: str


def role_login(url: str, setting: str, expected_role: str) -> RoleLogin:
    """The role's password comes from its own connection URL, whose user must be that role."""
    try:
        parsed = make_url(url)
    except (ArgumentError, ValueError):
        parsed = None
    # Checked outside the except block so the parse error, which holds the URL, is not chained.
    if parsed is None:
        raise SettingsError(f"Invalid setting {setting}. See .env.example.")
    if parsed.username != expected_role:
        raise SettingsError(f"{setting} must connect as {expected_role}. See .env.example.")
    if not parsed.password:
        raise SettingsError(f"{setting} has no password. See .env.example.")
    return RoleLogin(name=expected_role, password=str(parsed.password))


async def bootstrap_roles(settings: Settings) -> None:
    """Idempotent: a re-run keeps the attributes and sets the passwords from the URLs again."""
    admin_url = settings.require("admin_database_url")
    app = role_login(settings.database_url.get_secret_value(), "DATABASE_URL", APP_ROLE)
    migrate = role_login(
        settings.require("migrate_database_url"), "MIGRATE_DATABASE_URL", MIGRATE_ROLE
    )
    engine = create_async_engine(admin_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            # Role statements hold plaintext passwords: keep them out of the server log.
            await connection.exec_driver_sql("SET LOCAL log_statement = 'none'")
            await connection.exec_driver_sql("SET LOCAL log_min_error_statement = 'panic'")
            await connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
            for login in (migrate, app):
                await _upsert_role(connection, login)
            for build in _SCHEMA_STATEMENTS:
                await _run_built(connection, build, {"app": app.name, "migrate": migrate.name})
    finally:
        await engine.dispose()


async def _upsert_role(connection: AsyncConnection, login: RoleLogin) -> None:
    exists = bool(await connection.scalar(_ROLE_EXISTS, {"name": login.name}))
    await _run_built(
        connection, _BUILD_ROLE[exists], {"name": login.name, "password": login.password}
    )


async def _run_built(
    connection: AsyncConnection, build: TextClause, params: dict[str, str]
) -> None:
    statement = await connection.scalar(build, params)
    await connection.exec_driver_sql(str(statement))
