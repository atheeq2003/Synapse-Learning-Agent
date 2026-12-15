"""Events a run puts on its Redis Stream, and the server-sent frames that carry them.

Every event carries `v: 1`. A run names its specialists by their closed names (`map`, `tutor`,
`planner`); result text is the model's answer, bounded in size. Stream entries are written from
these models and read back through `parse_event`, so a malformed entry is skipped, never sent.
"""

import re
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from synapse.agents.core.stops import StopReason

EVENT_VERSION: Final = 1
STREAM_PREFIX: Final = "syn:agentrun:"
FIRST_ENTRY: Final = "0-0"
_ENTRY_ID: Final = r"^[0-9]{1,20}-[0-9]{1,20}$"
_MAX_PART: Final = 2**64 - 1
TEXT_CHARS: Final = 4000

SpecialistName = Literal["map", "tutor", "planner"]


def stream_key(run_id: UUID) -> str:
    return f"{STREAM_PREFIX}{run_id}"


def request_key(run_id: UUID) -> str:
    """Where the request text waits between the start and the worker (never the database)."""
    return f"{STREAM_PREFIX}{run_id}:request"


class _Event(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    v: Literal[1] = EVENT_VERSION


class AgentRoute(_Event):
    type: Literal["agent.route"] = "agent.route"
    route: list[Literal["map", "tutor", "planner"]] = Field(max_length=3)


class AgentStep(_Event):
    type: Literal["agent.step"] = "agent.step"
    specialist: SpecialistName
    step: int = Field(ge=1)
    cost_musd: int = Field(ge=0)


class AgentTool(_Event):
    type: Literal["agent.tool"] = "agent.tool"
    specialist: SpecialistName
    step: int = Field(ge=1)
    tool: str = Field(min_length=1, max_length=64)
    result_chars: int = Field(ge=0)


class AgentPartial(_Event):
    type: Literal["agent.partial"] = "agent.partial"
    specialist: SpecialistName
    text: str = Field(max_length=TEXT_CHARS)


class AgentResult(_Event):
    type: Literal["agent.result"] = "agent.result"
    specialist: SpecialistName
    text: str = Field(max_length=TEXT_CHARS)


class AgentStopped(_Event):
    """The end of a run. `message` is set only for `unroutable`: no specialist ran, so the plain
    sentence the learner reads travels here (every other answer travels as a result)."""

    type: Literal["agent.stopped"] = "agent.stopped"
    stop_reason: StopReason
    cancelled: bool
    steps: int = Field(ge=0)
    message: str | None = Field(default=None, max_length=TEXT_CHARS)


AgentEvent = Annotated[
    AgentRoute | AgentStep | AgentTool | AgentPartial | AgentResult | AgentStopped,
    Field(discriminator="type"),
]
EVENT_MODELS: Final = (AgentRoute, AgentStep, AgentTool, AgentPartial, AgentResult, AgentStopped)
_EVENT: Final[TypeAdapter[AgentEvent]] = TypeAdapter(AgentEvent)


def encode(event: _Event) -> str:
    """One event as the one-line JSON a stream entry or a `data:` line carries."""
    return event.model_dump_json()


def parse_event(data: str) -> AgentEvent:
    """Read one stored event body; raises `ValidationError` for anything that is not one."""
    return _EVENT.validate_json(data)


def frame(event: str, data: str, entry_id: str | None = None) -> str:
    """One server-sent event: `id` (when it came from Redis), `event` and one `data` line."""
    if any("\n" in field or "\r" in field for field in (data, event, entry_id or "")):
        raise ValueError("a frame field is one line")
    head = f"id: {entry_id}\n" if entry_id is not None else ""
    return f"{head}event: {event}\ndata: {data}\n\n"


def comment(text: str) -> str:
    """A line the browser ignores; it keeps a quiet connection open through proxies."""
    if "\n" in text or "\r" in text:
        raise ValueError("a comment is one line")
    return f": {text}\n\n"


def parse_last_event_id(value: str | None) -> str | None:
    """The entry id to resume after, or None when the header is absent or not an entry id."""
    if value is None:
        return None
    value = value.strip()
    if not re.match(_ENTRY_ID, value):
        return None
    return value if all(int(part) <= _MAX_PART for part in value.split("-")) else None
