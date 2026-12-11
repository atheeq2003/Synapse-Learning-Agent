"""SQL for `map_builds` and the base-map tables a build writes (AD-10, AD-14).

Reads work in any unit of work. The app role may only insert a row; everything else is the
content role, and `expired_ids` reads the id-only `pending_jobs` view as the scheduler role.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import ARRAY, bindparam, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

_BASE_MAP: Final = text(
    "SELECT id FROM base_maps WHERE root_concept_id = :concept ORDER BY created_at DESC LIMIT 1"
)
# The newest stored map of each of several root concepts, and the concepts on several maps.
_BASE_MAPS_OF: Final = text(
    "SELECT DISTINCT ON (root_concept_id) root_concept_id, id FROM base_maps"
    " WHERE root_concept_id = ANY(:ids) ORDER BY root_concept_id, created_at DESC"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_MAP_CONCEPTS: Final = text(
    "SELECT base_map_id, concept_id FROM base_map_nodes WHERE base_map_id = ANY(:ids)"
    " ORDER BY base_map_id, position"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_ACTIVE: Final = text(
    "SELECT id FROM map_builds WHERE topic_concept_id = :concept AND status = 'running'"
)
# The key's number counts earlier builds of the concept, so a retry after a failure is a new job.
# A clash on the key or on the one-running index writes nothing.
_INSERT: Final = text(
    """
    INSERT INTO map_builds
        (id, topic_concept_id, status, idempotency_key, lease_until, traceparent, request_id,
         created_at)
    SELECT :id, CAST(:concept AS uuid), 'running',
           'map:' || CAST(:concept AS text) || ':'
               || (SELECT count(*) FROM map_builds WHERE topic_concept_id = CAST(:concept AS uuid)),
           :lease_until, :traceparent, :request_id, :now
    ON CONFLICT DO NOTHING RETURNING id
    """
)
_CLAIM: Final = text(
    """
    UPDATE map_builds SET lease_token = :token, lease_until = :lease_until
    WHERE id = :id AND status = 'running' AND (lease_token IS NULL OR lease_until < :now)
    RETURNING topic_concept_id
    """
)
# A worker that hit a passing infrastructure error hands the row back so the retry can take it.
_RELEASE: Final = text(
    """
    UPDATE map_builds SET lease_token = NULL, lease_until = :lease_until
    WHERE id = :id AND status = 'running' AND lease_token = :token RETURNING id
    """
)
_RENEW: Final = text(
    """
    UPDATE map_builds SET lease_until = :lease_until
    WHERE id = :id AND status = 'running' AND lease_token = :token AND lease_until > :now
    RETURNING id
    """
)
_FENCE: Final = text(
    """
    SELECT id FROM map_builds
    WHERE id = :id AND status = 'running' AND lease_token = :token AND lease_until > :now
    FOR UPDATE
    """
)
_DONE: Final = text(
    "UPDATE map_builds SET status = 'done', base_map_id = :base_map_id, ended_at = :now"
    " WHERE id = :id"
)
_FAIL: Final = text(
    """
    UPDATE map_builds SET status = 'failed', error_code = :code, ended_at = :now
    WHERE id = :id AND status = 'running' AND lease_token = :token RETURNING id
    """
)
_FAIL_EXPIRED: Final = text(
    """
    UPDATE map_builds SET status = 'failed', error_code = 'lease_expired', ended_at = :now
    WHERE id = :id AND status = 'running' AND lease_until < :now RETURNING id
    """
)
_EXPIRED: Final = text(
    "SELECT id FROM pending_jobs WHERE kind = 'map_build' AND lease_until < :now"
    " ORDER BY lease_until LIMIT :limit"
)
_LATEST: Final = text(
    """
    SELECT id, status, base_map_id, error_code FROM map_builds
    WHERE topic_concept_id = :concept ORDER BY created_at DESC, id DESC LIMIT 1
    """
)
_STATE: Final = text("SELECT id, status, base_map_id, error_code FROM map_builds WHERE id = :id")
_SNAPSHOT_NODES: Final = text(
    """
    SELECT c.id, c.name, c.description, n.depth, n.position FROM base_map_nodes n
    JOIN concepts c ON c.id = n.concept_id
    WHERE n.base_map_id = :id ORDER BY n.position
    """
)
# Only edges whose two ends are both on the map.
_SNAPSHOT_EDGES: Final = text(
    """
    SELECT s.name AS src, d.name AS dst FROM edges e
    JOIN base_map_nodes a ON a.concept_id = e.src_id AND a.base_map_id = :id
    JOIN base_map_nodes b ON b.concept_id = e.dst_id AND b.base_map_id = :id
    JOIN concepts s ON s.id = e.src_id
    JOIN concepts d ON d.id = e.dst_id
    WHERE e.type = 'prerequisite_of' ORDER BY e.created_at, e.id
    """
)
_SNAPSHOT_NODES_OF: Final = text(
    """
    SELECT n.base_map_id, c.id, c.name, c.description, n.depth, n.position FROM base_map_nodes n
    JOIN concepts c ON c.id = n.concept_id
    WHERE n.base_map_id = ANY(:ids) ORDER BY n.base_map_id, n.position
    """
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
# `_SNAPSHOT_EDGES` for many maps: only edges whose two ends are both on the same map.
_SNAPSHOT_EDGES_OF: Final = text(
    """
    SELECT a.base_map_id, s.name AS src, d.name AS dst FROM edges e
    JOIN base_map_nodes a ON a.concept_id = e.src_id
    JOIN base_map_nodes b ON b.concept_id = e.dst_id AND b.base_map_id = a.base_map_id
    JOIN concepts s ON s.id = e.src_id
    JOIN concepts d ON d.id = e.dst_id
    WHERE a.base_map_id = ANY(:ids) AND e.type = 'prerequisite_of'
    ORDER BY a.base_map_id, e.created_at, e.id
    """
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_CONCEPT: Final = text("SELECT name FROM concepts WHERE id = :id")
_ROOT: Final = text("SELECT root_concept_id FROM base_maps WHERE id = :id")
_INSERT_MAP: Final = text(
    """
    INSERT INTO base_maps (id, root_concept_id, prompt_id, model, policy_version, created_at)
    VALUES (:id, :root, :prompt_id, :model, :policy_version, :now)
    """
)
_INSERT_NODE: Final = text(
    "INSERT INTO base_map_nodes (base_map_id, concept_id, depth, position)"
    " VALUES (:base_map_id, :concept_id, :depth, :position)"
)
_NODE_COUNT: Final = text("SELECT count(*) FROM base_map_nodes WHERE base_map_id = :id")


@dataclass(frozen=True, slots=True)
class Claimed:
    concept_id: UUID
    name: str


@dataclass(frozen=True, slots=True)
class BuildState:
    id: UUID
    status: str
    base_map_id: UUID | None
    error_code: str | None


@dataclass(frozen=True, slots=True)
class SnapshotNode:
    id: UUID
    name: str
    description: str
    depth: int
    position: int


async def latest_build(session: AsyncSession, concept_id: UUID) -> BuildState | None:
    """The newest build of a concept: the running one if there is one, else the last to end."""
    row = (await session.execute(_LATEST, {"concept": concept_id})).first()
    return None if row is None else BuildState(*row)


async def build_state(session: AsyncSession, build_id: UUID) -> BuildState | None:
    row = (await session.execute(_STATE, {"id": build_id})).first()
    return None if row is None else BuildState(*row)


async def snapshot_nodes(session: AsyncSession, base_map_id: UUID) -> list[SnapshotNode]:
    result = await session.execute(_SNAPSHOT_NODES, {"id": base_map_id})
    return [SnapshotNode(r.id, r.name, r.description, r.depth, r.position) for r in result]


async def base_map_root(session: AsyncSession, base_map_id: UUID) -> UUID | None:
    return await session.scalar(_ROOT, {"id": base_map_id})  # type: ignore[no-any-return]


async def snapshot_edges(session: AsyncSession, base_map_id: UUID) -> list[tuple[str, str]]:
    result = await session.execute(_SNAPSHOT_EDGES, {"id": base_map_id})
    return [(r.src, r.dst) for r in result]


async def snapshot_nodes_of(
    session: AsyncSession, base_map_ids: list[UUID]
) -> dict[UUID, list[SnapshotNode]]:
    """`snapshot_nodes` for many maps in one read, each map's nodes in map order."""
    held: dict[UUID, list[SnapshotNode]] = {map_id: [] for map_id in base_map_ids}
    if not base_map_ids:
        return held
    result = await session.execute(_SNAPSHOT_NODES_OF, {"ids": base_map_ids})
    for r in result:
        held[r.base_map_id].append(SnapshotNode(r.id, r.name, r.description, r.depth, r.position))
    return held


