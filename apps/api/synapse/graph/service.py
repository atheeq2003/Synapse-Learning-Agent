"""Service functions of the graph module. The caller owns the transaction.

Shared concepts are written in short steps, none open while the model answers: embed, a
read to find near neighbours, the `small`-role confirmations, then one write under the
graph-write lock that checks again what the read saw. `ConceptWriter` opens those transactions;
the plain functions below take the unit of work and never commit.
"""

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.budget import service as budget
from synapse.budget.service import BreakerOpenError, BudgetConfig
from synapse.errors import NotFoundError
from synapse.graph import builds, repository, topics
from synapse.graph.core import calibration
from synapse.graph.core.aliases import resolve
from synapse.graph.core.cycles import would_close_cycle
from synapse.graph.core.dedup import MatchVerdict, Neighbour, candidates, clean_name, name_key
from synapse.graph.core.edges import RELATE_EDGE_TYPES, EdgeType
from synapse.graph.core.merge import plan_merge, rebuild_candidates
from synapse.graph.core.personal_map import (
    BaseMap,
    BaseNode,
    Calibration,
    PrivateExtensions,
    State,
    personal_map,
)
from synapse.graph.core.policy import (
    POLICY_VERSION,
    PolicyVerdict,
    hits_denylist,
    normalise_text,
    refused,
)
from synapse.graph.core.probe import pick_probe_concepts as pick_probe_concepts
from synapse.graph.core.senses import Sense, TopicSenses
from synapse.graph.errors import (
    InvalidCalibrationError,
    InvalidSenseError,
    MapBuildBusyError,
    TopicAlreadyResolvedError,
    TopicNotResolvedError,
    TopicRefusedError,
    TopicUnavailableError,
)
from synapse.identity import service as identity
from synapse.platform.db import (
    ContentDatabase,
    ContentUnitOfWork,
    SystemUnitOfWork,
    UnitOfWork,
)
from synapse.platform.embedder import EMBEDDING_DIM, Embedder, concept_text
from synapse.platform.ids import new_id
from synapse.platform.llm.errors import LlmError
from synapse.platform.llm.gateway import LlmGateway, Structured
from synapse.platform.telemetry.metrics import record_topic_resolve

log = structlog.get_logger("synapse.graph")
tracer = trace.get_tracer("synapse.graph")

MATCH_PROMPT: Final = "concept_match@v1"
POLICY_PROMPT: Final = "topic_policy@v1"
NORMALISE_PROMPT: Final = "topic_normalise@v1"
NEIGHBOUR_LIMIT: Final = 5
# A new build is `running` from the start. This lease covers the wait in the queue; the worker
# that takes the build replaces it with its own, shorter and renewed one.
QUEUE_GRACE: Final = timedelta(minutes=2)

EdgeOutcome = Literal["added", "duplicate", "dropped_cycle", "dropped_self"]


@dataclass(frozen=True, slots=True)
class ConceptRef:
    """The concept a name resolved to. `how` says whether it was new, known or merged."""

    id: UUID
    how: Literal["created", "existing", "merged"]


async def resolve_concept(session: AsyncSession, concept_id: UUID) -> UUID:
    """Follow aliases to the surviving concept id. Every read of a stored id goes through this."""
    return resolve(await repository.alias_chain(session, concept_id), concept_id)


async def resolve_existing_concept(session: AsyncSession, concept_id: UUID) -> UUID:
    """The surviving concept id for `concept_id`, or NotFoundError when no such concept exists."""
    survivor = await resolve_concept(session, concept_id)
    if not await repository.concept_exists(session, survivor):
        raise NotFoundError
    return survivor


async def resolve_many(session: AsyncSession, concept_ids: Sequence[UUID]) -> dict[UUID, UUID]:
    """Each id mapped to the concept it resolves to, in one read. Every id is in the result."""
    ids = list(dict.fromkeys(concept_ids))
    if not ids:
        return {}
    chain = await repository.alias_chains(session, ids)
    return {concept_id: resolve(chain, concept_id) for concept_id in ids}


async def same_concepts(
    session: AsyncSession, concept_ids: Sequence[UUID]
) -> dict[UUID, tuple[UUID, frozenset[UUID]]]:
    """Each id mapped to `(surviving id, older ids merged into it)`, in two reads. Stored rows can
    sit under an id that was merged later, so a reader of stored rows asks for all of them."""
    resolved = await resolve_many(session, concept_ids)
    survivors = list(dict.fromkeys(resolved.values()))
    older: dict[UUID, set[UUID]] = {survivor: set() for survivor in survivors}
    if survivors:
        for old_id, target_id in await repository.alias_sources(session, survivors):
            older[target_id].add(old_id)
    return {
        concept_id: (survivor, frozenset(older[survivor]))
        for concept_id, survivor in resolved.items()
    }


