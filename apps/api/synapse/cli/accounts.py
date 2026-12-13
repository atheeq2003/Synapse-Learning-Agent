"""Operator commands about accounts: a password reset, and deleting again the accounts a restore
brought back. Both run as the migrate role (the schema owner), outside the API process, and both
write an audit entry with the operator as actor.

Each function returns the exit status and prints one line for the operator. Error text names the
problem, never a password, an address or a line of the tombstone list.
"""

import asyncio
import getpass
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from synapse.identity import repository as identity_repository
from synapse.identity import service as identity
from synapse.identity.core import emails, passwords_policy
from synapse.memory import service as memory
from synapse.memory.core import tombstones
from synapse.platform.db import MaintDatabase, UnitOfWork, UserScope
from synapse.platform.maint import migrate_url_from_env
from synapse.platform.settings import SettingsError, load_settings
from synapse.platform.telemetry.logs import set_user_ref_secret

PASSWORD_PROMPT = (
    f"New password ({passwords_policy.MIN_LENGTH} to {passwords_policy.MAX_LENGTH} characters): "
)


class LineInput(Protocol):
    """What the password is read from: a terminal (`isatty`) or a pipe or file."""

    def isatty(self) -> bool: ...

    def readline(self) -> str: ...


def read_new_password(stdin: LineInput, *, prompt: Callable[[str], str] = getpass.getpass) -> str:
    """From a terminal, typed without echo. From a pipe or a file, its first line."""
    if stdin.isatty():
        return prompt(PASSWORD_PROMPT)
    return stdin.readline().rstrip("\r\n")


def reset_password(email: str, *, password: str, now: datetime | None = None) -> int:
    """Set a new password for the account with this email and sign it out everywhere."""
    if not passwords_policy.is_allowed(password):
        print(
            f"The password must be {passwords_policy.MIN_LENGTH} to "
            f"{passwords_policy.MAX_LENGTH} characters.",
            file=sys.stderr,
        )
        return 1
    try:
        url = migrate_url_from_env()
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    try:
        changed = asyncio.run(
            _reset(url, emails.normalize(email), password, now or datetime.now(UTC))
        )
    except (DBAPIError, OSError) as error:
        # Only the class name: database error text can quote statements.
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Password reset failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    if not changed:
        print("No account has that email address.", file=sys.stderr)
        return 1
    print("Password reset. The account is signed out everywhere.")
    return 0


async def _reset(url: str, email: str, password: str, now: datetime) -> bool:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session, session.begin():
            user_id = await identity_repository.operator_user_id_by_email(session, email)
            if user_id is None:
                return False
            uow = UnitOfWork(session=session, scope=UserScope(user_id=user_id))
            await identity.reset_password_by_operator(uow, new_password=password, now=now)
            return True
    finally:
        await engine.dispose()


def reapply_deletions(listed: str, *, now: datetime | None = None) -> int:
    """Delete again every restored account on the tombstone list (`listed` is the file's text)."""
    try:
        references = tombstones.parse(listed)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    try:
        settings = load_settings()
        set_user_ref_secret(settings)
        migrate_url = migrate_url_from_env()
        maint_url = settings.require("maint_database_url")
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    try:
        deleted = asyncio.run(
            _reapply(migrate_url, maint_url, references, now or datetime.now(UTC))
        )
    except (DBAPIError, OSError) as error:
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Re-deleting failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    print(f"Deleted again {deleted} account{'' if deleted == 1 else 's'} from the tombstone list.")
    return 0


async def _reapply(migrate_url: str, maint_url: str, listed: frozenset[str], now: datetime) -> int:
    engine = create_async_engine(migrate_url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session, session.begin():
            due = await memory.plan_reapply_deletions(session, listed=listed)
    finally:
        await engine.dispose()
    if not due:
        return 0
    maint = MaintDatabase(maint_url)
    try:
        return await memory.reapply_deletions(maint, due=due, now=now)
    finally:
        await maint.dispose()
