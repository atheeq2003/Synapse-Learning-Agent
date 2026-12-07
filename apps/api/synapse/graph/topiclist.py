"""The Topics list: every topic the learner started, with its concepts counted by state.

States come from `learning.states_for` and the counts from pure `core.progress`; nothing here
asks a model. The caller owns the transaction.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.graph import topics
from synapse.graph.core.progress import StateCounts, count_states
from synapse.graph.service import concept_names, maps_of, resolve_many
from synapse.learning import service as learning
from synapse.platform.db import UnitOfWork

MAX_TOPICS: Final = 100

tracer = trace.get_tracer("synapse.graph")
log = structlog.get_logger("synapse.graph")


@dataclass(frozen=True, slots=True)
class TopicProgress:
    topic_id: UUID
    concept_id: UUID
    name: str
    created_at: datetime
    map_ready: bool  # False while the base map is not stored: the counts are then all zero
    counts: StateCounts


async def topic_progress(
    uow: UnitOfWork, *, now: datetime, limit: int | None = None
) -> list[TopicProgress]:
    """The signed-in learner's topics, newest first, one per concept (the newest topic wins when
    they typed the same one twice). Topics still waiting for a meaning have no map and are not
    listed."""
    with tracer.start_as_current_span("graph.topic_list"):
        found = await _topic_progress(uow, now=now, limit=MAX_TOPICS if limit is None else limit)
    log.info("topic_list_built", topics=len(found), ready=sum(t.map_ready for t in found))
    return found


async def _topic_progress(uow: UnitOfWork, *, now: datetime, limit: int) -> list[TopicProgress]:
    session = uow.session
    rows = await topics.resolved_newest_first(session, uow.scope.user_id, limit)
    survivors = await resolve_many(session, [r.concept_id for r in rows])
    seen: set[UUID] = set()
    chosen: list[tuple[topics.ResolvedTopic, UUID]] = []
    for row in rows:
        survivor = survivors[row.concept_id]
        if survivor not in seen:
            seen.add(survivor)
            chosen.append((row, survivor))
    concepts = await maps_of(session, [survivor for _, survivor in chosen])
    states = await learning.states_for(uow, {i for ids in concepts.values() for i in ids}, now=now)
    names = await concept_names(session, [survivor for _, survivor in chosen])
    return [
        TopicProgress(
            topic_id=row.id,
            concept_id=survivor,
            name=names.get(survivor, ""),
            created_at=row.created_at,
            map_ready=survivor in concepts,
            counts=count_states(states[i] for i in concepts.get(survivor, [])),
        )
        for row, survivor in chosen
    ]