async def relate_neighbours(
    session: AsyncSession, concept_id: UUID, *, limit: int
) -> list[Neighbour]:
    """The candidates for relating `concept_id` to a familiar concept: its `similar_to`,
    `generalizes` and `contrasts_with` neighbours and its `limit` nearest by embedding, each with
    its cosine similarity. Shared concepts only; nothing here is per learner."""
    return await repository.relate_neighbours(
        session, concept_id, edge_types=RELATE_EDGE_TYPES, limit=limit
    )


async def concept_names(session: AsyncSession, concept_ids: Sequence[UUID]) -> dict[UUID, str]:
    """The names of concepts that are already resolved ids, in one read. A missing one is left
    out."""
    ids = list(dict.fromkeys(concept_ids))
    return await repository.concept_names(session, ids) if ids else {}


async def concept_words(session: AsyncSession, concept_id: UUID) -> tuple[str, str] | None:
    """The name and description of the concept an id resolves to (None when it is gone)."""
    return await repository.concept_text(session, await resolve_concept(session, concept_id))


async def map_concept_ids(session: AsyncSession, base_map_id: UUID) -> list[UUID]:
    """The concepts on a stored base map, in map order, resolved through aliases."""
    nodes = await builds.snapshot_nodes(session, base_map_id)
    resolved = [await resolve_concept(session, node.id) for node in nodes]
    return list(dict.fromkeys(resolved))


async def maps_of(session: AsyncSession, concept_ids: list[UUID]) -> dict[UUID, list[UUID]]:
    """Each topic concept's stored map as surviving concept ids, each once. A concept without a
    stored map is left out."""
    base_maps = await builds.find_base_maps(session, concept_ids)
    on_map = await builds.map_concept_ids(session, list(set(base_maps.values())))
    held = {concept_id: on_map[map_id] for concept_id, map_id in base_maps.items()}
    resolved = await resolve_many(session, [i for ids in held.values() for i in ids])
    return {
        concept_id: list(dict.fromkeys(resolved[i] for i in ids))
        for concept_id, ids in held.items()
    }


@dataclass(frozen=True, slots=True)
class TopicRef:
    topic_id: UUID
    name: str
    concept_id: UUID  # the topic's own concept: the root of its map


# The topics read for "which topics hold this concept": the newest this many of the learner's.
TOPICS_SCANNED: Final = 100


async def topics_holding(
    uow: UnitOfWork, concept_ids: Sequence[UUID]
) -> dict[UUID, list[TopicRef]]:
    """For each (surviving) concept id, the signed-in learner's topics whose stored map holds it,
    newest topic first. A concept on no map of theirs maps to an empty list."""
    wanted = list(dict.fromkeys(concept_ids))
    result: dict[UUID, list[TopicRef]] = {concept_id: [] for concept_id in wanted}
    if not wanted:
        return result
    session = uow.session
    rows = await topics.resolved_newest_first(session, uow.scope.user_id, TOPICS_SCANNED)
    survivors = await resolve_many(session, [r.concept_id for r in rows])
    chosen: dict[UUID, UUID] = {}  # surviving topic concept -> topic id (newest wins)
    for row in rows:
        chosen.setdefault(survivors[row.concept_id], row.id)
    maps = await maps_of(session, list(chosen))
    names = await concept_names(session, list(chosen))
    for topic_concept, topic_id in chosen.items():
        on_map = set(maps.get(topic_concept, ()))
        for concept_id in wanted:
            if concept_id in on_map:
                result[concept_id].append(
                    TopicRef(topic_id, names.get(topic_concept, ""), topic_concept)
                )
    return result


async def calibration_for(uow: UnitOfWork, concept_id: UUID) -> dict[str, str] | None:
    """The signed-in user's calibration answers (option ids) for the topic that holds this
    concept; None when they skipped it or have no such topic."""
    return await topics.calibration_for_concept(
        uow.session, uow.scope.user_id, await resolve_concept(uow.session, concept_id)
    )


@dataclass(frozen=True, slots=True)
class TopicMap:
    """A learner's topic with its stored base map: what the probe needs to build the path."""

    topic_id: UUID
    root_id: UUID
    nodes: list[builds.SnapshotNode]
    edges: list[tuple[UUID, UUID]]  # (prerequisite, concept that needs it)
    shown_depth: int | None


async def topic_map(session: AsyncSession, topic_id: UUID, user_id: UUID) -> TopicMap | None:
    """The caller's topic and its stored base map; None while the map is not stored. Raises
    `NotFoundError` for a topic that is not theirs and `TopicNotResolvedError` for one still
    waiting for a meaning."""
    topic = await topics.get(session, topic_id, user_id)
    if topic is None:
        raise NotFoundError
    if topic.concept_id is None:
        raise TopicNotResolvedError
    concept_id = await resolve_concept(session, topic.concept_id)
    base_map_id = await builds.find_base_map(session, concept_id)
    if base_map_id is None:
        return None
    root_id = await builds.base_map_root(session, base_map_id)
    if root_id is None:
        return None
    nodes = await builds.snapshot_nodes(session, base_map_id)
    by_name = {n.name: n.id for n in nodes}
    edges = [
        (by_name[a], by_name[b])
        for a, b in await builds.snapshot_edges(session, base_map_id)
        if a in by_name and b in by_name
    ]
    return TopicMap(topic_id, root_id, nodes, edges, topic.shown_depth)


