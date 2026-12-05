"""Service functions of the audit module. The caller owns the transaction.

`record` is the only writer of `audit_events`. A row holds the time, event type, actor, result
and a keyed hash of the client IP: never an email, a raw IP, a user agent or any text.
"""

from datetime import datetime

from opentelemetry import trace

from synapse.audit import repository
from synapse.audit.core.events import Actor, EventType, Result
from synapse.platform.db import MaintUnitOfWork, UnitOfWork
from synapse.platform.ids import new_id

# The event vocabulary is part of this module's public surface, so callers import it from here.
__all__ = ["Actor", "EventType", "Result", "record"]

tracer = trace.get_tracer("synapse.audit")


async def record(
    uow: UnitOfWork | MaintUnitOfWork,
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
