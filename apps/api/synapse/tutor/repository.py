"""SQL for `tutor_threads` and `messages`. Everything runs under the caller's `user_tx` (row-level
security) and also filters by user."""

from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

_FIND_THREAD: Final = text(
    "SELECT id, concept_id, created_at FROM tutor_threads"
    " WHERE user_id = :user_id AND concept_id = :concept_id"
)
_INSERT_THREAD: Final = text(
    """
    INSERT INTO tutor_threads (id, user_id, concept_id, created_at, updated_at)
    VALUES (:id, :user_id, :concept_id, :now, :now)
    ON CONFLICT (user_id, concept_id) DO NOTHING
    """
)
# FOR UPDATE: two sends on one thread take turns, so the streaming check below cannot race.
_LOCK_THREAD: Final = text(
    "SELECT id, concept_id FROM tutor_threads WHERE id = :id AND user_id = :user_id FOR UPDATE"
)
# The trace of the request that wrote last is kept, so a background job on the thread joins it.
_TOUCH_THREAD: Final = text(
    """
    UPDATE tutor_threads SET updated_at = :now, last_traceparent = :traceparent,
        last_request_id = :request_id
    WHERE id = :id
    """
)
_THREAD_FOR_EXTRACTION: Final = text(
    """
    SELECT t.concept_id, t.last_traceparent, t.last_request_id, m.seq
    FROM tutor_threads t JOIN messages m ON m.thread_id = t.id
    WHERE t.id = :thread_id AND t.user_id = :user_id AND m.id = :message_id
        AND m.user_id = :user_id
    """
)
_TURNS_BETWEEN: Final = text(
    """
    SELECT role, content FROM messages
    WHERE thread_id = :thread_id AND user_id = :user_id AND status = 'complete'
        AND seq > :after_seq AND seq <= :upto_seq
    ORDER BY seq
    """
)
_MESSAGES: Final = text(
    """
    SELECT id, role, content, status, error_code, reply_to_id, created_at,
        relate_concept_id, relate_message_id, question_id FROM messages
    WHERE thread_id = :thread_id AND user_id = :user_id ORDER BY seq
    """
)
_STREAMING: Final = text(
    "SELECT id, updated_at FROM messages WHERE thread_id = :thread_id AND user_id = :user_id"
    " AND status = 'streaming'"
)
_INSERT_MESSAGE: Final = text(
    """
    INSERT INTO messages
        (id, thread_id, user_id, role, content, status, reply_to_id, created_at, updated_at)
    VALUES (:id, :thread_id, :user_id, :role, :content, :status, :reply_to_id, :now, :now)
    """
)
_LAST_ASSISTANT: Final = text(
    """
    SELECT id, status, reply_to_id, seq FROM messages
    WHERE thread_id = :thread_id AND user_id = :user_id AND role = 'assistant'
    ORDER BY seq DESC LIMIT 1
    """
)
# The newest finished turns before `before_seq`, newest first (the caller reverses them).
_HISTORY: Final = text(
    """
    SELECT id, role, content FROM messages
    WHERE thread_id = :thread_id AND user_id = :user_id AND status = 'complete'
        AND seq < :before_seq
    ORDER BY seq DESC LIMIT :limit
    """
)
_RATABLE: Final = text(
    """
    SELECT m.thread_id, t.concept_id, m.role, m.status, m.content,
        m.relate_concept_id, m.relate_message_id
    FROM messages m JOIN tutor_threads t ON t.id = m.thread_id
    WHERE m.id = :id AND m.user_id = :user_id AND t.user_id = :user_id
    """
)
_SEQ_OF: Final = text("SELECT seq FROM messages WHERE id = :id AND user_id = :user_id")
_SET_RELATE: Final = text(
    """
    UPDATE messages SET relate_concept_id = :concept_id, relate_message_id = :message_id
    WHERE id = :id AND user_id = :user_id
    """
)
_RESTART: Final = text(
    """
    UPDATE messages SET content = '', status = 'streaming', error_code = NULL, updated_at = :now
    WHERE id = :id AND user_id = :user_id AND status = 'failed'
    """
)
_FINISH: Final = text(
    """
    UPDATE messages SET content = :content, status = :status, error_code = :error_code,
        prompt_id = :prompt_id, model = :model, updated_at = :now
    WHERE id = :id AND user_id = :user_id AND status = 'streaming' AND updated_at = :lease
    """
)
# The stream's lease is the `updated_at` it last wrote: a sweep, a retry or a newer stream changes
# it, so a stream that lost the row can neither finish it nor keep it alive.
_BEAT: Final = text(
    """
    UPDATE messages SET updated_at = :now
    WHERE id = :id AND user_id = :user_id AND status = 'streaming' AND updated_at = :lease
    """
)
_FAIL_STALE: Final = text(
    """
    UPDATE messages SET status = 'failed', error_code = 'stale', updated_at = :now
    WHERE id = :id AND user_id = :user_id AND status = 'streaming' AND updated_at < :cutoff
    """
)
_STALE_IDS: Final = text(
    "SELECT id, user_id FROM stale_streaming_messages WHERE updated_at < :cutoff"
    " ORDER BY updated_at LIMIT :limit"
)


