"""The Memory page: `GET /v1/memory`, a concept's notes, and deleting notes.

Rows and states come from the server; the web only shows them. "I know this" and "I don't know
this" on a row use the same routes as the map (`/concepts/{id}/know`, `/concepts/{id}/dont-know`).
"""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel

from synapse.http.client import SIGNED_IN_LIMIT, ClientIpHash
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from synapse.memory import service as memory
from synapse.memory.core.listing import DEFAULT_LIMIT, MAX_LIMIT, MAX_QUERY_CHARS

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])


class MemoryTopic(BaseModel):
    topic_id: UUID
    name: str


class MemoryItem(BaseModel):
    """One concept the learner has evidence or memory notes on. `state` is computed by the
    server from the learner's evidence."""

    concept_id: UUID
    name: str
    topics: list[MemoryTopic]
    state: Literal["unknown", "learning", "fading", "learned"]
    misconception: bool = False  # an open misconception flag is on this concept
    # 0 to 1; null when there is none to show (Unknown with no open misconception).
    score: float | None = None
    last_activity: datetime
    notes: int


class MemoryList(BaseModel):
    items: list[MemoryItem]
    next_cursor: str | None


class MemoryNote(BaseModel):
    """A note from an earlier tutor thread. `kind`: where they learned it, an analogy that worked,
    or a misconception."""

    id: UUID
    kind: Literal["learned_where", "analogy_worked", "misconception"]
    text: str
    created_at: datetime


class MemoryNotes(BaseModel):
    items: list[MemoryNote]


class NotesDeleted(BaseModel):
    deleted: int


def _now() -> datetime:
    return datetime.now(UTC)


@router.get("/memory", openapi_extra=effects("read"))
async def get_memory(
    principal: CurrentSession,
    q: Annotated[str | None, Query(max_length=MAX_QUERY_CHARS)] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> MemoryList:
    """The concepts the signed-in learner has evidence or memory notes on, newest activity first,
    each with the topics whose map holds it, its state and its number of notes. `q` filters by
    name (case-insensitive). Pass `next_cursor` as `cursor` for the next page; 422
    `invalid_cursor` for a cursor this route did not make."""
    found = await memory.memory_page(principal.uow, query=q, cursor=cursor, limit=limit, now=_now())
    return MemoryList(
        items=[
            MemoryItem(
                concept_id=row.concept_id,
                name=row.name,
                topics=[MemoryTopic(topic_id=t.topic_id, name=t.name) for t in row.topics],
                state=row.state,
                misconception=row.misconception,
                score=row.score,
                last_activity=row.last_activity,
                notes=row.notes,
            )
            for row in found.items
        ],
        next_cursor=found.next_cursor,
    )


@router.get("/memory/concepts/{concept_id}/notes", openapi_extra=effects("read"))
async def get_memory_notes(concept_id: UUID, principal: CurrentSession) -> MemoryNotes:
    """The signed-in learner's memory notes on one concept, newest first (at most 50). Deleted
    notes are never listed; a concept with no notes of theirs gives an empty list."""
    notes = await memory.notes_for(principal.uow, concept_id)
    return MemoryNotes(
        items=[
            MemoryNote(id=n.id, kind=n.kind, text=n.text, created_at=n.created_at) for n in notes
        ]
    )


@router.delete(
    "/memory/notes/{note_id}",
    status_code=204,
    response_class=Response,
    openapi_extra=effects("write") | csrf_header(),
)
async def delete_memory_note(note_id: UUID, principal: CurrentSession) -> Response:
    """Delete one of the signed-in learner's memory notes: the tutor no longer uses it and the
    evidence log records the edit. Deleting it again changes nothing. 404 when it is not theirs.
    Needs the `X-Synapse-CSRF` header."""
    await memory.delete_note(principal.uow, note_id, now=_now())
    return Response(status_code=204)


@router.delete(
    "/memory/concepts/{concept_id}/notes",
    openapi_extra=effects("write") | csrf_header(),
)
async def delete_memory_notes(
    concept_id: UUID, principal: CurrentSession, ip: ClientIpHash
) -> NotesDeleted:
    """Delete every memory note of the signed-in learner on one concept, as one edit (written to
    their access log). Returns how many were deleted (0 when there were none, and then nothing
    is written). Needs the `X-Synapse-CSRF` header."""
    deleted = await memory.delete_notes(principal.uow, concept_id, now=_now(), ip_hash=ip)
    return NotesDeleted(deleted=deleted)
