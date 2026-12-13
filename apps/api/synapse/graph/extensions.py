"""Extending a map below one concept: "More depth".

`request` runs in the learner's unit of work. It checks that the topic is theirs and that the
concept is on its map, then starts one extension or attaches to the one already running or done
(one per learner, map and concept). The model work runs on the map worker (`extendbuild`). `view`
is what the learner has added to a stored map, read for the map stream and the path.

The rows are the learner's own (row-level security). Shared concepts and their prerequisite
edges are written only by the worker, through the content role.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.budget import service as budget
from synapse.budget.service import BreakerOpenError, BudgetConfig
from synapse.errors import NotFoundError
from synapse.graph import builds, topics
from synapse.graph.core.personal_map import BaseNode, PrivateExtensions
from synapse.graph.errors import (
    InvalidExtensionDepthError,
    MapNotReadyError,
    TopicNotResolvedError,
)
from synapse.graph.service import map_concept_ids, resolve_concept
from synapse.identity import service as identity
from synapse.platform.db import UnitOfWork
from synapse.platform.ids import new_id

log = structlog.get_logger("synapse.graph")
tracer = trace.get_tracer("synapse.graph")

# An extension's nodes sort after the base map's in the learner's view (ties only).
POSITION_OFFSET: Final = 10_000

Status = Literal["running", "done", "failed"]


@dataclass(frozen=True, slots=True)
class Started:
    """What asking for more depth led to. `started` is true only when this call queued a build,
    which the caller must send to the worker once its transaction has committed."""

    extension_id: UUID
    status: Literal["running", "done"]
    started: bool


@dataclass(frozen=True, slots=True)
class ExtensionRow:
    id: UUID
    status: Status
    base_map_id: UUID
    error_code: str | None
    lease_until: datetime


@dataclass(frozen=True, slots=True)
class ExtensionNode:
    """One concept an extension added: `concept_id` is set for a shared concept, None for one
    only this learner has (a learner-key extension)."""

    id: UUID
    name: str
    description: str
    depth: int
    position: int
    concept_id: UUID | None


@dataclass(frozen=True, slots=True)
class ExtensionView:
    nodes: tuple[ExtensionNode, ...]
    edges: tuple[tuple[UUID, UUID], ...]  # (prerequisite, concept that needs it)

    def as_private(self) -> PrivateExtensions:
        """The learner's additions in the shape `personal_map` takes. Every node was asked for,
        so every node is shown below the calibrated depth."""
        nodes = [BaseNode(n.id, n.depth, POSITION_OFFSET + n.position) for n in self.nodes]
        return PrivateExtensions(
            nodes=nodes,
            edges=list(self.edges),
            requested=frozenset(n.id for n in self.nodes),
        )


_EXPIRE: Final = text(
    "UPDATE map_extensions SET status = 'failed', error_code = 'lease_expired', lease_token = NULL,"
    " ended_at = :now"
    " WHERE user_id = :user AND base_map_id = :base AND parent_concept_id = :parent"
    " AND status = 'running' AND lease_until < :now"
)
_ACTIVE: Final = text(
    "SELECT id, status FROM map_extensions"
    " WHERE user_id = :user AND base_map_id = :base AND parent_concept_id = :parent"
    " AND status IN ('running', 'done')"
)
_INSERT: Final = text(
    "INSERT INTO map_extensions (id, user_id, base_map_id, parent_concept_id, depth, status,"
    " lease_until, created_at)"
    " VALUES (:id, :user, :base, :parent, :depth, 'running', :lease_until, :now)"
    " ON CONFLICT (user_id, base_map_id, parent_concept_id) WHERE status IN ('running', 'done')"
    " DO NOTHING RETURNING id"
)
_ROW: Final = text(
    "SELECT id, status, base_map_id, error_code, lease_until FROM map_extensions WHERE id = :id"
)
_COUNTS: Final = text(
    "SELECT (SELECT count(*) FROM map_extension_nodes WHERE extension_id = :id) AS nodes,"
    " (SELECT count(*) FROM map_extension_edges WHERE extension_id = :id) AS edges"
)
_CLAIM: Final = text(
    "UPDATE map_extensions SET lease_token = :token, lease_until = :lease_until"
    " WHERE id = :id AND status = 'running' AND (lease_token IS NULL OR lease_until < :now)"
    " RETURNING base_map_id, parent_concept_id, depth"
)
_HELD: Final = text(
    "SELECT 1 FROM map_extensions WHERE id = :id AND lease_token = :token AND status = 'running'"
)
_RELEASE: Final = text(
    "UPDATE map_extensions SET lease_token = NULL, lease_until = :now"
    " WHERE id = :id AND lease_token = :token AND status = 'running'"
)
_FINISH: Final = text(
    "UPDATE map_extensions SET status = :status, key_kind = :key_kind, prompt_id = :prompt_id,"
    " model = :model, error_code = :error_code, lease_token = NULL, ended_at = :now"
    " WHERE id = :id AND lease_token = :token AND status = 'running' RETURNING id"
)
_NODE: Final = text(
    "INSERT INTO map_extension_nodes (extension_id, node_id, user_id, concept_id, name,"
    " description, depth, position)"
    " VALUES (:extension, :node, :user, :concept, :name, :description, :depth, :position)"
    " ON CONFLICT DO NOTHING"
)
_EDGE: Final = text(
    "INSERT INTO map_extension_edges (extension_id, user_id, src_id, dst_id)"
    " VALUES (:extension, :user, :src, :dst) ON CONFLICT DO NOTHING"
)
_VIEW_NODES: Final = text(
    "SELECT n.node_id, n.name, n.description, n.depth, n.position, n.concept_id"
    " FROM map_extension_nodes n JOIN map_extensions e ON e.id = n.extension_id"
    " WHERE e.user_id = :user AND e.base_map_id = :base AND e.status = 'done'"
    " ORDER BY e.created_at, n.position, n.node_id"
)
_VIEW_EDGES: Final = text(
    "SELECT g.src_id, g.dst_id FROM map_extension_edges g"
    " JOIN map_extensions e ON e.id = g.extension_id"
    " WHERE e.user_id = :user AND e.base_map_id = :base AND e.status = 'done'"
    " ORDER BY e.created_at, g.src_id, g.dst_id"
)


async def request(
    uow: UnitOfWork,
    *,
    topic_id: UUID,
    concept_id: UUID,
    depth: int,
    max_depth: int,
    now: datetime,
    lease_until: datetime,
    budget_config: BudgetConfig | None,
) -> Started:
    """Ask for `depth` more levels under `concept_id` on the caller's topic map.

    404 for a topic that is not the caller's, or a concept that is not on its map. A concept
    already extended (running or done) is not extended again: the caller gets that one.
    """
    with tracer.start_as_current_span("graph.extension_request"):
        await identity.require_active(uow)
        if not 1 <= depth <= max_depth:
            raise InvalidExtensionDepthError
        session = uow.session
        user_id = uow.scope.user_id
        topic = await topics.get(session, topic_id, user_id)
        if topic is None:
            raise NotFoundError
        if topic.concept_id is None:
            raise TopicNotResolvedError
        base_map_id = await builds.find_base_map(
            session, await resolve_concept(session, topic.concept_id)
        )
        if base_map_id is None:
            raise MapNotReadyError
        concept = await resolve_concept(session, concept_id)
        if concept not in await map_concept_ids(session, base_map_id):
            raise NotFoundError
        scope = {"user": user_id, "base": base_map_id, "parent": concept}
        # A worker that died past its lease leaves a running row nobody finishes: fail it, so the
        # learner can ask again.
        await session.execute(_EXPIRE, {**scope, "now": now})
        active = (await session.execute(_ACTIVE, scope)).first()
        if active is not None:
            return Started(active.id, active.status, started=False)
        if budget_config is not None:
            status = await budget.breaker_status(uow, now=now, config=budget_config)
            if status.is_open:
                raise BreakerOpenError(status.resets_at)
        extension_id = new_id()
        inserted = (
            await session.execute(
                _INSERT,
                {
                    "id": extension_id,
                    "user": user_id,
                    "base": base_map_id,
                    "parent": concept,
                    "depth": depth,
                    "lease_until": lease_until,
                    "now": now,
                },
            )
        ).first()
        if inserted is None:  # a request in the same moment got there first
            active = (await session.execute(_ACTIVE, scope)).first()
            if active is None:
                raise NotFoundError
            return Started(active.id, active.status, started=False)
        log.info("extension_started", depth=depth)
        return Started(extension_id, "running", started=True)


async def row(session: AsyncSession, extension_id: UUID) -> ExtensionRow | None:
    """The caller's extension (row-level security hides anyone else's), or None."""
    found = (await session.execute(_ROW, {"id": extension_id})).first()
    return None if found is None else ExtensionRow(*found)


async def counts(session: AsyncSession, extension_id: UUID) -> tuple[int, int]:
    """How many concepts and edges an extension added (its nodes and edges, as stored)."""
    found = (await session.execute(_COUNTS, {"id": extension_id})).one()
    return int(found.nodes), int(found.edges)


async def view(session: AsyncSession, user_id: UUID, base_map_id: UUID) -> ExtensionView:
    """What the learner has added to a stored map by finished extensions, in order."""
    params = {"user": user_id, "base": base_map_id}
    nodes = (await session.execute(_VIEW_NODES, params)).all()
    edges = (await session.execute(_VIEW_EDGES, params)).all()
    seen: set[UUID] = set()
    kept: list[ExtensionNode] = []
    for n in nodes:  # a concept two extensions both added is shown once
        if n.node_id in seen:
            continue
        seen.add(n.node_id)
        kept.append(
            ExtensionNode(n.node_id, n.name, n.description, n.depth, n.position, n.concept_id)
        )
    pairs = list(dict.fromkeys((e.src_id, e.dst_id) for e in edges))
    return ExtensionView(tuple(kept), tuple(pairs))


def snapshot_nodes(view_: ExtensionView) -> list[builds.SnapshotNode]:
    """The learner's additions as map nodes, for the snapshot the stream sends."""
    return [
        builds.SnapshotNode(n.id, n.name, n.description, n.depth, n.position) for n in view_.nodes
    ]


