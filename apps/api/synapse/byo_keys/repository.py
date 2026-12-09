"""SQL for `byo_keys`. Every statement runs under a learner's unit of work, so row-level security
limits it to that learner; each one also filters by `user_id`."""

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_UPSERT: Final = text(
    """
    INSERT INTO byo_keys
        (id, user_id, provider, key_version, nonce, ciphertext, last_four, created_at,
         first_used_at, saved_request_key)
    VALUES (:id, :user_id, :provider, :key_version, :nonce, :ciphertext, :last_four, :now,
            NULL, :request_key)
    ON CONFLICT (user_id, provider) DO UPDATE SET
        key_version = EXCLUDED.key_version,
        nonce = EXCLUDED.nonce,
        ciphertext = EXCLUDED.ciphertext,
        last_four = EXCLUDED.last_four,
        created_at = EXCLUDED.created_at,
        first_used_at = NULL,
        saved_request_key = EXCLUDED.saved_request_key
    """
)
_ONE: Final = text(
    """
    SELECT id, key_version, nonce, ciphertext, last_four, created_at, first_used_at,
           saved_request_key
    FROM byo_keys WHERE user_id = :user_id AND provider = :provider
    """
)
_LIST: Final = text(
    "SELECT provider, last_four, created_at FROM byo_keys WHERE user_id = :user_id"
    " ORDER BY provider"
)
_DELETE: Final = text(
    "DELETE FROM byo_keys WHERE user_id = :user_id AND provider = :provider RETURNING id"
)
_MARK_USED: Final = text(
    "UPDATE byo_keys SET first_used_at = :now"
    " WHERE user_id = :user_id AND provider = :provider AND first_used_at IS NULL RETURNING id"
)


@dataclass(frozen=True, slots=True)
class StoredKey:
    id: UUID
    key_version: int
    nonce: bytes
    ciphertext: bytes
    last_four: str
    created_at: datetime
    first_used_at: datetime | None
    saved_request_key: str | None


@dataclass(frozen=True, slots=True)
class KeyRow:
    provider: str
    last_four: str
    created_at: datetime


async def upsert(
    session: AsyncSession,
    *,
    key_id: UUID,
    user_id: UUID,
    provider: str,
    key_version: int,
    nonce: bytes,
    ciphertext: bytes,
    last_four: str,
    now: datetime,
    request_key: str,
) -> None:
    await session.execute(
        _UPSERT,
        {
            "id": key_id,
            "user_id": user_id,
            "provider": provider,
            "key_version": key_version,
            "nonce": nonce,
            "ciphertext": ciphertext,
            "last_four": last_four,
            "now": now,
            "request_key": request_key,
        },
    )


async def one(session: AsyncSession, user_id: UUID, provider: str) -> StoredKey | None:
    row = (await session.execute(_ONE, {"user_id": user_id, "provider": provider})).one_or_none()
    if row is None:
        return None
    return StoredKey(
        id=row.id,
        key_version=row.key_version,
        nonce=bytes(row.nonce),
        ciphertext=bytes(row.ciphertext),
        last_four=row.last_four,
        created_at=row.created_at,
        first_used_at=row.first_used_at,
        saved_request_key=row.saved_request_key,
    )


async def all_for(session: AsyncSession, user_id: UUID) -> list[KeyRow]:
    rows = (await session.execute(_LIST, {"user_id": user_id})).all()
    return [KeyRow(row.provider, row.last_four, row.created_at) for row in rows]


async def delete(session: AsyncSession, user_id: UUID, provider: str) -> bool:
    row = (await session.execute(_DELETE, {"user_id": user_id, "provider": provider})).first()
    return row is not None


async def mark_used(session: AsyncSession, user_id: UUID, provider: str, now: datetime) -> bool:
    """Set the first-use time. False when it was already set, so the audit event is written once."""
    row = (
        await session.execute(_MARK_USED, {"user_id": user_id, "provider": provider, "now": now})
    ).first()
    return row is not None
