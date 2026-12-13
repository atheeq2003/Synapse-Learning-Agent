"""Service functions of the audit module. The caller owns the transaction.

`record` is the only writer of `audit_events`. A row holds the time, event type, actor, result
and a keyed hash of the client IP: never an email, a raw IP, a user agent or any text.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.audit import repository
from synapse.audit.core import access_log, retention
from synapse.audit.core.events import Actor, EventType, Result
from synapse.platform.db import MaintDatabase, MaintUnitOfWork, SystemUnitOfWork, UnitOfWork
from synapse.platform.ids import new_id

# The event vocabulary is part of this module's public surface, so callers import it from here.
__all__ = [
    "Actor",
    "EventInfo",
    "EventPage",
    "EventType",
    "Result",
    "list_events",
    "purge_expired",
    "record",
]

tracer = trace.get_tracer("synapse.audit")
log = structlog.get_logger("synapse.audit")


async def record(
    uow: UnitOfWork | MaintUnitOfWork | SystemUnitOfWork,
    event_type: EventType,
    actor: Actor,
    result: Result,
    ip_hash: str | None,
    *,
    now: datetime,
) -> None:
    with tracer.start_as_current_span("audit.record"):
        await repository.insert_event(
            uow.session,
            event_id=new_id(),
            now=now,
            event_type=event_type,
            actor_user_id=actor.user_id,
            actor_kind=actor.kind,
            result=result,
            ip_hash=ip_hash,
        )


@dataclass(frozen=True, slots=True)
class EventInfo:
    """One audit entry as its owner sees it. Nothing else of the row leaves this module."""

    id: UUID
    occurred_at: datetime
    event_type: str
    result: str


@dataclass(frozen=True, slots=True)
class EventPage:
    items: list[EventInfo]
    next_cursor: str | None


async def list_events(uow: UnitOfWork, *, cursor: str | None, limit: int) -> EventPage:
    """The caller's own events, newest first, one page after `cursor`. Read only.

    A cursor this module did not make raises `ValueError`.
    """
    with tracer.start_as_current_span("audit.list_events"):
        after = None
        if cursor is not None:
            decoded = access_log.decode_cursor(cursor)
            if decoded is None:
                raise ValueError("not a cursor")
            after = (decoded.occurred_at, decoded.event_id)
        rows = await repository.list_events(
            uow.session, user_id=uow.scope.user_id, after=after, limit=limit + 1
        )
        page = rows[:limit]
        items = [
            EventInfo(id=event_id, occurred_at=occurred_at, event_type=kind, result=outcome)
            for event_id, occurred_at, kind, outcome in page
        ]
        next_cursor = None
        if len(rows) > limit:
            last_id, last_at, _, _ = page[-1]
            next_cursor = access_log.encode_cursor(access_log.Cursor(last_at, last_id))
        return EventPage(items=items, next_cursor=next_cursor)


async def purge_expired(maint: MaintDatabase, *, now: datetime) -> int:
    """Delete every entry older than the retention period. The nightly job's only deletion; it
    runs under the maintenance role and returns how many entries were deleted."""
    with tracer.start_as_current_span("audit.purge_expired"):
        async with maint.system_tx() as uow:
            deleted = await repository.purge_expired(uow.session, cutoff=retention.cutoff(now))
    log.info("audit_purged", deleted=deleted)
    return deleted
