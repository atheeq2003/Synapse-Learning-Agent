"""The relate finder: the first step of the relate planner. Read-only, and no LLM call.

For a concept about to be explained it gathers candidates (graph neighbours and embedding
neighbours), reads each one's state for the caller only through `learning.states_for`, and keeps
the ones the caller can build on. The rules are in `tutor.core.relate`; this module only reads.
"""

from datetime import datetime
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.graph import service as graph
from synapse.identity import service as identity
from synapse.learning import service as learning
from synapse.memory import service as memory
from synapse.platform.db import UnitOfWork
from synapse.tutor import config as relate_config
from synapse.tutor import repository
from synapse.tutor.core import relate as core

log = structlog.get_logger("synapse.tutor.relate")
tracer = trace.get_tracer("synapse.tutor")


async def find_anchor(uow: UnitOfWork, concept_id: UUID, *, now: datetime) -> core.Anchor | None:
    """The familiar concept the caller learned, to build the explanation of `concept_id` on, or
    None. None when the caller has fewer than the configured number of Learned concepts or no
    candidate passes the relevance threshold. NotFoundError when `concept_id` is not a concept.
    Only the caller's own rows are read."""
    with tracer.start_as_current_span("tutor.relate_find"):
        await identity.require_active(uow)
        config = relate_config.get()
        candidates, learned = await _gathered(uow, concept_id, now=now)
        anchor = core.choose(
            candidates,
            threshold=config.similarity_threshold,
            min_learned=config.min_learned,
            learned_count=learned,
        )
        log.info(
            "relate_found" if anchor is not None else "relate_none", candidates=len(candidates)
        )
        return anchor


async def offered(uow: UnitOfWork, concept_id: UUID, *, now: datetime) -> list[core.Candidate]:
    """Every candidate the caller can build on for `concept_id`, best first: the same rules as
    `find_anchor`, without choosing one. The relate planner lets a model pick among them. Empty
    while the caller has fewer than the configured number of Learned concepts."""
    with tracer.start_as_current_span("tutor.relate_offer"):
        await identity.require_active(uow)
        config = relate_config.get()
        candidates, learned = await _gathered(uow, concept_id, now=now)
        ranked = core.offer(
            candidates,
            threshold=config.similarity_threshold,
            min_learned=config.min_learned,
            learned_count=learned,
        )
        log.info("relate_offered", offered=len(ranked))
        return ranked


async def learned_count(uow: UnitOfWork, *, now: datetime) -> int:
    """How many concepts the caller has in the Learned state now."""
    known = await learning.activity(uow)
    states = await learning.states_for(uow, list(known), now=now) if known else {}
    return sum(1 for state in states.values() if state == "learned")


async def _gathered(
    uow: UnitOfWork, concept_id: UUID, *, now: datetime
) -> tuple[list[core.Candidate], int]:
    """The candidates of `concept_id` with the caller's state for each, and the caller's Learned
    count. No candidates are gathered while the Learned count is below the minimum."""
    session, user_id = uow.session, uow.scope.user_id
    config = relate_config.get()

    # An unknown concept is NotFoundError whatever the learner has; then the Learned count
    # comes next: below it, nothing else is read.
    target = await graph.resolve_existing_concept(session, concept_id)
    learned = await learned_count(uow, now=now)
    if learned < config.min_learned:
        log.info("relate_none", reason="too_few_learned")
        return [], learned

    neighbours = await graph.relate_neighbours(session, target, limit=config.embedding_neighbours)
    # A familiar concept the learner called not helpful on this concept is not offered again.
    dismissed = await memory.dismissed_anchors(uow, target)
    neighbours = [n for n in neighbours if n.concept_id not in dismissed]
    ids = [neighbour.concept_id for neighbour in neighbours]
    states = await learning.states_for(uow, ids, now=now) if ids else {}
    proven = await learning.proven_concepts(uow, ids)
    same = await graph.same_concepts(session, ids)

    # A reply stored under an id merged later belongs to the concept it was merged into.
    group = {cid: {survivor, *older} for cid, (survivor, older) in same.items()}
    everything = sorted({x for ids_of in group.values() for x in ids_of})
    first_reply: dict[UUID, tuple[int, UUID]] = {}
    for position, (thread_concept, message_id) in enumerate(
        await repository.anchor_replies(session, user_id, everything)
    ):
        first_reply.setdefault(thread_concept, (position, message_id))

    candidates = []
    for neighbour in neighbours:
        replies = [first_reply[x] for x in group[neighbour.concept_id] if x in first_reply]
        candidates.append(
            core.Candidate(
                concept_id=neighbour.concept_id,
                name=neighbour.name,
                similarity=neighbour.similarity,
                state=states.get(neighbour.concept_id, "unknown"),
                proven=neighbour.concept_id in proven,
                message_id=min(replies)[1] if replies else None,
            )
        )
    return candidates, learned