@dataclass(frozen=True, slots=True)
class MessageRow:
    id: UUID
    role: Literal["user", "assistant"]
    content: str
    status: Literal["complete", "streaming", "failed"]
    error_code: str | None
    reply_to_id: UUID | None
    created_at: datetime
    relate_concept_id: UUID | None  # the familiar concept the reply callout names, if any
    relate_message_id: UUID | None  # the learner's message it was learned in
    question_id: UUID | None  # the checked question an agent reply asks, if any


async def find_thread(
    session: AsyncSession, user_id: UUID, concept_id: UUID
) -> tuple[UUID, datetime] | None:
    row = (
        await session.execute(_FIND_THREAD, {"user_id": user_id, "concept_id": concept_id})
    ).first()
    return None if row is None else (row.id, row.created_at)


async def insert_thread(
    session: AsyncSession, *, thread_id: UUID, user_id: UUID, concept_id: UUID, now: datetime
) -> None:
    await session.execute(
        _INSERT_THREAD,
        {"id": thread_id, "user_id": user_id, "concept_id": concept_id, "now": now},
    )


async def lock_thread(session: AsyncSession, user_id: UUID, thread_id: UUID) -> UUID | None:
    """The thread's concept id, with the thread row locked; None when it is not the user's."""
    row = (await session.execute(_LOCK_THREAD, {"id": thread_id, "user_id": user_id})).first()
    return None if row is None else row.concept_id


async def thread_concept(session: AsyncSession, user_id: UUID, thread_id: UUID) -> UUID | None:
    row = (
        await session.execute(
            text("SELECT concept_id FROM tutor_threads WHERE id = :id AND user_id = :user_id"),
            {"id": thread_id, "user_id": user_id},
        )
    ).first()
    return None if row is None else row.concept_id


async def touch_thread(
    session: AsyncSession,
    thread_id: UUID,
    now: datetime,
    *,
    traceparent: str | None,
    request_id: str | None,
) -> None:
    await session.execute(
        _TOUCH_THREAD,
        {"id": thread_id, "now": now, "traceparent": traceparent, "request_id": request_id},
    )


@dataclass(frozen=True, slots=True)
class ThreadForExtraction:
    concept_id: UUID
    traceparent: str | None
    request_id: str | None
    message_seq: int


async def thread_for_extraction(
    session: AsyncSession, user_id: UUID, thread_id: UUID, message_id: UUID
) -> ThreadForExtraction | None:
    row = (
        await session.execute(
            _THREAD_FOR_EXTRACTION,
            {"thread_id": thread_id, "user_id": user_id, "message_id": message_id},
        )
    ).first()
    if row is None:
        return None
    return ThreadForExtraction(
        row.concept_id, row.last_traceparent, row.last_request_id, int(row.seq)
    )