async def topic_maps(
    session: AsyncSession, topic_ids: Sequence[UUID], user_id: UUID
) -> dict[UUID, TopicMap]:
    """`topic_map` for many of the caller's topics in a fixed number of reads. A topic that is not
    theirs, still waiting for a meaning, or has no stored map is left out."""
    rows = await topics.get_many(session, list(dict.fromkeys(topic_ids)), user_id)
    resolvable = [row for row in rows if row.concept_id is not None]
    survivors = await resolve_many(
        session, [row.concept_id for row in resolvable if row.concept_id]
    )
    base_maps = await builds.find_base_maps(session, list(set(survivors.values())))
    map_of = {
        row.id: base_maps[survivors[row.concept_id]]
        for row in resolvable
        if row.concept_id is not None and survivors[row.concept_id] in base_maps
    }
    if not map_of:
        return {}
    map_ids = list(dict.fromkeys(map_of.values()))
    nodes = await builds.snapshot_nodes_of(session, map_ids)
    edges = await builds.snapshot_edges_of(session, map_ids)
    result: dict[UUID, TopicMap] = {}
    for row in resolvable:
        map_id = map_of.get(row.id)
        if map_id is None or row.concept_id is None:
            continue
        held = nodes[map_id]
        by_name = {n.name: n.id for n in held}
        pairs = [
            (by_name[a], by_name[b]) for a, b in edges[map_id] if a in by_name and b in by_name
        ]
        root_id = survivors[row.concept_id]
        result[row.id] = TopicMap(row.id, root_id, held, pairs, row.shown_depth)
    return result


PLANNING_TOPICS: Final = 100


@dataclass(frozen=True, slots=True)
class LearnerMap:
    """The concepts on a learner's stored maps, with their names and direct prerequisites among
    them (read only, for the planner's checks)."""

    names: Mapping[UUID, str]
    prerequisites: Mapping[UUID, frozenset[UUID]]


async def learner_map(uow: UnitOfWork) -> LearnerMap:
    """Every concept on the caller's stored maps. A topic still being built has no map yet and adds
    nothing. Reads only; nothing is written."""
    session = uow.session
    user_id = uow.scope.user_id
    rows = await topics.resolved_newest_first(session, user_id, PLANNING_TOPICS)
    maps = await topic_maps(session, [row.id for row in rows], user_id)
    names: dict[UUID, str] = {}
    prerequisites: dict[UUID, set[UUID]] = {}
    for topic_map in maps.values():
        for node in topic_map.nodes:
            names.setdefault(node.id, node.name)
        for prerequisite, needs in topic_map.edges:
            prerequisites.setdefault(needs, set()).add(prerequisite)
    return LearnerMap(
        names=names,
        prerequisites={concept: frozenset(found) for concept, found in prerequisites.items()},
    )


@dataclass(frozen=True, slots=True)
class LearningPath:
    order: list[UUID]  # what is left to study, prerequisites first
    shown_depth: int


def learning_path(
    topic_map: TopicMap, states: Mapping[UUID, State], *, max_depth: int, now: datetime
) -> LearningPath:
    """The learner's path over a stored map (pure `personal_map`; `states` come from learning)."""
    depth = (
        topic_map.shown_depth
        if topic_map.shown_depth is not None
        else calibration.default_depth(max_depth)
    )
    view = personal_map(
        BaseMap(
            topic_map.root_id,
            [BaseNode(n.id, n.depth, n.position) for n in topic_map.nodes],
            topic_map.edges,
        ),
        PrivateExtensions(),
        states,
        Calibration(depth),
        now,
    )
    return LearningPath(list(view.path), depth)


async def prerequisites_of(session: AsyncSession, concept_id: UUID) -> dict[UUID, set[UUID]]:
    """The prerequisite edges behind a concept, as `concept -> its direct prerequisites`."""
    return await repository.prerequisites_of(session, await resolve_concept(session, concept_id))


def _like_pattern(query: str) -> str:
    """The query as a case-insensitive LIKE pattern that matches it anywhere in a name."""
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


async def search_concepts(
    session: AsyncSession, query: str, *, limit: int
) -> list[tuple[UUID, str]]:
    """Shared concepts whose name contains `query` (any case), as `(surviving id, name)`, by name,
    each concept once. Read only; nothing here is per learner."""
    found = await repository.search_concepts(session, _like_pattern(query), limit)
    survivors = await resolve_many(session, [concept_id for concept_id, _ in found])
    ordered = list(dict.fromkeys(survivors[concept_id] for concept_id, _ in found))
    names = await concept_names(session, ordered)
    return [(concept_id, names[concept_id]) for concept_id in ordered if concept_id in names]