async def snapshot_edges_of(
    session: AsyncSession, base_map_ids: list[UUID]
) -> dict[UUID, list[tuple[str, str]]]:
    """`snapshot_edges` for many maps in one read, each map's edges in order."""
    held: dict[UUID, list[tuple[str, str]]] = {map_id: [] for map_id in base_map_ids}
    if not base_map_ids:
        return held
    result = await session.execute(_SNAPSHOT_EDGES_OF, {"ids": base_map_ids})
    for r in result:
        held[r.base_map_id].append((r.src, r.dst))
    return held


async def find_base_map(session: AsyncSession, concept_id: UUID) -> UUID | None:
    return await session.scalar(_BASE_MAP, {"concept": concept_id})  # type: ignore[no-any-return]


async def find_base_maps(session: AsyncSession, concept_ids: list[UUID]) -> dict[UUID, UUID]:
    """`find_base_map` for many concepts in one read; a concept without a map is left out."""
    result = await session.execute(_BASE_MAPS_OF, {"ids": concept_ids})
    return {r.root_concept_id: r.id for r in result}


async def map_concept_ids(
    session: AsyncSession, base_map_ids: list[UUID]
) -> dict[UUID, list[UUID]]:
    """The concept ids on each stored map, in map order, in one read."""
    held: dict[UUID, list[UUID]] = {map_id: [] for map_id in base_map_ids}
    result = await session.execute(_MAP_CONCEPTS, {"ids": base_map_ids})
    for r in result:
        held[r.base_map_id].append(r.concept_id)
    return held