async def turns_between(
    session: AsyncSession, user_id: UUID, thread_id: UUID, *, after_seq: int, upto_seq: int
) -> list[tuple[str, str]]:
    """Finished messages with `after_seq < seq <= upto_seq`, oldest first, as (role, content)."""
    result = await session.execute(
        _TURNS_BETWEEN,
        {"thread_id": thread_id, "user_id": user_id, "after_seq": after_seq, "upto_seq": upto_seq},
    )
    return [(row.role, row.content) for row in result]


# Finished tutor replies in the user's threads on any of :ids, oldest first. A thread may sit on an
# id merged into another concept since, so the caller passes every id the concept goes by.
_ANCHOR_REPLIES: Final = text(
    """
    SELECT t.concept_id, m.id AS message_id FROM tutor_threads t
    JOIN messages m ON m.thread_id = t.id AND m.user_id = t.user_id
    WHERE t.user_id = :user_id AND t.concept_id = ANY(:ids)
        AND m.role = 'assistant' AND m.status = 'complete'
    ORDER BY m.seq
    """
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))


async def anchor_replies(
    session: AsyncSession, user_id: UUID, concept_ids: list[UUID]
) -> list[tuple[UUID, UUID]]:
    """`(thread's concept id, finished tutor reply id)` pairs, oldest reply first."""
    if not concept_ids:
        return []
    result = await session.execute(_ANCHOR_REPLIES, {"user_id": user_id, "ids": concept_ids})
    return [(row.concept_id, row.message_id) for row in result]


async def messages(session: AsyncSession, user_id: UUID, thread_id: UUID) -> list[MessageRow]:
    result = await session.execute(_MESSAGES, {"thread_id": thread_id, "user_id": user_id})
    return [MessageRow(**row._mapping) for row in result]


async def streaming(
    session: AsyncSession, user_id: UUID, thread_id: UUID
) -> list[tuple[UUID, datetime]]:
    result = await session.execute(_STREAMING, {"thread_id": thread_id, "user_id": user_id})
    return [(row.id, row.updated_at) for row in result]


async def insert_message(
    session: AsyncSession,
    *,
    message_id: UUID,
    thread_id: UUID,
    user_id: UUID,
    role: Literal["user", "assistant"],
    content: str,
    status: Literal["complete", "streaming"],
    reply_to_id: UUID | None,
    now: datetime,
) -> None:
    await session.execute(
        _INSERT_MESSAGE,
        {
            "id": message_id,
            "thread_id": thread_id,
            "user_id": user_id,
            "role": role,
            "content": content,
            "status": status,
            "reply_to_id": reply_to_id,
            "now": now,
        },
    )


_INSERT_AGENT_REPLY: Final = text(
    """
    INSERT INTO messages
        (id, thread_id, user_id, role, content, status, reply_to_id, question_id, prompt_id,
         model, created_at, updated_at)
    VALUES (:id, :thread_id, :user_id, 'assistant', :content, 'complete', :reply_to_id,
            :question_id, :prompt_id, :model, :now, :now)
    """
)


async def insert_agent_reply(
    session: AsyncSession,
    *,
    message_id: UUID,
    thread_id: UUID,
    user_id: UUID,
    content: str,
    reply_to_id: UUID,
    question_id: UUID | None,
    prompt_id: str,
    model: str,
    now: datetime,
) -> None:
    """A finished tutor reply written by the agent: complete at once, with the question it asks."""
    await session.execute(
        _INSERT_AGENT_REPLY,
        {
            "id": message_id,
            "thread_id": thread_id,
            "user_id": user_id,
            "content": content,
            "reply_to_id": reply_to_id,
            "question_id": question_id,
            "prompt_id": prompt_id,
            "model": model,
            "now": now,
        },
    )


@dataclass(frozen=True, slots=True)
class LastReply:
    id: UUID
    status: str
    reply_to_id: UUID | None
    seq: int