@dataclass(frozen=True, slots=True)
class DirectEdges:
    """The concepts one prerequisite edge away from a concept, as surviving ids."""

    prerequisites: list[UUID]
    dependents: list[UUID]


async def direct_edges_of(session: AsyncSession, concept_id: UUID) -> DirectEdges:
    """The direct prerequisites and the direct dependents of a concept. NotFoundError when the
    concept is not there. Read only."""
    survivor = await resolve_existing_concept(session, concept_id)
    rows = await repository.direct_edges(session, survivor)
    resolved = await resolve_many(session, [end for edge in rows for end in edge])
    prerequisites = [resolved[a] for a, b in rows if resolved[b] == survivor]
    dependents = [resolved[b] for a, b in rows if resolved[a] == survivor]
    return DirectEdges(
        prerequisites=list(dict.fromkeys(prerequisites)),
        dependents=list(dict.fromkeys(dependents)),
    )


async def would_close_prerequisite_cycle(session: AsyncSession, source: UUID, target: UUID) -> bool:
    """True when making `source` a prerequisite of `target` would close a loop in the shared
    graph. NotFoundError when either concept is not there. Read only; the rule is pure."""
    source = await resolve_existing_concept(session, source)
    target = await resolve_existing_concept(session, target)
    needs: dict[UUID, list[UUID]] = {}
    for prerequisite, dependent in await prerequisite_edges(session):
        needs.setdefault(prerequisite, []).append(dependent)
    return would_close_cycle(needs, (source, target))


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


@dataclass(frozen=True, slots=True)
class TopicResolution:
    """Where a typed topic stands: resolved to a concept, or waiting for the user's choice."""

    topic_id: UUID
    concept_id: UUID | None
    name: str | None
    senses: list[Sense]


async def resolve_topic(
    uow: UnitOfWork,
    *,
    text: str,
    gateway: LlmGateway,
    concepts: ConceptWriter,
    now: datetime,
) -> TopicResolution:
    """Check the policy, name the topic's meanings, and resolve it unless the user must choose.

    Refused topics leave no row and no log of their text. The policy check and the naming step
    fail closed: if either cannot run, the topic is not resolved. Calls to the model are charged
    to the user; the concept itself is shared content. No row is written before every model
    call has answered.
    """
    started = time.perf_counter()
    user_id = uow.scope.user_id
    with tracer.start_as_current_span("graph.resolve_topic"):
        await identity.require_active(uow)
        text = normalise_text(text)
        await _check_policy(text, gateway, user_id)
        answer = await _name_senses(text, gateway, user_id)
        found = answer.value
        topic_id = new_id()
        prompt_id, model = answer.result.prompt_id, answer.result.model
        if found.ambiguous:
            await topics.insert(
                uow.session,
                topic_id=topic_id,
                user_id=user_id,
                raw_text=text,
                concept_id=None,
                senses=[s.model_dump() for s in found.senses],
                policy_version=POLICY_VERSION,
                prompt_id=prompt_id,
                model=model,
                now=now,
            )
            log.info("topic_needs_sense", topic_id=str(topic_id), senses=len(found.senses))
            result = TopicResolution(topic_id, None, None, list(found.senses))
        else:
            (sense,) = found.senses
            ref = await concepts.ensure_concept(
                sense.name, sense.description, prompt_id=prompt_id, model=model
            )
            await topics.insert(
                uow.session,
                topic_id=topic_id,
                user_id=user_id,
                raw_text=text,
                concept_id=ref.id,
                senses=None,
                policy_version=POLICY_VERSION,
                prompt_id=prompt_id,
                model=model,
                now=now,
            )
            log.info("topic_resolved", topic_id=str(topic_id), concept_id=str(ref.id), how=ref.how)
            result = TopicResolution(topic_id, ref.id, sense.name, [])
    record_topic_resolve(time.perf_counter() - started)
    return result


async def choose_sense(
    uow: UnitOfWork,
    *,
    topic_id: UUID,
    index: int,
    concepts: ConceptWriter,
) -> TopicResolution:
    """Resolve a waiting topic to the sense the user picked (`index` into the offered list)."""
    started = time.perf_counter()
    user_id = uow.scope.user_id
    with tracer.start_as_current_span("graph.choose_sense"):
        row = await topics.get(uow.session, topic_id, user_id)
        if row is None:
            raise NotFoundError
        if row.status != "needs_sense" or row.senses is None:
            raise TopicAlreadyResolvedError
        if not 0 <= index < len(row.senses):
            raise InvalidSenseError
        sense = Sense.model_validate(row.senses[index])
        ref = await concepts.ensure_concept(
            sense.name, sense.description, prompt_id=row.prompt_id, model=row.model
        )
        if not await topics.resolve(uow.session, topic_id, user_id, ref.id):
            raise TopicAlreadyResolvedError
        log.info("topic_resolved", topic_id=str(topic_id), concept_id=str(ref.id), how=ref.how)
    record_topic_resolve(time.perf_counter() - started)
    return TopicResolution(topic_id, ref.id, sense.name, [])


