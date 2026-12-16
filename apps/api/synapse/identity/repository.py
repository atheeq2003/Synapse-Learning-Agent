"""SQL for `users`, `email_tokens` and `sessions`. Reads and writes run under the caller's
`user_tx`, so row-level security limits them to that user; the pre-auth lookups return only an
id."""

from dataclasses import dataclass
from datetime import datetime
from typing import Final, cast
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.identity.core.tokens import TokenPurpose
from synapse.platform.db import Database

_USER_ID_BY_EMAIL: Final = text("SELECT auth_user_id_by_email(:email)")
_USER_ID_BY_TOKEN: Final = text("SELECT auth_user_id_by_token(:digest)")
_USER_ID_BY_SESSION: Final = text("SELECT auth_session_user_id(:digest)")
_USER_ID_BY_OAUTH: Final = text("SELECT auth_user_id_by_oauth(:provider, :subject)")
# Only the operator commands use these, under the migrate role (row-level security does not apply).
_OPERATOR_USER_ID_BY_EMAIL: Final = text("SELECT id FROM users WHERE email = :email")
_ALL_USER_IDS: Final = text("SELECT id FROM users")
# The demo account's id, read by the pre-auth lookup (it returns the id and nothing else).
_DEMO_USER_ID: Final = text("SELECT auth_demo_user_id()")
_ANY_DEMO_USER_ID: Final = text(
    "SELECT id FROM users WHERE is_demo ORDER BY created_at, id LIMIT 1"
)
_INSERT_DEMO_USER: Final = text(
    """
    INSERT INTO users
        (id, email, password_hash, email_confirmed_at, created_at, updated_at, is_demo)
    VALUES (:id, :email, :password_hash, :now, :now, :now, true)
    -- Never take over an existing row: an account that already has this address keeps its data.
    ON CONFLICT (email) DO NOTHING
    RETURNING id
    """
)

# A conflict on the unique email means the address is taken, possibly by a sign-up that
# committed a moment ago; nothing is returned then.
_INSERT_USER: Final = text(
    """
    INSERT INTO users (id, email, password_hash, email_confirmed_at, created_at, updated_at)
    VALUES (:id, :email, :password_hash, NULL, :now, :now)
    ON CONFLICT (email) DO NOTHING
    RETURNING id
    """
)
_GET_USER: Final = text(
    "SELECT id, email, password_hash, email_confirmed_at, created_at, status"
    " FROM users WHERE id = :id"
)
# Only an active account can start its deletion; a second request finds nothing to change.
_MARK_DELETING: Final = text(
    """
    UPDATE users SET status = 'deleting', deletion_requested_at = :now, updated_at = :now
    WHERE id = :id AND status = 'active'
    RETURNING id
    """
)
# A share lock: a deletion request in flight waits for the writer that holds it, and a writer that
# starts after the request commits sees `deleting`.
_STATUS_FOR_SHARE: Final = text("SELECT status FROM users WHERE id = :id FOR SHARE")
_IS_DEMO: Final = text("SELECT is_demo FROM users WHERE id = :id")
_CONFIRM_EMAIL: Final = text(
    """
    UPDATE users SET email_confirmed_at = coalesce(email_confirmed_at, :now), updated_at = :now
    WHERE id = :id
    """
)
_SET_PASSWORD: Final = text(
    "UPDATE users SET password_hash = :password_hash, updated_at = :now WHERE id = :id"
)
_INSERT_TOKEN: Final = text(
    """
    INSERT INTO email_tokens
        (id, user_id, purpose, token_hash, expires_at, used_at, created_at, updated_at)
    VALUES (:id, :user_id, :purpose, :digest, :expires_at, NULL, :now, :now)
    """
)
_RETIRE_TOKENS: Final = text(
    """
    UPDATE email_tokens SET used_at = :now, updated_at = :now
    WHERE user_id = :user_id AND purpose = :purpose AND used_at IS NULL
    """
)
_GET_TOKEN: Final = text(
    """
    SELECT id, user_id, purpose, expires_at, used_at FROM email_tokens
    WHERE token_hash = :digest
    """
)
_USE_TOKEN: Final = text(
    "UPDATE email_tokens SET used_at = :now, updated_at = :now WHERE id = :id AND used_at IS NULL"
)