async def last_assistant(session: AsyncSession, user_id: UUID, thread_id: UUID) -> LastReply | None:
    row = (
        await session.execute(_LAST_ASSISTANT, {"thread_id": thread_id, "user_id": user_id})
    ).first()
    return None if row is None else LastReply(row.id, row.status, row.reply_to_id, row.seq)


async def seq_of(session: AsyncSession, user_id: UUID, message_id: UUID) -> int:
    return int(await session.scalar(_SEQ_OF, {"id": message_id, "user_id": user_id}) or 0)


async def history(
    session: AsyncSession, user_id: UUID, thread_id: UUID, *, before_seq: int, limit: int
) -> list[tuple[UUID, str, str]]:
    """The newest finished turns (id, role, text) before `before_seq`, oldest first."""
    result = await session.execute(
        _HISTORY,
        {"thread_id": thread_id, "user_id": user_id, "before_seq": before_seq, "limit": limit},
    )
    return [(row.id, row.role, row.content) for row in reversed(result.all())]


async def set_relate(
    session: AsyncSession,
    user_id: UUID,
    message_id: UUID,
    *,
    concept_id: UUID | None,
    source_message_id: UUID | None,
) -> None:
    """The relate callout of an assistant message (both ids, or neither)."""
    await session.execute(
        _SET_RELATE,
        {
            "id": message_id,
            "user_id": user_id,
            "concept_id": concept_id,
            "message_id": source_message_id,
        },
    )


async def restart(session: AsyncSession, user_id: UUID, message_id: UUID, now: datetime) -> bool:
    result = await session.execute(_RESTART, {"id": message_id, "user_id": user_id, "now": now})
    return bool(result.rowcount)  # type: ignore[attr-defined]


async def finish(
    session: AsyncSession,
    user_id: UUID,
    message_id: UUID,
    *,
    content: str,
    status: Literal["complete", "failed"],
    error_code: str | None,
    prompt_id: str | None,
    model: str | None,
    lease: datetime,
    now: datetime,
) -> bool:
    result = await session.execute(
        _FINISH,
        {
            "id": message_id,
            "user_id": user_id,
            "content": content,
            "status": status,
            "error_code": error_code,
            "prompt_id": prompt_id,
            "model": model,
            "lease": lease,
            "now": now,
        },
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]


async def beat(
    session: AsyncSession, user_id: UUID, message_id: UUID, *, lease: datetime, now: datetime
) -> bool:
    """Move the lease forward; False when the stream no longer owns the row."""
    result = await session.execute(
        _BEAT, {"id": message_id, "user_id": user_id, "lease": lease, "now": now}
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]


async def fail_stale(
    session: AsyncSession, user_id: UUID, message_id: UUID, *, cutoff: datetime, now: datetime
) -> bool:
    result = await session.execute(
        _FAIL_STALE, {"id": message_id, "user_id": user_id, "cutoff": cutoff, "now": now}
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]


async def stale_ids(session: AsyncSession, cutoff: datetime, limit: int) -> list[tuple[UUID, UUID]]:
    result = await session.execute(_STALE_IDS, {"cutoff": cutoff, "limit": limit})
    return [(row.id, row.user_id) for row in result]


@dataclass(frozen=True, slots=True)
class Ratable:
    thread_id: UUID
    concept_id: UUID
    role: str
    status: str
    content: str
    relate_concept_id: UUID | None


async def ratable(session: AsyncSession, user_id: UUID, message_id: UUID) -> Ratable | None:
    """The caller's message with what a rating needs to know; None when it is not theirs."""
    row = (await session.execute(_RATABLE, {"id": message_id, "user_id": user_id})).one_or_none()
    if row is None:
        return None
    # A callout whose learned message is gone is no callout: it cannot be rated.
    relate = row.relate_concept_id if row.relate_message_id is not None else None
    return Ratable(row.thread_id, row.concept_id, row.role, row.status, row.content, relate)