@dataclass(frozen=True, slots=True)
class Claim:
    base_map_id: UUID
    parent_concept_id: UUID
    depth: int


async def claim(
    session: AsyncSession, *, extension_id: UUID, token: UUID, lease_until: datetime, now: datetime
) -> Claim | None:
    """Take the extension for this worker. None when it is not running or another worker holds a
    live lease on it. Returns the map and the concept it extends, and the depth asked."""
    found = (
        await session.execute(
            _CLAIM,
            {"id": extension_id, "token": token, "lease_until": lease_until, "now": now},
        )
    ).first()
    if found is None:
        return None
    return Claim(found.base_map_id, found.parent_concept_id, found.depth)


async def held(session: AsyncSession, extension_id: UUID, token: UUID) -> bool:
    return (await session.execute(_HELD, {"id": extension_id, "token": token})).first() is not None


async def release(session: AsyncSession, extension_id: UUID, token: UUID, now: datetime) -> None:
    await session.execute(_RELEASE, {"id": extension_id, "token": token, "now": now})


async def finish(
    session: AsyncSession,
    *,
    extension_id: UUID,
    token: UUID,
    status: Literal["done", "failed"],
    key_kind: Literal["instance", "learner"] | None,
    prompt_id: str | None,
    model: str | None,
    error_code: str | None,
    now: datetime,
) -> bool:
    """Mark the extension done or failed, if this worker still holds it."""
    finished = await session.execute(
        _FINISH,
        {
            "id": extension_id,
            "token": token,
            "status": status,
            "key_kind": key_kind,
            "prompt_id": prompt_id,
            "model": model,
            "error_code": error_code,
            "now": now,
        },
    )
    return finished.first() is not None


async def insert_node(
    session: AsyncSession,
    *,
    extension_id: UUID,
    user_id: UUID,
    node_id: UUID,
    concept_id: UUID | None,
    name: str,
    description: str,
    depth: int,
    position: int,
) -> None:
    await session.execute(
        _NODE,
        {
            "extension": extension_id,
            "node": node_id,
            "user": user_id,
            "concept": concept_id,
            "name": name,
            "description": description,
            "depth": depth,
            "position": position,
        },
    )


async def insert_edge(
    session: AsyncSession, *, extension_id: UUID, user_id: UUID, src: UUID, dst: UUID
) -> None:
    await session.execute(
        _EDGE, {"extension": extension_id, "user": user_id, "src": src, "dst": dst}
    )
