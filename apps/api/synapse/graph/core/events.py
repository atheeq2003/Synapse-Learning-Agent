"""Events a map build puts on its Redis Stream. Every event carries `v: 1`.

While a build runs, nodes have no concept id yet (concepts reach the map only when it commits),
so events name nodes by `ref`, the normalised name. `map.done` carries the committed base map id.
"""

from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

EVENT_VERSION: Final = 1
STREAM_PREFIX: Final = "syn:mapbuild:"


def stream_key(build_id: UUID) -> str:
    return f"{STREAM_PREFIX}{build_id}"


class _Event(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    v: Literal[1] = EVENT_VERSION


class MapNode(_Event):
    type: Literal["map.node"] = "map.node"
    ref: str
    name: str
    description: str
    depth: int = Field(ge=0)


class MapEdge(_Event):
    type: Literal["map.edge"] = "map.edge"
    src: str  # ref of the prerequisite
    dst: str  # ref of the concept it is a prerequisite of
    edge_type: Literal["prerequisite_of"] = "prerequisite_of"


class MapProgress(_Event):
    type: Literal["map.progress"] = "map.progress"
    nodes: int = Field(ge=0)
    edges: int = Field(ge=0)


class DroppedEdge(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    src: str
    dst: str
    reason: Literal["cycle"]


class MapDone(_Event):
    type: Literal["map.done"] = "map.done"
    base_map_id: UUID
    nodes: int = Field(ge=0)
    edges: int = Field(ge=0)
    dropped_edges: list[DroppedEdge]


FailureCode = Literal[
    "generation_failed", "lease_expired", "lease_lost", "breaker_open", "budget_exceeded"
]


class MapFailed(_Event):
    type: Literal["map.failed"] = "map.failed"
    code: FailureCode


MapEvent = MapNode | MapEdge | MapProgress | MapDone | MapFailed


def fields(event: MapEvent) -> dict[str, str]:
    """The flat string fields stored as one stream entry: the type and the JSON body."""
    return {"type": event.type, "data": event.model_dump_json()}