async def topic_for_retry(uow: UnitOfWork, *, topic_id: UUID) -> TopicResolution:
    """The caller's resolved topic, so its map can be asked for again (404 if not theirs)."""
    row = await topics.get(uow.session, topic_id, uow.scope.user_id)
    if row is None:
        raise NotFoundError
    if row.status != "resolved" or row.concept_id is None:
        raise TopicNotResolvedError
    return TopicResolution(topic_id, row.concept_id, None, [])


async def save_calibration(
    uow: UnitOfWork, *, topic_id: UUID, answers: dict[str, str], max_depth: int
) -> int:
    """Store the learner's calibration answers (none: skipped) and return the depth to show.

    The depth comes from `graph.core.calibration`; the base map is not touched. Saving again
    replaces the earlier answers.
    """
    user_id = uow.scope.user_id
    with tracer.start_as_current_span("graph.save_calibration"):
        row = await topics.get(uow.session, topic_id, user_id)
        if row is None:
            raise NotFoundError
        if row.status != "resolved":
            raise TopicNotResolvedError
        try:
            depth = calibration.shown_depth(answers, max_depth=max_depth)
        except calibration.InvalidAnswersError:
            raise InvalidCalibrationError from None
        await topics.calibrate(uow.session, topic_id, user_id, answers, depth)
        log.info("topic_calibrated", topic_id=str(topic_id), skipped=not answers, depth=depth)
    return depth


async def _check_policy(text: str, gateway: LlmGateway, user_id: UUID | None) -> None:
    """Refuse a denylisted or classified-out topic. A call without a learner is shared content."""
    if hits_denylist(text):
        log.info("topic_refused", reason="denylist", policy_version=POLICY_VERSION)
        raise TopicRefusedError
    try:
        verdict = await gateway.structured(
            PolicyVerdict,
            POLICY_PROMPT,
            {"topic": text},
            user_id=user_id,
            shared=user_id is None,
        )
    except LlmError as error:
        log.warning("topic_policy_failed", error=type(error).__name__)
        raise TopicUnavailableError from None
    if refused(verdict.value):
        log.info(
            "topic_refused",
            reason="classifier",
            category=verdict.value.category,
            policy_version=POLICY_VERSION,
        )
        raise TopicRefusedError


async def _name_senses(text: str, gateway: LlmGateway, user_id: UUID) -> Structured[TopicSenses]:
    try:
        return await gateway.structured(
            TopicSenses, NORMALISE_PROMPT, {"topic": text}, user_id=user_id
        )
    except LlmError as error:
        log.warning("topic_normalise_failed", error=type(error).__name__)
        raise TopicUnavailableError from None


async def topic_policy_verdict(
    text: str, gateway: LlmGateway
) -> Literal["ok", "refused", "unavailable"]:
    """The topic policy for a topic an agent wants a map of. The model call is shared content.
    Returns a verdict, never the text or the reason, so a caller cannot log the topic."""
    try:
        await _check_policy(normalise_text(text), gateway, None)
    except TopicRefusedError:
        return "refused"
    except TopicUnavailableError:
        return "unavailable"
    return "ok"


@dataclass(frozen=True, slots=True)
class WrittenMap:
    """A base map as written: its id, its root, its node count, the prerequisite links added,
    the indexes of links dropped as loops, and how many were dropped as self links."""

    base_map_id: UUID
    root_concept_id: UUID
    nodes: int
    edges: int
    cycle_drops: tuple[int, ...]
    self_drops: int


async def write_base_map(
    uow: ContentUnitOfWork,
    *,
    root_id: UUID,
    nodes: Sequence[tuple[UUID, int]],
    edges: Sequence[tuple[UUID, UUID]],
    prompt_id: str,
    model: str,
    now: datetime,
) -> WrittenMap:
    """Store one base map: its row, its nodes (a concept once, at its first position) and its
    prerequisite edges (a link that would close a loop is dropped and listed by index).

    The one write both the map build worker and the map agent use. The caller holds the transaction
    and the graph-write lock, and checks any lease or proposal first; this function never commits.
    """
    base_map_id = new_id()
    await builds.insert_base_map(
        uow.session,
        base_map_id=base_map_id,
        root=root_id,
        prompt_id=prompt_id,
        model=model,
        policy_version=POLICY_VERSION,
        now=now,
    )
    stored: set[UUID] = set()
    for concept_id, depth in nodes:
        if concept_id in stored:  # two names resolved to one concept
            continue
        await builds.insert_node(
            uow.session,
            base_map_id=base_map_id,
            concept_id=concept_id,
            depth=depth,
            position=len(stored),
        )
        stored.add(concept_id)
    added = self_drops = 0
    cycle_drops: list[int] = []
    for index, (src, dst) in enumerate(edges):
        outcome = await add_edge(uow, src=src, dst=dst, edge_type="prerequisite_of", now=now)
        if outcome == "dropped_cycle":
            cycle_drops.append(index)
        elif outcome == "dropped_self":
            self_drops += 1
        elif outcome == "added":
            added += 1
    return WrittenMap(
        base_map_id=base_map_id,
        root_concept_id=root_id,
        nodes=len(stored),
        edges=added,
        cycle_drops=tuple(cycle_drops),
        self_drops=self_drops,
    )