_INSERT_SESSION: Final = text(
    """
    INSERT INTO sessions (id, user_id, token_hash, user_agent, country, created_at, last_seen_at)
    VALUES (:id, :user_id, :digest, :user_agent, :country, :now, :now)
    """
)
_GET_SESSION: Final = text(
    "SELECT id, user_id, last_seen_at, revoked_at FROM sessions WHERE token_hash = :digest"
)
_TOUCH_SESSION: Final = text(
    "UPDATE sessions SET last_seen_at = :now WHERE id = :id AND revoked_at IS NULL"
)
_REVOKE_SESSION: Final = text(
    "UPDATE sessions SET revoked_at = :now WHERE id = :id AND revoked_at IS NULL"
)
# Working sessions, newest first; the page after `(:after_at, :after_id)` when given. The caller
# asks for one row more than a page, to know whether another page follows. RLS limits the rows to
# the caller's user.
_LIST_SESSIONS: Final = text(
    """
    SELECT id, user_agent, country, created_at, last_seen_at FROM sessions
    WHERE revoked_at IS NULL
      AND last_seen_at >= :idle_after
      AND (CAST(:after_at AS timestamptz) IS NULL
           OR (created_at, id) < (CAST(:after_at AS timestamptz), CAST(:after_id AS uuid)))
    ORDER BY created_at DESC, id DESC
    LIMIT :limit
    """
)
_REVOKE_OTHER_SESSION: Final = text(
    """
    UPDATE sessions SET revoked_at = :now
    WHERE id = :id AND revoked_at IS NULL AND last_seen_at >= :idle_after
    RETURNING id
    """
)
_REVOKE_USER_SESSIONS: Final = text(
    "UPDATE sessions SET revoked_at = :now WHERE user_id = :user_id AND revoked_at IS NULL"
)


# A conflict means the provider account, or this provider for this user, is already linked.
_INSERT_OAUTH_ACCOUNT: Final = text(
    """
    INSERT INTO oauth_accounts (id, user_id, provider, provider_subject, created_at)
    VALUES (:id, :user_id, :provider, :subject, :now)
    ON CONFLICT DO NOTHING
    RETURNING id
    """
)


@dataclass(frozen=True, slots=True)
class UserRow:
    id: UUID
    email: str
    password_hash: str | None  # None: the account signed up with a provider, no password
    email_confirmed_at: datetime | None
    created_at: datetime
    status: str = "active"  # `active`, or `deleting` while the account's deletion runs


@dataclass(frozen=True, slots=True)
class TokenRow:
    id: UUID
    user_id: UUID
    purpose: TokenPurpose
    expires_at: datetime
    used_at: datetime | None


@dataclass(frozen=True, slots=True)
class SessionListRow:
    id: UUID
    user_agent: str | None
    country: str | None
    created_at: datetime
    last_seen_at: datetime


@dataclass(frozen=True, slots=True)
class SessionRow:
    id: UUID
    user_id: UUID
    last_seen_at: datetime
    revoked_at: datetime | None


async def demo_user_id(database: Database) -> UUID | None:
    """The demo account's id for a visitor, before any user is known (see `auth_demo_user_id`)."""
    user_id: UUID | None = await database.lookup(_DEMO_USER_ID, {})
    return user_id


async def seed_demo_user(
    session: AsyncSession, *, user_id: UUID, email: str, password_hash: str, now: datetime
) -> UUID | None:
    """The demo account, made if there is none. Returns the id of the account that exists after
    the call, or None when the address belongs to some other account. Migrate role only."""
    existing: UUID | None = await session.scalar(_ANY_DEMO_USER_ID)
    if existing is not None:
        return existing
    params = {"id": user_id, "email": email, "password_hash": password_hash, "now": now}
    inserted: UUID | None = await session.scalar(_INSERT_DEMO_USER, params)
    if inserted is not None:
        return inserted
    # No row inserted: a concurrent seed made the demo account, or the address is another account's.
    made_meanwhile: UUID | None = await session.scalar(_ANY_DEMO_USER_ID)
    return made_meanwhile


async def user_id_by_email(database: Database, email: str) -> UUID | None:
    user_id: UUID | None = await database.lookup(_USER_ID_BY_EMAIL, {"email": email})
    return user_id


