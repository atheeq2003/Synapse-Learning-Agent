"""SQL for the shared graph tables. Reads work in any unit of work; writes need `content_tx`."""

from collections.abc import Sequence
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import String, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.graph.core.dedup import Neighbour

_FIND_BY_NAME: Final = text(
    """
    SELECT id FROM concepts WHERE lower(name) = :key
    UNION ALL
    SELECT old_id FROM concept_aliases WHERE alias_name = :key
    """
)
_NEIGHBOURS: Final = text(
    """
    SELECT id, name, description, 1 - (embedding <=> CAST(:vector AS vector)) AS similarity
    FROM concepts ORDER BY embedding <=> CAST(:vector AS vector) LIMIT :limit
    """
)
_INSERT_CONCEPT: Final = text(
    """
    INSERT INTO concepts (id, name, description, embedding, prompt_id, model, created_at)
    VALUES (:id, :name, :description, CAST(:vector AS vector), :prompt_id, :model, :now)
    """
)
_INSERT_ALIAS: Final = text(
    """
    INSERT INTO concept_aliases (old_id, new_id, alias_name, created_at)
    VALUES (:old_id, :new_id, :alias_name, :now)
    """
)
# The alias links reachable from :id; UNION (not ALL) stops a loop in bad data.
_ALIAS_CHAIN: Final = text(
    """
    WITH RECURSIVE chain(old_id, new_id) AS (
        SELECT old_id, new_id FROM concept_aliases WHERE old_id = :id
        UNION
        SELECT a.old_id, a.new_id FROM concept_aliases a JOIN chain c ON a.old_id = c.new_id
    )
    SELECT old_id, new_id FROM chain
    """
)
# The same walk for many ids at once; each `old_id` has one `new_id`, so one map covers them all.
_ALIAS_CHAINS: Final = text(
    """
    WITH RECURSIVE chain(old_id, new_id) AS (
        SELECT old_id, new_id FROM concept_aliases WHERE old_id = ANY(:ids)
        UNION
        SELECT a.old_id, a.new_id FROM concept_aliases a JOIN chain c ON a.old_id = c.new_id
    )
    SELECT old_id, new_id FROM chain
    """
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
# Every older id merged into one of :ids, with the id it was merged into (through any chain).
_ALIAS_SOURCES: Final = text(
    """
    WITH RECURSIVE sources(old_id, target_id) AS (
        SELECT old_id, new_id FROM concept_aliases WHERE new_id = ANY(:ids)
        UNION
        SELECT a.old_id, s.target_id FROM concept_aliases a JOIN sources s ON a.new_id = s.old_id
    )
    SELECT old_id, target_id FROM sources
    """
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_CONCEPT_NAMES: Final = text("SELECT id, name FROM concepts WHERE id = ANY(:ids)").bindparams(
    bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True)))
)
_CONCEPT_SEARCH: Final = text(
    "SELECT id, name FROM concepts WHERE name ILIKE :pattern ESCAPE '\\'"
    " ORDER BY name, id LIMIT :limit"
)
_DIRECT_EDGES: Final = text(
    "SELECT src_id, dst_id FROM edges WHERE type = 'prerequisite_of'"
    " AND (src_id = :id OR dst_id = :id) ORDER BY src_id, dst_id"
)
_CONCEPT_EXISTS: Final = text("SELECT 1 FROM concepts WHERE id = :id")
_CONCEPT_TEXT: Final = text("SELECT name, description FROM concepts WHERE id = :id")
_INSERT_EDGE: Final = text(
    """
    INSERT INTO edges (id, src_id, dst_id, type, created_at)
    VALUES (:id, :src, :dst, :type, :now) ON CONFLICT (src_id, dst_id, type) DO NOTHING
    RETURNING id
    """
)
# Every prerequisite edge reachable from :start, following edges forward.
_REACHABLE: Final = text(
    """
    WITH RECURSIVE reach(src_id, dst_id) AS (
        SELECT src_id, dst_id FROM edges WHERE type = 'prerequisite_of' AND src_id = :start
        UNION
        SELECT e.src_id, e.dst_id FROM edges e JOIN reach r ON e.src_id = r.dst_id
        WHERE e.type = 'prerequisite_of'
    )
    SELECT src_id, dst_id FROM reach
    """
)


