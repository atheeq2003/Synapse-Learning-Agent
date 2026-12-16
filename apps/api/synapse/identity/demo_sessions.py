"""Visitor sessions for the demo account: kept in Redis, never in `sessions`.

A visitor gets the same cookie a learner gets, but its token maps to the demo account's id in
Redis for `DEMO_SESSION_TTL_SECONDS`. Nothing about it is written to a table, so it is never
listed and never audited. Only the SHA-256 of the token is a key, as for `sessions`.
"""

from uuid import UUID

from redis.asyncio import Redis

from synapse.identity.core.demo import DEMO_SESSION_TTL_SECONDS, demo_session_key
from synapse.identity.tokens import hash_token


def _key(token: str) -> str:
    return demo_session_key(hash_token(token).hex())


async def open_visitor_session(redis: Redis, token: str, user_id: UUID) -> None:
    await redis.set(_key(token), str(user_id), ex=DEMO_SESSION_TTL_SECONDS)


async def visitor_user_id(redis: Redis, token: str) -> UUID | None:
    """The demo account's id when this token is a live visitor session, else None."""
    raw = await redis.get(_key(token))
    if raw is None:
        return None
    return UUID(raw.decode("ascii") if isinstance(raw, bytes) else str(raw))


async def end_visitor_session(redis: Redis, token: str) -> None:
    await redis.delete(_key(token))
