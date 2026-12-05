"""Create or update the two database roles the app and migrations log in as.

Statements are built by Postgres itself with `format('%I', '%L')`, so role names and passwords are
always quoted correctly; nothing is concatenated in Python. Passwords are sent as SCRAM-SHA-256
verifiers computed here, so the plaintext never reaches the server, its logs or its stats views.
"""

import base64
import hashlib
import hmac
import secrets
import stringprep
import unicodedata
from dataclasses import dataclass

from sqlalchemy import TextClause, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

from synapse.platform.settings import (
    APP_ROLE,
    CONTENT_ROLE,
    MAINT_ROLE,
    MIGRATE_ROLE,
    SCHED_ROLE,
    Settings,
    SettingsError,
)

__all__ = [
    "APP_ROLE",
    "CONTENT_ROLE",
    "MAINT_ROLE",
    "MIGRATE_ROLE",
    "SCHED_ROLE",
    "bootstrap_roles",
    "role_login",
    "scram_verifier",
]

_ATTRIBUTES = "LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE"
_BUILD_ROLE = {
    exists: text(
        f"SELECT format('{verb} ROLE %I WITH {_ATTRIBUTES} PASSWORD %L',"
        " CAST(:name AS text), CAST(:password AS text))"
    )
    for exists, verb in ((False, "CREATE"), (True, "ALTER"))
}
SCRAM_ITERATIONS = 4096  # Postgres's default (scram_iterations).
_ROLE_EXISTS = text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :name)")
_SCHEMA_STATEMENTS = (
    text("SELECT format('ALTER SCHEMA public OWNER TO %I', CAST(:migrate AS text))"),
    text("SELECT 'REVOKE ALL ON SCHEMA public FROM PUBLIC'"),
    text("SELECT format('GRANT USAGE ON SCHEMA public TO %I', CAST(:app AS text))"),
    text("SELECT format('GRANT USAGE ON SCHEMA public TO %I', CAST(:content AS text))"),
    text("SELECT format('GRANT USAGE ON SCHEMA public TO %I', CAST(:sched AS text))"),
    text("SELECT format('GRANT USAGE ON SCHEMA public TO %I', CAST(:maint AS text))"),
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
    # The content role always exists, because migrations grant to it. Without its URL it gets a
    # random password nobody knows, so it cannot log in until CONTENT_DATABASE_URL is set.
    if settings.content_database_url is None:
        content = RoleLogin(name=CONTENT_ROLE, password=secrets.token_urlsafe(32))
    else:
        content = role_login(
            settings.content_database_url.get_secret_value(),
            "CONTENT_DATABASE_URL",
            CONTENT_ROLE,
        )
    if settings.sched_database_url is None:
        sched = RoleLogin(name=SCHED_ROLE, password=secrets.token_urlsafe(32))
    else:
        sched = role_login(
            settings.sched_database_url.get_secret_value(), "SCHED_DATABASE_URL", SCHED_ROLE
        )
    if settings.maint_database_url is None:
        maint = RoleLogin(name=MAINT_ROLE, password=secrets.token_urlsafe(32))
    else:
        maint = role_login(
            settings.maint_database_url.get_secret_value(), "MAINT_DATABASE_URL", MAINT_ROLE
        )
    engine = create_async_engine(admin_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
            for login in (migrate, app, content, sched, maint):
                await _upsert_role(connection, login)
            names = {
                "app": app.name,
                "migrate": migrate.name,
                "content": content.name,
                "sched": sched.name,
                "maint": maint.name,
            }
            for build in _SCHEMA_STATEMENTS:
                await _run_built(connection, build, names)
    finally:
        await engine.dispose()


async def _upsert_role(connection: AsyncConnection, login: RoleLogin) -> None:
    exists = bool(await connection.scalar(_ROLE_EXISTS, {"name": login.name}))
    await _run_built(
        connection,
        _BUILD_ROLE[exists],
        {"name": login.name, "password": scram_verifier(login.password)},
    )


async def _run_built(
    connection: AsyncConnection, build: TextClause, params: dict[str, str]
) -> None:
    statement = await connection.scalar(build, params)
    await connection.exec_driver_sql(str(statement))


def scram_verifier(password: str, salt: bytes | None = None) -> str:
    """The SCRAM-SHA-256 verifier Postgres stores for `password`, the form psql's password
    command sends instead of the plaintext."""
    salt = secrets.token_bytes(16) if salt is None else salt
    salted = hashlib.pbkdf2_hmac("sha256", _saslprep(password).encode(), salt, SCRAM_ITERATIONS)
    stored_key = hashlib.sha256(hmac.digest(salted, b"Client Key", "sha256")).digest()
    server_key = hmac.digest(salted, b"Server Key", "sha256")
    return f"SCRAM-SHA-256${SCRAM_ITERATIONS}:{_b64(salt)}${_b64(stored_key)}:{_b64(server_key)}"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


_PROHIBITED = (
    stringprep.in_table_a1,
    stringprep.in_table_c12,
    stringprep.in_table_c21_c22,
    stringprep.in_table_c3,
    stringprep.in_table_c4,
    stringprep.in_table_c5,
    stringprep.in_table_c6,
    stringprep.in_table_c7,
    stringprep.in_table_c8,
    stringprep.in_table_c9,
)


def _saslprep(password: str) -> str:
    """SASLprep (RFC 4013) as Postgres and asyncpg apply it to SCRAM passwords.

    ASCII passwords are used as they are, and so is any password SASLprep rejects.
    """
    if password.isascii():
        return password
    mapped = "".join(
        " " if stringprep.in_table_c12(char) else char
        for char in password
        if not stringprep.in_table_b1(char)
    )
    prepared = unicodedata.normalize("NFKC", mapped)
    if not prepared or any(check(char) for char in prepared for check in _PROHIBITED):
        return password
    right_to_left = [stringprep.in_table_d1(char) for char in prepared]
    if any(right_to_left) and (
        any(stringprep.in_table_d2(char) for char in prepared)
        or not (right_to_left[0] and right_to_left[-1])
    ):
        return password
    return prepared