def vector_literal(vector: Sequence[float]) -> str:
    """pgvector's text form, `[0.1,0.2,...]`, bound as a parameter and cast in SQL."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


async def find_id_by_key(session: AsyncSession, key: str) -> UUID | None:
    """The id a normalised name already goes by (a concept's own or an alias's), if any."""
    return await session.scalar(_FIND_BY_NAME, {"key": key})  # type: ignore[no-any-return]


async def nearest(session: AsyncSession, vector: Sequence[float], limit: int) -> list[Neighbour]:
    result = await session.execute(_NEIGHBOURS, {"vector": vector_literal(vector), "limit": limit})
    return [Neighbour(row.id, row.name, row.description, float(row.similarity)) for row in result]


async def insert_concept(
    session: AsyncSession,
    *,
    concept_id: UUID,
    name: str,
    description: str,
    vector: Sequence[float],
    prompt_id: str | None,
    model: str | None,
    now: datetime,
) -> None:
    await session.execute(
        _INSERT_CONCEPT,
        {
            "id": concept_id,
            "name": name,
            "description": description,
            "vector": vector_literal(vector),
            "prompt_id": prompt_id,
            "model": model,
            "now": now,
        },
    )


async def insert_alias(
    session: AsyncSession, *, old_id: UUID, new_id: UUID, alias_name: str, now: datetime
) -> None:
    await session.execute(
        _INSERT_ALIAS, {"old_id": old_id, "new_id": new_id, "alias_name": alias_name, "now": now}
    )


async def alias_chain(session: AsyncSession, concept_id: UUID) -> dict[UUID, UUID]:
    """`old -> new` links on the way from `concept_id` to its surviving concept."""
    result = await session.execute(_ALIAS_CHAIN, {"id": concept_id})
    return {row.old_id: row.new_id for row in result}


async def alias_sources(
    session: AsyncSession, concept_ids: Sequence[UUID]
) -> list[tuple[UUID, UUID]]:
    """`(old id, surviving id)` for every id merged into one of `concept_ids`."""
    result = await session.execute(_ALIAS_SOURCES, {"ids": list(concept_ids)})
    return [(r.old_id, r.target_id) for r in result]


async def alias_chains(session: AsyncSession, concept_ids: Sequence[UUID]) -> dict[UUID, UUID]:
    """`old -> new` links on the way from each of `concept_ids` to its surviving concept."""
    result = await session.execute(_ALIAS_CHAINS, {"ids": list(concept_ids)})
    return {row.old_id: row.new_id for row in result}


async def concept_names(session: AsyncSession, concept_ids: Sequence[UUID]) -> dict[UUID, str]:
    """The name of each of `concept_ids` that exists (an id with no concept is left out)."""
    result = await session.execute(_CONCEPT_NAMES, {"ids": list(concept_ids)})
    return {row.id: row.name for row in result}


async def search_concepts(
    session: AsyncSession, pattern: str, limit: int
) -> list[tuple[UUID, str]]:
    """Concepts whose name matches the LIKE `pattern` (already escaped), at most `limit` of them."""
    result = await session.execute(_CONCEPT_SEARCH, {"pattern": pattern, "limit": limit})
    return [(row.id, row.name) for row in result]


async def direct_edges(session: AsyncSession, concept_id: UUID) -> list[tuple[UUID, UUID]]:
    """The prerequisite edges one step away from `concept_id`, as `(prerequisite, dependent)`."""
    result = await session.execute(_DIRECT_EDGES, {"id": concept_id})
    return [(row.src_id, row.dst_id) for row in result]


async def concept_exists(session: AsyncSession, concept_id: UUID) -> bool:
    return await session.scalar(_CONCEPT_EXISTS, {"id": concept_id}) is not None


async def concept_text(session: AsyncSession, concept_id: UUID) -> tuple[str, str] | None:
    """A concept's name and description, or None when there is no such concept."""
    row = (await session.execute(_CONCEPT_TEXT, {"id": concept_id})).first()
    return None if row is None else (row.name, row.description)


async def insert_edge(
    session: AsyncSession,
    *,
    edge_id: UUID,
    src: UUID,
    dst: UUID,
    edge_type: str,
    now: datetime,
) -> bool:
    """True when a new row was written, false when the edge already existed."""
    row = await session.scalar(
        _INSERT_EDGE, {"id": edge_id, "src": src, "dst": dst, "type": edge_type, "now": now}
    )
    return row is not None


