"""Service functions of the graph module. The caller owns the transaction.

Shared concepts are written in short steps, none open while the model answers (AD-22): embed, a
read to find near neighbours, the `small`-role confirmations, then one write under the
graph-write lock that checks again what the read saw. `ConceptWriter` opens those transactions;
the plain functions below take the unit of work and never commit.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.graph import repository
from synapse.graph.core.aliases import resolve
from synapse.graph.core.cycles import would_close_cycle
from synapse.graph.core.dedup import MatchVerdict, candidates, clean_name, name_key
from synapse.graph.core.edges import EdgeType
from synapse.platform.db import ContentDatabase, ContentUnitOfWork
from synapse.platform.embedder import Embedder, concept_text
from synapse.platform.ids import new_id
from synapse.platform.llm.errors import LlmError
from synapse.platform.llm.gateway import LlmGateway

log = structlog.get_logger("synapse.graph")
tracer = trace.get_tracer("synapse.graph")

MATCH_PROMPT: Final = "concept_match@v1"
NEIGHBOUR_LIMIT: Final = 5

EdgeOutcome = Literal["added", "duplicate", "dropped_cycle", "dropped_self"]


@dataclass(frozen=True, slots=True)
class ConceptRef:
    """The concept a name resolved to. `how` says whether it was new, known or merged."""

    id: UUID
    how: Literal["created", "existing", "merged"]


async def resolve_concept(session: AsyncSession, concept_id: UUID) -> UUID:
    """Follow aliases to the surviving concept id. Every read of a stored id goes through this."""
    return resolve(await repository.alias_chain(session, concept_id), concept_id)


async def add_edge(
    uow: ContentUnitOfWork,
    *,
    src: UUID,
    dst: UUID,
    edge_type: EdgeType,
    now: datetime,
) -> EdgeOutcome:
    """Store one edge unless it is a self loop or a prerequisite that would close a loop.

    Takes the graph-write lock first, so two builds cannot each add half of a loop. Both ends are
    resolved through aliases. A dropped edge is logged by ids and type, never by name.
    """
    with tracer.start_as_current_span("graph.add_edge"):
        await uow.lock_graph()
        src = await resolve_concept(uow.session, src)
        dst = await resolve_concept(uow.session, dst)
        if src == dst:
            log.info(
                "edge_dropped", reason="self", edge_type=edge_type, src_id=str(src), dst_id=str(dst)
            )
            return "dropped_self"
        if edge_type == "prerequisite_of":
            reachable = await repository.reachable_prerequisites(uow.session, dst)
            if would_close_cycle(reachable, (src, dst)):
                log.info(
                    "edge_dropped",
                    reason="cycle",
                    edge_type=edge_type,
                    src_id=str(src),
                    dst_id=str(dst),
                )
                return "dropped_cycle"
        written = await repository.insert_edge(
            uow.session, edge_id=new_id(), src=src, dst=dst, edge_type=edge_type, now=now
        )
        return "added" if written else "duplicate"


class ConceptWriter:
    """Finds or creates shared concepts, merging names that mean the same idea."""

    def __init__(
        self,
        content_db: ContentDatabase,
        embedder: Embedder,
        gateway: LlmGateway,
        clock: Callable[[], datetime],
    ) -> None:
        self._content_db = content_db
        self._embedder = embedder
        self._gateway = gateway
        self._clock = clock

    async def ensure_concept(
        self,
        name: str,
        description: str = "",
        *,
        prompt_id: str | None = None,
        model: str | None = None,
    ) -> ConceptRef:
        """The concept for `name`: a known one, an existing one it duplicates, or a new one."""
        name = clean_name(name)
        key = name_key(name)
        if not key:
            raise ValueError("a concept needs a name")
        with tracer.start_as_current_span("graph.ensure_concept"):
            known = await self._known(key)
            if known is not None:
                return ConceptRef(known, "existing")
            (vector,) = await self._embedder.embed([concept_text(name, description)])
            matched = await self._confirmed_match(name, description, vector)
            return await self._write(name, key, description, vector, matched, prompt_id, model)

    async def _known(self, key: str) -> UUID | None:
        async with self._content_db.content_tx() as uow:
            found = await repository.find_id_by_key(uow.session, key)
            return None if found is None else await resolve_concept(uow.session, found)

    async def _confirmed_match(
        self, name: str, description: str, vector: list[float]
    ) -> UUID | None:
        async with self._content_db.content_tx() as uow:
            near = await repository.nearest(uow.session, vector, NEIGHBOUR_LIMIT)
        for candidate in candidates(near):
            try:
                verdict = await self._gateway.structured(
                    MatchVerdict,
                    MATCH_PROMPT,
                    {
                        "new_concept": concept_text(name, description),
                        "existing_concept": concept_text(candidate.name, candidate.description),
                    },
                    shared=True,
                )
            except LlmError as error:
                # Doubt never merges; ask the next candidate. Only the class name is logged:
                # gateway errors carry no text anyway.
                log.warning(
                    "concept_match_failed",
                    error=type(error).__name__,
                    candidate_id=str(candidate.concept_id),
                )
                continue
            if verdict.value.same_idea:
                return candidate.concept_id
        return None

    async def _write(
        self,
        name: str,
        key: str,
        description: str,
        vector: list[float],
        matched: UUID | None,
        prompt_id: str | None,
        model: str | None,
    ) -> ConceptRef:
        now = self._clock()
        async with self._content_db.content_tx() as uow:
            await uow.lock_graph()
            # Another writer may have added this name while the model was answering.
            found = await repository.find_id_by_key(uow.session, key)
            if found is not None:
                return ConceptRef(await resolve_concept(uow.session, found), "existing")
            if matched is not None:
                target = await resolve_concept(uow.session, matched)
                if await repository.concept_exists(uow.session, target):
                    alias_id = new_id()
                    await repository.insert_alias(
                        uow.session, old_id=alias_id, new_id=target, alias_name=key, now=now
                    )
                    log.info("concept_merged", concept_id=str(target), alias_id=str(alias_id))
                    return ConceptRef(target, "merged")
            concept_id = new_id()
            await repository.insert_concept(
                uow.session,
                concept_id=concept_id,
                name=name,
                description=description,
                vector=vector,
                prompt_id=prompt_id,
                model=model,
                now=now,
            )
            log.info("concept_created", concept_id=str(concept_id))
            return ConceptRef(concept_id, "created")