@dataclass(frozen=True, slots=True)
class StoredProposal:
    """What storing a checked proposal did: the written map, or the one reason it was not stored.
    `stored` means another run stored this topic's map first, so the stored one stands."""

    written: WrittenMap | None
    refused: Literal["duplicate", "cycle", "stored"] | None


class _WriteRefusedError(Exception):
    """Raised inside the write transaction to roll it back: nothing of the proposal is kept."""

    def __init__(self, reason: Literal["duplicate", "cycle", "stored"]) -> None:
        super().__init__(reason)
        self.reason = reason


async def store_proposed_map(
    *,
    content_db: ContentDatabase,
    concepts: ConceptWriter,
    root_name: str,
    nodes: Sequence[tuple[str, str, int]],
    links: Sequence[tuple[int, int]],
    prompt_id: str,
    model: str,
    clock: Callable[[], datetime],
) -> StoredProposal:
    """Store a proposal the agent checked. `nodes` is (name, description, depth) with the topic
    first, and `links` are (prerequisite, dependent) indexes into it. Each concept is found or made
    through `concepts` (shared content); the map is written in one transaction under the graph-write
    lock. Two names that resolve to one concept, or a link found to close a loop when written, roll
    the whole write back and report the reason.
    """
    if not nodes or nodes[0][0] != root_name:
        raise ValueError("the topic must be the first node of a proposal")
    refs = [
        await concepts.ensure_concept(name, description, prompt_id=prompt_id, model=model)
        for name, description, _ in nodes
    ]
    now = clock()
    try:
        async with content_db.content_tx() as uow:
            await uow.lock_graph()
            resolved = [await resolve_concept(uow.session, ref.id) for ref in refs]
            # Under the lock: a concurrent run may have stored this topic's map after the check.
            if await builds.find_base_map(uow.session, resolved[0]) is not None:
                raise _WriteRefusedError("stored")
            if len(set(resolved)) != len(resolved):
                raise _WriteRefusedError("duplicate")
            written = await write_base_map(
                uow,
                root_id=resolved[0],
                nodes=[(resolved[i], depth) for i, (_, _, depth) in enumerate(nodes)],
                edges=[(resolved[p], resolved[d]) for p, d in links],
                prompt_id=prompt_id,
                model=model,
                now=now,
            )
            if written.cycle_drops or written.self_drops:
                raise _WriteRefusedError("cycle")
    except _WriteRefusedError as rejected:
        log.info("proposed_map_refused", reason=rejected.reason)
        return StoredProposal(None, rejected.reason)
    log.info("proposed_map_stored", base_map_id=str(written.base_map_id), nodes=written.nodes)
    return StoredProposal(written, None)


@dataclass(frozen=True, slots=True)
class CachedMap:
    """A topic's stored base map: its id and its concept names, in map order (capped)."""

    base_map_id: UUID
    concept_names: tuple[str, ...]


CACHED_NAMES_SHOWN: Final = 60


async def cached_map_for(uow: UnitOfWork, topic: str) -> CachedMap | None:
    """The stored base map of the concept this topic name goes by, or None. Reads only."""
    found = await repository.find_id_by_key(uow.session, name_key(topic))
    if found is None:
        return None
    concept_id = await resolve_concept(uow.session, found)
    base_map_id = await builds.find_base_map(uow.session, concept_id)
    if base_map_id is None:
        return None
    ids = (await builds.map_concept_ids(uow.session, [base_map_id])).get(base_map_id, [])
    names = await concept_names(uow.session, ids[:CACHED_NAMES_SHOWN])
    return CachedMap(base_map_id, tuple(names[i] for i in ids[:CACHED_NAMES_SHOWN] if i in names))


@dataclass(frozen=True, slots=True)
class MapBuildRequest:
    """What asking for a topic's map led to. `started` is the only case that needs a message."""

    status: Literal["cached", "started", "attached"]
    build_id: UUID | None
    base_map_id: UUID | None