async def active_build(session: AsyncSession, concept_id: UUID) -> UUID | None:
    return await session.scalar(_ACTIVE, {"concept": concept_id})  # type: ignore[no-any-return]


async def insert_build(
    session: AsyncSession,
    *,
    build_id: UUID,
    concept_id: UUID,
    lease_until: datetime,
    traceparent: str | None,
    request_id: str | None,
    now: datetime,
) -> bool:
    """True when the row was written; false when a build of this concept is already running."""
    row = await session.scalar(
        _INSERT,
        {
            "id": build_id,
            "concept": concept_id,
            "lease_until": lease_until,
            "traceparent": traceparent,
            "request_id": request_id,
            "now": now,
        },
    )
    return row is not None


async def claim(
    session: AsyncSession, build_id: UUID, token: UUID, lease_until: datetime, now: datetime
) -> Claimed | None:
    """Take a running build that is untaken or whose holder's lease ran out (a worker that died).

    None when it is done, failed or held by a live lease.
    """
    concept_id = await session.scalar(
        _CLAIM, {"id": build_id, "token": token, "lease_until": lease_until, "now": now}
    )
    if concept_id is None:
        return None
    return Claimed(concept_id, str(await session.scalar(_CONCEPT, {"id": concept_id})))


async def release(
    session: AsyncSession, build_id: UUID, token: UUID, lease_until: datetime
) -> bool:
    row = await session.scalar(
        _RELEASE, {"id": build_id, "token": token, "lease_until": lease_until}
    )
    return row is not None


async def renew(
    session: AsyncSession, build_id: UUID, token: UUID, lease_until: datetime, now: datetime
) -> bool:
    row = await session.scalar(
        _RENEW, {"id": build_id, "token": token, "lease_until": lease_until, "now": now}
    )
    return row is not None


async def hold(session: AsyncSession, build_id: UUID, token: UUID, now: datetime) -> bool:
    """Lock the row if this worker still owns an unexpired lease (the commit's fence)."""
    row = await session.scalar(_FENCE, {"id": build_id, "token": token, "now": now})
    return row is not None


async def mark_done(
    session: AsyncSession, build_id: UUID, base_map_id: UUID, now: datetime
) -> None:
    await session.execute(_DONE, {"id": build_id, "base_map_id": base_map_id, "now": now})


async def mark_failed(
    session: AsyncSession, build_id: UUID, token: UUID, code: str, now: datetime
) -> bool:
    row = await session.scalar(_FAIL, {"id": build_id, "token": token, "code": code, "now": now})
    return row is not None


async def fail_expired(session: AsyncSession, build_id: UUID, now: datetime) -> bool:
    return await session.scalar(_FAIL_EXPIRED, {"id": build_id, "now": now}) is not None


async def expired_ids(session: AsyncSession, now: datetime, limit: int) -> list[UUID]:
    result = await session.execute(_EXPIRED, {"now": now, "limit": limit})
    return [row.id for row in result]


async def insert_base_map(
    session: AsyncSession,
    *,
    base_map_id: UUID,
    root: UUID,
    prompt_id: str,
    model: str,
    policy_version: str,
    now: datetime,
) -> None:
    await session.execute(
        _INSERT_MAP,
        {
            "id": base_map_id,
            "root": root,
            "prompt_id": prompt_id,
            "model": model,
            "policy_version": policy_version,
            "now": now,
        },
    )


async def insert_node(
    session: AsyncSession, *, base_map_id: UUID, concept_id: UUID, depth: int, position: int
) -> None:
    await session.execute(
        _INSERT_NODE,
        {
            "base_map_id": base_map_id,
            "concept_id": concept_id,
            "depth": depth,
            "position": position,
        },
    )


async def node_count(session: AsyncSession, base_map_id: UUID) -> int:
    return int(await session.scalar(_NODE_COUNT, {"id": base_map_id}) or 0)