async def operator_user_id_by_email(session: AsyncSession, email: str) -> UUID | None:
    """The account with this normalized email, for the operator command (migrate role only)."""
    user_id: UUID | None = await session.scalar(_OPERATOR_USER_ID_BY_EMAIL, {"email": email})
    return user_id


async def all_user_ids(session: AsyncSession) -> list[UUID]:
    """Every account id, for the restore step (migrate role only)."""
    return [row[0] for row in await session.execute(_ALL_USER_IDS)]


async def user_id_by_token(database: Database, digest: bytes) -> UUID | None:
    user_id: UUID | None = await database.lookup(_USER_ID_BY_TOKEN, {"digest": digest})
    return user_id


async def user_id_by_session(database: Database, digest: bytes) -> UUID | None:
    user_id: UUID | None = await database.lookup(_USER_ID_BY_SESSION, {"digest": digest})
    return user_id


async def user_id_by_oauth(database: Database, provider: str, subject: str) -> UUID | None:
    user_id: UUID | None = await database.lookup(
        _USER_ID_BY_OAUTH, {"provider": provider, "subject": subject}
    )
    return user_id


async def insert_oauth_account(
    session: AsyncSession,
    *,
    account_id: UUID,
    user_id: UUID,
    provider: str,
    subject: str,
    now: datetime,
) -> bool:
    """True when the link was made; False when it, or this provider for this user, exists."""
    params = {
        "id": account_id,
        "user_id": user_id,
        "provider": provider,
        "subject": subject,
        "now": now,
    }
    return await session.scalar(_INSERT_OAUTH_ACCOUNT, params) is not None


async def insert_user(
    session: AsyncSession, *, user_id: UUID, email: str, password_hash: str | None, now: datetime
) -> bool:
    """True when the row was made; False when the email already has an account."""
    params = {"id": user_id, "email": email, "password_hash": password_hash, "now": now}
    inserted = await session.scalar(_INSERT_USER, params)
    return inserted is not None


async def get_user(session: AsyncSession, user_id: UUID) -> UserRow | None:
    row = (await session.execute(_GET_USER, {"id": user_id})).one_or_none()
    if row is None:
        return None
    return UserRow(
        id=row.id,
        email=row.email,
        password_hash=row.password_hash,
        email_confirmed_at=row.email_confirmed_at,
        created_at=row.created_at,
        status=row.status,
    )


async def mark_deleting(session: AsyncSession, user_id: UUID, now: datetime) -> bool:
    """True when the account was active and is now `deleting`."""
    return await session.scalar(_MARK_DELETING, {"id": user_id, "now": now}) is not None


async def status_for_share(session: AsyncSession, user_id: UUID) -> str | None:
    value: str | None = await session.scalar(_STATUS_FOR_SHARE, {"id": user_id})
    return value


async def confirm_email(session: AsyncSession, user_id: UUID, now: datetime) -> None:
    await session.execute(_CONFIRM_EMAIL, {"id": user_id, "now": now})


async def set_password(
    session: AsyncSession, user_id: UUID, password_hash: str, now: datetime
) -> None:
    await session.execute(
        _SET_PASSWORD, {"id": user_id, "password_hash": password_hash, "now": now}
    )


async def insert_token(
    session: AsyncSession,
    *,
    token_id: UUID,
    user_id: UUID,
    purpose: TokenPurpose,
    digest: bytes,
    expires_at: datetime,
    now: datetime,
) -> None:
    await session.execute(
        _INSERT_TOKEN,
        {
            "id": token_id,
            "user_id": user_id,
            "purpose": purpose,
            "digest": digest,
            "expires_at": expires_at,
            "now": now,
        },
    )


async def retire_tokens(
    session: AsyncSession, user_id: UUID, purpose: TokenPurpose, now: datetime
) -> None:
    """Mark the user's unused tokens of this purpose used, so only the newest link works."""
    await session.execute(_RETIRE_TOKENS, {"user_id": user_id, "purpose": purpose, "now": now})