async def request_map_build(
    uow: UnitOfWork,
    *,
    concept_id: UUID,
    now: datetime,
    budget_config: BudgetConfig | None,
    traceparent: str | None,
    request_id: str | None,
) -> MapBuildRequest:
    """Ask for the base map of a topic's concept.

    A cached map costs nothing. A build already running is joined, free of charge. Only a build
    this call starts counts against the user's new-map allowance (`budget_config` is None when the
    instance runs no budgets). The caller sends the job message after its transaction commits.
    """
    with tracer.start_as_current_span("graph.request_map_build"):
        await identity.require_active(uow)
        concept_id = await resolve_concept(uow.session, concept_id)
        cached = await builds.find_base_map(uow.session, concept_id)
        if cached is not None:
            return MapBuildRequest("cached", None, cached)
        running = await builds.active_build(uow.session, concept_id)
        if running is not None:
            log.info("map_build_attached", build_id=str(running))
            return MapBuildRequest("attached", running, None)
        if budget_config is not None:
            status = await budget.breaker_status(uow, now=now, config=budget_config)
            if status.is_open:
                raise BreakerOpenError(status.resets_at)
        build_id = new_id()
        written = await builds.insert_build(
            uow.session,
            build_id=build_id,
            concept_id=concept_id,
            lease_until=now + QUEUE_GRACE,
            traceparent=traceparent,
            request_id=request_id,
            now=now,
        )
        if not written:
            # Someone started it between the read and the write.
            running = await builds.active_build(uow.session, concept_id)
            if running is None:
                raise MapBuildBusyError
            return MapBuildRequest("attached", running, None)
        if budget_config is not None:
            # Raises when today's allowance is used up; the caller's rollback drops the row too.
            await budget.claim_new_map(uow, now=now, config=budget_config)
        log.info("map_build_started", build_id=str(build_id))
        return MapBuildRequest("started", build_id, None)


async def prerequisite_edges(session: AsyncSession) -> list[tuple[UUID, UUID]]:
    """Every prerequisite edge in the shared graph, as `(prerequisite, concept that needs it)`.
    The learning module stores these per `graph_version` to replay evidence exactly."""
    return await repository.all_prerequisite_edges(session)


# Operator actions. Each runs in the caller's maintenance transaction (`synapse` commands); the
# caller writes the audit entry. The graph-write lock serialises them with every other graph write.


@dataclass(frozen=True, slots=True)
class MergeResult:
    survivor: UUID
    edges_moved: int
    edges_dropped: int


async def merge_concepts(
    uow: SystemUnitOfWork, *, old_id: UUID, target_id: UUID, now: datetime
) -> MergeResult:
    """Merge concept `old_id` into `target_id`. Writes an alias from the old name to the surviving
    concept, moves the old concept's edges to it (a prerequisite edge that would close a loop is
    dropped), and keeps the old row so every stored id still resolves through the alias. Evidence
    is never rewritten; the caller rescores the learners affected."""
    session = uow.session
    await ContentUnitOfWork(session=session).lock_graph()
    if old_id == target_id:
        raise ValueError("a concept cannot be merged into itself")
    old_text = await repository.concept_text(session, old_id)
    if old_text is None or not await repository.concept_exists(session, target_id):
        raise NotFoundError
    survivor = await resolve_concept(session, target_id)
    if survivor == old_id:
        raise ValueError("this merge would make a concept an alias of itself")
    if await resolve_concept(session, old_id) != old_id:
        raise ValueError("the old concept is already merged into another")
    key = name_key(old_text[0])
    if await repository.alias_name_taken(session, key):
        raise ValueError("another alias already uses this name")
    await repository.insert_alias(session, old_id=old_id, new_id=survivor, alias_name=key, now=now)
    plan = plan_merge(await repository.all_edges(session), old_id, survivor)
    for source, target, edge_type in plan.remove:
        await repository.delete_edge(session, src=source, dst=target, edge_type=edge_type)
    for source, target, edge_type in plan.add:
        await repository.insert_edge(
            session, edge_id=new_id(), src=source, dst=target, edge_type=edge_type, now=now
        )
    log.info(
        "concepts_merged",
        concept_id=str(survivor),
        edges_moved=len(plan.add),
        edges_dropped=len(plan.dropped),
    )
    return MergeResult(
        survivor=survivor, edges_moved=len(plan.add), edges_dropped=len(plan.dropped)
    )


@dataclass(frozen=True, slots=True)
class RebuildResult:
    maps_removed: int
    concepts_removed: int
    concepts_kept: int