async def reachable_prerequisites(session: AsyncSession, start: UUID) -> dict[UUID, set[UUID]]:
    """The prerequisite edges reachable from `start`, as `source -> targets`."""
    graph: dict[UUID, set[UUID]] = {}
    for row in await session.execute(_REACHABLE, {"start": start}):
        graph.setdefault(row.src_id, set()).add(row.dst_id)
    return graph


# Relate candidates for :id: the concepts one edge of `types` away (either way) and the :limit
# nearest by embedding, each with its cosine similarity to :id. :id itself is never a candidate.
_RELATE_NEIGHBOURS: Final = text(
    """
    WITH target AS (SELECT embedding FROM concepts WHERE id = :id),
    linked AS (
        SELECT CASE WHEN e.src_id = :id THEN e.dst_id ELSE e.src_id END AS other_id
        FROM edges e
        WHERE e.type = ANY(:types) AND (e.src_id = :id OR e.dst_id = :id)
    ),
    near AS (
        SELECT c.id AS other_id FROM concepts c
        WHERE c.id <> :id
        ORDER BY c.embedding <=> (SELECT embedding FROM concepts WHERE id = :id) LIMIT :limit
    ),
    pool AS (SELECT other_id FROM linked UNION SELECT other_id FROM near)
    SELECT c.id, c.name, c.description, 1 - (c.embedding <=> t.embedding) AS similarity
    FROM pool p JOIN concepts c ON c.id = p.other_id, target t
    WHERE c.id <> :id
    """
).bindparams(bindparam("types", type_=ARRAY(String)))


# The prerequisites of :start and theirs, following edges backward.
_PREREQUISITES: Final = text(
    """
    WITH RECURSIVE need(src_id, dst_id) AS (
        SELECT src_id, dst_id FROM edges WHERE type = 'prerequisite_of' AND dst_id = :start
        UNION
        SELECT e.src_id, e.dst_id FROM edges e JOIN need n ON e.dst_id = n.src_id
        WHERE e.type = 'prerequisite_of'
    )
    SELECT src_id, dst_id FROM need
    """
)


_ALL_PREREQUISITES: Final = text("SELECT src_id, dst_id FROM edges WHERE type = 'prerequisite_of'")


async def all_prerequisite_edges(session: AsyncSession) -> list[tuple[UUID, UUID]]:
    """Every prerequisite edge as `(prerequisite, concept that needs it)`, for a graph snapshot."""
    result = await session.execute(_ALL_PREREQUISITES)
    return [(row.src_id, row.dst_id) for row in result]


async def prerequisites_of(session: AsyncSession, start: UUID) -> dict[UUID, set[UUID]]:
    """The prerequisite edges behind `start`, as `concept -> its direct prerequisites`."""
    needs: dict[UUID, set[UUID]] = {}
    for row in await session.execute(_PREREQUISITES, {"start": start}):
        needs.setdefault(row.dst_id, set()).add(row.src_id)
    return needs


async def relate_neighbours(
    session: AsyncSession, concept_id: UUID, *, edge_types: Sequence[str], limit: int
) -> list[Neighbour]:
    """Candidates for relating `concept_id` to a familiar one: its edge neighbours of `edge_types`
    and its `limit` nearest by embedding, each with its similarity (no duplicates)."""
    result = await session.execute(
        _RELATE_NEIGHBOURS, {"id": concept_id, "types": list(edge_types), "limit": limit}
    )
    return [Neighbour(row.id, row.name, row.description, float(row.similarity)) for row in result]