async def get_token(session: AsyncSession, digest: bytes) -> TokenRow | None:
    row = (await session.execute(_GET_TOKEN, {"digest": digest})).one_or_none()
    if row is None:
        return None
    return TokenRow(
        id=row.id,
        user_id=row.user_id,
        purpose=cast(TokenPurpose, row.purpose),  # the table's check allows only these
        expires_at=row.expires_at,
        used_at=row.used_at,
    )


async def use_token(session: AsyncSession, token_id: UUID, now: datetime) -> bool:
    """Mark one token used. False when another request used it first."""
    result = await session.execute(_USE_TOKEN, {"id": token_id, "now": now})
    return bool(getattr(result, "rowcount", 0) == 1)


async def insert_session(
    session: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    digest: bytes,
    user_agent: str | None,
    country: str | None,
    now: datetime,
) -> None:
    await session.execute(
        _INSERT_SESSION,
        {
            "id": session_id,
            "user_id": user_id,
            "digest": digest,
            "user_agent": user_agent,
            "country": country,
            "now": now,
        },
    )


async def get_session(session: AsyncSession, digest: bytes) -> SessionRow | None:
    row = (await session.execute(_GET_SESSION, {"digest": digest})).one_or_none()
    if row is None:
        return None
    return SessionRow(
        id=row.id, user_id=row.user_id, last_seen_at=row.last_seen_at, revoked_at=row.revoked_at
    )


_SESSION_WORKING: Final = text(
    """
    SELECT EXISTS (
        SELECT 1 FROM sessions
        WHERE id = :id AND revoked_at IS NULL AND last_seen_at >= :idle_after
    )
    """
)
_DELETE_OAUTH_LINKS: Final = text("DELETE FROM oauth_accounts WHERE user_id = :user_id")


async def session_working(session: AsyncSession, session_id: UUID, *, idle_after: datetime) -> bool:
    """Whether the session is neither revoked nor idle, as the caller's row (RLS applies)."""
    params = {"id": session_id, "idle_after": idle_after}
    return bool(await session.scalar(_SESSION_WORKING, params))


async def delete_oauth_links(session: AsyncSession, user_id: UUID) -> int:
    """Unlink every provider account of the user; the number removed."""
    result = await session.execute(_DELETE_OAUTH_LINKS, {"user_id": user_id})
    return int(result.rowcount)  # type: ignore[attr-defined]


async def touch_session(session: AsyncSession, session_id: UUID, now: datetime) -> None:
    await session.execute(_TOUCH_SESSION, {"id": session_id, "now": now})


async def revoke_session(session: AsyncSession, session_id: UUID, now: datetime) -> None:
    await session.execute(_REVOKE_SESSION, {"id": session_id, "now": now})


async def revoke_user_sessions(session: AsyncSession, user_id: UUID, now: datetime) -> int:
    """Revoke every unrevoked session of the user; the number revoked."""
    result = await session.execute(_REVOKE_USER_SESSIONS, {"user_id": user_id, "now": now})
    return int(getattr(result, "rowcount", 0))


async def list_sessions(
    session: AsyncSession,
    *,
    idle_after: datetime,
    after: tuple[datetime, UUID] | None,
    limit: int,
) -> list[SessionListRow]:
    """Up to `limit` working sessions, newest first, after the `(created_at, id)` pair if given."""
    params = {
        "idle_after": idle_after,
        "after_at": None if after is None else after[0],
        "after_id": None if after is None else after[1],
        "limit": limit,
    }
    rows = (await session.execute(_LIST_SESSIONS, params)).all()
    return [
        SessionListRow(
            id=row.id,
            user_agent=row.user_agent,
            country=row.country,
            created_at=row.created_at,
            last_seen_at=row.last_seen_at,
        )
        for row in rows
    ]


async def revoke_working_session(
    session: AsyncSession, session_id: UUID, *, now: datetime, idle_after: datetime
) -> bool:
    """Revoke one working session of the scoped user. False when there is none with this id."""
    params = {"id": session_id, "now": now, "idle_after": idle_after}
    return await session.scalar(_REVOKE_OTHER_SESSION, params) is not None


async def is_demo(session: AsyncSession, user_id: UUID) -> bool:
    """Whether the account is the shared demo account (it cannot start agent runs)."""
    return bool(await session.scalar(_IS_DEMO, {"id": user_id}))