async def rebuild_base_map(uow: SystemUnitOfWork, *, topic_id: UUID) -> RebuildResult:
    """Drop the cached base map of a topic so the next request builds it again.

    A map that a learner has extended is refused: the learner's extensions belong to that
    learner, and the maintenance role cannot see them (row-level security), so this command
    cannot remove them. Nothing is changed in that case. A concept on the map is removed (with
    its edges) only when no other base map uses it and nothing else refers to it: evidence, a
    learner's thread, an alias or a question keeps it, because the database refuses the delete
    and the savepoint puts its edges back. The topic itself is always kept. Nothing is generated
    here: the build runs when a learner next asks for the topic, under that learner's budget."""
    session = uow.session
    await ContentUnitOfWork(session=session).lock_graph()
    if not await repository.concept_exists(session, topic_id):
        raise NotFoundError
    map_ids = await repository.base_maps_of_topic(session, topic_id)
    if not map_ids:
        return RebuildResult(maps_removed=0, concepts_removed=0, concepts_kept=0)
    on_map = await repository.concepts_on_maps(session, map_ids)
    shared = await repository.concepts_on_other_maps(
        session, map_ids=map_ids, concept_ids=list(on_map)
    )
    candidates_to_remove = rebuild_candidates(on_map, shared, topic_id)
    await repository.clear_build_links(session, map_ids)
    try:
        async with session.begin_nested():
            await repository.delete_base_maps(session, map_ids)
    except IntegrityError as error:
        raise ValueError(
            "This topic's cached map has learner extensions, which this command cannot remove. "
            "Nothing was changed."
        ) from error
    removed = kept = 0
    for concept_id in sorted(candidates_to_remove, key=str):
        try:
            async with session.begin_nested():
                await repository.delete_edges_of(session, concept_id)
                await repository.delete_concept(session, concept_id)
        except IntegrityError:
            kept += 1
            continue
        removed += 1
    log.info("basemap_rebuilt", maps=len(map_ids), concepts_removed=removed, concepts_kept=kept)
    return RebuildResult(maps_removed=len(map_ids), concepts_removed=removed, concepts_kept=kept)


async def reembed_concepts(uow: SystemUnitOfWork, *, embedder: Embedder, now: datetime) -> int:
    """Embed every concept again with `embedder` and record the model. Returns the count.

    The vectors are a fixed size (the column is `vector(384)`), so an embedder of another size is
    refused before anything is written."""
    if embedder.dim != EMBEDDING_DIM:
        raise ValueError("the embedder's dimension does not match the concept column")
    session = uow.session
    await ContentUnitOfWork(session=session).lock_graph()
    rows = await repository.all_concept_texts(session)
    for start in range(0, len(rows), _REEMBED_BATCH):
        batch = rows[start : start + _REEMBED_BATCH]
        vectors = await embedder.embed([concept_text(name, text) for _, name, text in batch])
        for (concept_id, _, _), vector in zip(batch, vectors, strict=True):
            await repository.set_embedding(session, concept_id, vector)
    await repository.set_embedding_config(session, model=embedder.model, dim=embedder.dim, now=now)
    log.info("embeddings_reembedded", concepts=len(rows), model=embedder.model)
    return len(rows)


_REEMBED_BATCH: Final = 128


# The demo seed (`synapse seed-demo`). It writes the demo learner's maps into the shared graph,
# under the operator's transaction. The rows are ordinary graph rows: a concept the seed finds by
# name is used as it is, and a map is kept when the concept already has one.

DEMO_PROMPT_ID: Final = "demo-fixture"
DEMO_MODEL: Final = "fixture"


async def seed_concept(
    uow: ContentUnitOfWork,
    *,
    concept_id: UUID,
    name: str,
    description: str,
    vector: Sequence[float],
    now: datetime,
) -> UUID:
    """The shared concept for a demo name: the one that already goes by that name (its own or an
    alias), else a new concept with `concept_id`. Returns the surviving id. No model is called."""
    key = name_key(clean_name(name))
    if not key:
        raise ValueError("a concept needs a name")
    found = await repository.find_id_by_key(uow.session, key)
    if found is not None:
        return await resolve_concept(uow.session, found)
    await repository.insert_concept(
        uow.session,
        concept_id=concept_id,
        name=clean_name(name),
        description=description,
        vector=vector,
        prompt_id=None,
        model=None,
        now=now,
    )
    return concept_id


async def seed_base_map(
    uow: ContentUnitOfWork,
    *,
    root_id: UUID,
    nodes: Sequence[tuple[UUID, int]],
    edges: Sequence[tuple[UUID, UUID]],
    now: datetime,
) -> bool:
    """Store the demo map of a root concept unless the concept already has one, which is kept as
    it is (it is shared with every learner who starts that concept). True when a map was written."""
    if await repository.base_maps_of_topic(uow.session, root_id):
        return False
    await write_base_map(
        uow,
        root_id=root_id,
        nodes=nodes,
        edges=edges,
        prompt_id=DEMO_PROMPT_ID,
        model=DEMO_MODEL,
        now=now,
    )
    return True


async def seed_topic(
    uow: UnitOfWork,
    *,
    topic_id: UUID,
    concept_id: UUID,
    raw_text: str,
    now: datetime,
) -> None:
    """The learner's topic for a demo map: resolved to its concept, with no calibration."""
    await topics.insert(
        uow.session,
        topic_id=topic_id,
        user_id=uow.scope.user_id,
        raw_text=raw_text,
        concept_id=concept_id,
        senses=None,
        policy_version=POLICY_VERSION,
        prompt_id=DEMO_PROMPT_ID,
        model=DEMO_MODEL,
        now=now,
    )


async def concept_named(session: AsyncSession, name: str) -> UUID | None:
    """The surviving id of the concept that goes by `name`, or None. Read only."""
    key = name_key(clean_name(name))
    found = await repository.find_id_by_key(session, key) if key else None
    return None if found is None else await resolve_concept(session, found)