# Operator actions (`synapse concepts merge`, `basemap rebuild`, `embeddings reembed`). They run
# in the maintenance role's transaction, with the graph-write lock held by the caller.
_ALL_EDGES: Final = text("SELECT src_id, dst_id, type FROM edges")
_ALIAS_NAME_TAKEN: Final = text("SELECT 1 FROM concept_aliases WHERE alias_name = :key")
_DELETE_EDGE: Final = text(
    "DELETE FROM edges WHERE src_id = :src AND dst_id = :dst AND type = :type"
)
_DELETE_EDGES_OF: Final = text("DELETE FROM edges WHERE src_id = :id OR dst_id = :id")
_BASE_MAPS_OF_TOPIC: Final = text("SELECT id FROM base_maps WHERE root_concept_id = :id")
_CONCEPTS_ON_MAPS: Final = text(
    "SELECT DISTINCT concept_id FROM base_map_nodes WHERE base_map_id = ANY(:ids)"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_CONCEPTS_ON_OTHER_MAPS: Final = text(
    """
    SELECT DISTINCT concept_id FROM base_map_nodes
    WHERE base_map_id <> ALL(:map_ids) AND concept_id = ANY(:concept_ids)
    """
).bindparams(
    bindparam("map_ids", type_=ARRAY(PG_UUID(as_uuid=True))),
    bindparam("concept_ids", type_=ARRAY(PG_UUID(as_uuid=True))),
)
_CLEAR_BUILD_LINKS: Final = text(
    "UPDATE map_builds SET base_map_id = NULL WHERE base_map_id = ANY(:ids)"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_DELETE_BASE_MAPS: Final = text("DELETE FROM base_maps WHERE id = ANY(:ids)").bindparams(
    bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True)))
)
_DELETE_CONCEPT: Final = text("DELETE FROM concepts WHERE id = :id")
_ALL_CONCEPT_TEXT: Final = text("SELECT id, name, description FROM concepts ORDER BY id")
_SET_EMBEDDING: Final = text(
    "UPDATE concepts SET embedding = CAST(:vector AS vector) WHERE id = :id"
)
_SET_EMBEDDING_CONFIG: Final = text(
    """
    UPDATE instance_settings SET embedding_model = :model, embedding_dim = :dim, updated_at = :now
    WHERE id = 1
    """
)


async def all_edges(session: AsyncSession) -> list[tuple[UUID, UUID, str]]:
    """Every edge as `(source, target, type)`."""
    result = await session.execute(_ALL_EDGES)
    return [(row.src_id, row.dst_id, row.type) for row in result]


async def alias_name_taken(session: AsyncSession, key: str) -> bool:
    return await session.scalar(_ALIAS_NAME_TAKEN, {"key": key}) is not None


async def delete_edge(session: AsyncSession, *, src: UUID, dst: UUID, edge_type: str) -> None:
    await session.execute(_DELETE_EDGE, {"src": src, "dst": dst, "type": edge_type})


async def delete_edges_of(session: AsyncSession, concept_id: UUID) -> None:
    await session.execute(_DELETE_EDGES_OF, {"id": concept_id})


async def base_maps_of_topic(session: AsyncSession, topic_id: UUID) -> list[UUID]:
    return [row.id for row in await session.execute(_BASE_MAPS_OF_TOPIC, {"id": topic_id})]


async def concepts_on_maps(session: AsyncSession, map_ids: Sequence[UUID]) -> set[UUID]:
    result = await session.execute(_CONCEPTS_ON_MAPS, {"ids": list(map_ids)})
    return {row.concept_id for row in result}


async def concepts_on_other_maps(
    session: AsyncSession, *, map_ids: Sequence[UUID], concept_ids: Sequence[UUID]
) -> set[UUID]:
    """The ones among `concept_ids` that appear on a base map other than `map_ids`."""
    if not concept_ids:
        return set()
    result = await session.execute(
        _CONCEPTS_ON_OTHER_MAPS, {"map_ids": list(map_ids), "concept_ids": list(concept_ids)}
    )
    return {row.concept_id for row in result}


async def clear_build_links(session: AsyncSession, map_ids: Sequence[UUID]) -> None:
    await session.execute(_CLEAR_BUILD_LINKS, {"ids": list(map_ids)})


async def delete_base_maps(session: AsyncSession, map_ids: Sequence[UUID]) -> None:
    await session.execute(_DELETE_BASE_MAPS, {"ids": list(map_ids)})


async def delete_concept(session: AsyncSession, concept_id: UUID) -> None:
    """Raises `IntegrityError` when something still refers to the concept (evidence, a thread,
    an alias, a question). The caller runs it inside a savepoint."""
    await session.execute(_DELETE_CONCEPT, {"id": concept_id})


async def all_concept_texts(session: AsyncSession) -> list[tuple[UUID, str, str]]:
    result = await session.execute(_ALL_CONCEPT_TEXT)
    return [(row.id, row.name, row.description) for row in result]


async def set_embedding(session: AsyncSession, concept_id: UUID, vector: Sequence[float]) -> None:
    await session.execute(_SET_EMBEDDING, {"id": concept_id, "vector": vector_literal(vector)})


async def set_embedding_config(
    session: AsyncSession, *, model: str, dim: int, now: datetime
) -> None:
    await session.execute(_SET_EMBEDDING_CONFIG, {"model": model, "dim": dim, "now": now})
