"""Events a map build puts on its Redis Stream. Every event carries `v: 1`.

While a build runs, nodes have no concept id yet (concepts reach the map only when it commits),
so events name nodes by `ref`, the normalised name. `map.done` carries the committed base map id.
"""

from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

EVENT_VERSION: Final = 1
STREAM_PREFIX: Final = "syn:mapbuild:"


EXTENSION_STREAM_PREFIX: Final = "syn:mapextend:"


def stream_key(build_id: UUID) -> str:
    return f"{STREAM_PREFIX}{build_id}"


def extension_stream_key(extension_id: UUID) -> str:
    """The Redis Stream an extension's events go to (same events as a base-map build)."""
    return f"{EXTENSION_STREAM_PREFIX}{extension_id}"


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
    "generation_failed",
    "lease_expired",
    "lease_lost",
    "breaker_open",
    "budget_exceeded",
    "not_started",
]


class MapFailed(_Event):
    type: Literal["map.failed"] = "map.failed"
    code: FailureCode


class MapReset(_Event):
    """Drop every node and edge shown so far: a snapshot from Postgres follows."""

    type: Literal["map.reset"] = "map.reset"


class MapPath(_Event):
    """The learning path as node refs in study order, prerequisites first. The root is not on it."""

    type: Literal["map.path"] = "map.path"
    order: list[str]


class NodeState(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ref: str
    concept_id: UUID  # what the learner's actions on this node send ("I know this", checks)
    state: Literal["unknown", "learning", "fading", "learned"]
    visible: bool  # false: hidden because it is learned, or deeper than the shown depth
    revealable: bool = (
        False  # hidden because it is Learned (within the shown depth): Reveal shows it
    )
    misconception: bool = False  # an open misconception flag is on this concept
    score: float | None = None  # 0 to 1; null when there is none to show


class MapStates(_Event):
    """The learner's state for every node and how many Learned concepts they can reveal. It is
    sent once the map is stored, before `map.done`; the web app only renders it."""

    type: Literal["map.states"] = "map.states"
    nodes: list[NodeState]
    known_hidden: int = Field(ge=0)


MapEvent = MapNode | MapEdge | MapProgress | MapStates | MapPath | MapReset | MapDone | MapFailed
EVENT_MODELS: Final = (
    MapNode,
    MapEdge,
    MapProgress,
    MapStates,
    MapPath,
    MapReset,
    MapDone,
    MapFailed,
)
_EVENT: Final[TypeAdapter[MapEvent]] = TypeAdapter(Annotated[MapEvent, Field(discriminator="type")])


def parse_event(data: str) -> MapEvent:
    """Read one stored event body; raises `ValidationError` for anything that is not one."""
    return _EVENT.validate_json(data)


def fields(event: MapEvent) -> dict[str, str]:
    """The flat string fields stored as one stream entry: the type and the JSON body."""
    return {"type": event.type, "data": event.model_dump_json()}
