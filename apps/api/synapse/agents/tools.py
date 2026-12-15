"""The read-only tool registry. Every tool wraps a public service function of another module.

A tool takes an argument model (parsed with Pydantic; anything unexpected is refused), runs in the
caller's user-scoped unit of work, and returns ids and names only, capped in size. No tool writes:
evidence still arrives only through `learning.service.record_evidence`, and a proposal is stored by
its owning module after that module's checks.

Results are serialised with `<`, `>` and `&` escaped, so a result can never close the quoted data
block it is placed in (see `runner.py`).
"""

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from synapse.agents.core.loop import clip_result
from synapse.graph import service as graph
from synapse.learning import service as learning
from synapse.memory import service as memory
from synapse.platform.db import UnitOfWork
from synapse.platform.llm.steps import ToolSpec
from synapse.tutor import service as tutor

# Caps on how many items one tool returns. The result size cap in `agents.yaml` applies on top.
MAX_ITEMS: Final = 20
MAX_MAP_CONCEPTS: Final = 60
SEARCH_CHARS: Final = 80
SEED_MAX: Final = 2**31 - 1


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ConceptArguments(ToolArguments):
    concept_id: UUID


class SearchArguments(ToolArguments):
    query: str = Field(min_length=1, max_length=SEARCH_CHARS)


class MapArguments(ToolArguments):
    topic_id: UUID


class CycleArguments(ToolArguments):
    source_id: UUID
    target_id: UUID


class DueArguments(ToolArguments):
    limit: int = Field(default=10, ge=1, le=MAX_ITEMS)


class QuestionArguments(ToolArguments):
    concept_id: UUID
    seed: int = Field(default=0, ge=0, le=SEED_MAX)


@dataclass(frozen=True, slots=True)
class ToolContext:
    """What a tool may use: the caller's user-scoped unit of work and the time of the call."""

    uow: UnitOfWork
    now: datetime


Handler = Callable[[ToolContext, Any], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    arguments: type[ToolArguments]
    handler: Handler

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.arguments.model_json_schema())


def _id(concept_id: UUID) -> str:
    return str(concept_id)


async def _named(ctx: ToolContext, ids: Sequence[UUID]) -> list[dict[str, str]]:
    names = await graph.concept_names(ctx.uow.session, ids)
    return [{"id": _id(i), "name": names[i]} for i in ids if i in names]


async def _prerequisite_states(ctx: ToolContext, args: ConceptArguments) -> dict[str, Any]:
    edges = await graph.direct_edges_of(ctx.uow.session, args.concept_id)
    ids = edges.prerequisites[:MAX_ITEMS]
    states = await learning.states_for(ctx.uow, ids, now=ctx.now) if ids else {}
    names = await graph.concept_names(ctx.uow.session, ids)
    return {
        "concepts": [
            {"id": _id(i), "name": names[i], "state": str(states[i])} for i in ids if i in names
        ],
    }


async def _misconceptions(ctx: ToolContext, args: ConceptArguments) -> dict[str, Any]:
    edges = await graph.direct_edges_of(ctx.uow.session, args.concept_id)
    ids = edges.prerequisites[:MAX_ITEMS]
    flags = await learning.open_misconceptions(ctx.uow, ids) if ids else {}
    names = await graph.concept_names(ctx.uow.session, ids)
    return {
        "concepts": [
            {"id": _id(i), "name": names[i], "open": len(flags[i])}
            for i in ids
            if i in names and flags.get(i)
        ],
    }


async def _search(ctx: ToolContext, args: SearchArguments) -> dict[str, Any]:
    found = await graph.search_concepts(ctx.uow.session, args.query, limit=MAX_ITEMS)
    return {"concepts": [{"id": _id(i), "name": name} for i, name in found]}


async def _edges(ctx: ToolContext, args: ConceptArguments) -> dict[str, Any]:
    edges = await graph.direct_edges_of(ctx.uow.session, args.concept_id)
    prerequisites = edges.prerequisites[:MAX_ITEMS]
    dependents = edges.dependents[:MAX_ITEMS]
    names = await graph.concept_names(ctx.uow.session, [*prerequisites, *dependents])
    return {
        "prerequisites": [{"id": _id(i), "name": names[i]} for i in prerequisites if i in names],
        "dependents": [{"id": _id(i), "name": names[i]} for i in dependents if i in names],
    }


async def _base_map(ctx: ToolContext, args: MapArguments) -> dict[str, Any]:
    topic = await graph.topic_map(ctx.uow.session, args.topic_id, ctx.uow.scope.user_id)
    if topic is None:
        return {"built": False, "concepts": []}
    nodes = sorted(topic.nodes, key=lambda node: node.position)[:MAX_MAP_CONCEPTS]
    return {
        "built": True,
        "root": {"id": _id(topic.root_id)},
        "concepts": [{"id": _id(node.id), "name": node.name} for node in nodes],
    }


async def _cycle(ctx: ToolContext, args: CycleArguments) -> dict[str, Any]:
    closes = await graph.would_close_prerequisite_cycle(
        ctx.uow.session, args.source_id, args.target_id
    )
    return {"closes_cycle": closes}


async def _notes(ctx: ToolContext, args: ConceptArguments) -> dict[str, Any]:
    notes = await memory.notes_for(ctx.uow, args.concept_id)
    return {"notes": [{"id": _id(note.id)} for note in notes[:MAX_ITEMS]]}


async def _due(ctx: ToolContext, args: DueArguments) -> dict[str, Any]:
    ids = await learning.due_concepts(ctx.uow, now=ctx.now, limit=args.limit)
    return {"concepts": await _named(ctx, ids)}


async def _question(ctx: ToolContext, args: QuestionArguments) -> dict[str, Any]:
    picked = await learning.checked_question(ctx.uow, concept_id=args.concept_id, seed=args.seed)
    if picked is None:
        return {"question": None}
    return {"question": {"id": _id(picked.question_id), "level": picked.level}}


async def _relate(ctx: ToolContext, args: ConceptArguments) -> dict[str, Any]:
    candidates = await tutor.relate_candidates(ctx.uow, args.concept_id, now=ctx.now)
    ids = [candidate.concept_id for candidate in candidates[:MAX_ITEMS]]
    return {"candidates": await _named(ctx, ids)}


TOOLS: Final[tuple[Tool, ...]] = (
    Tool(
        "prerequisite_states",
        "The direct prerequisites of a concept, each with the learner's state of it.",
        ConceptArguments,
        _prerequisite_states,
    ),
    Tool(
        "open_misconceptions",
        "The direct prerequisites of a concept that have an open misconception, with how many"
        " are open. Ids and names only.",
        ConceptArguments,
        _misconceptions,
    ),
    Tool(
        "search_concepts",
        "Shared concepts whose name contains the query text. Ids and names only.",
        SearchArguments,
        _search,
    ),
    Tool(
        "read_edges",
        "The direct prerequisites and direct dependents of a concept. Ids and names only.",
        ConceptArguments,
        _edges,
    ),
    Tool(
        "read_base_map",
        "The concepts of one of the learner's topics, in map order. Ids and names only.",
        MapArguments,
        _base_map,
    ),
    Tool(
        "check_cycle",
        "Whether making the source concept a prerequisite of the target would close a loop.",
        CycleArguments,
        _cycle,
    ),
    Tool(
        "concept_notes",
        "The ids of the learner's memory notes on a concept. No note text.",
        ConceptArguments,
        _notes,
    ),
    Tool(
        "due_reviews",
        "The concepts with a review due now, most overdue first. Ids and names only.",
        DueArguments,
        _due,
    ),
    Tool(
        "checked_question",
        "The id and level of one checked question for a concept. No stem, no key.",
        QuestionArguments,
        _question,
    ),
    Tool(
        "find_relate_candidates",
        "Familiar concepts the learner can build an explanation of a concept on. Ids and names.",
        ConceptArguments,
        _relate,
    ),
)
_BY_NAME: Final[Mapping[str, Tool]] = {tool.name: tool for tool in TOOLS}


def tool_named(name: str) -> Tool | None:
    """The registered tool with this name, or None. A name the model made up is None."""
    return _BY_NAME.get(name)


def specs_for(tools: Sequence[Tool]) -> tuple[ToolSpec, ...]:
    """The closed tool list a step offers: one spec per tool, names unique."""
    names = [tool.name for tool in tools]
    if not names:
        raise ValueError("a tool list needs at least one tool")
    if len(set(names)) != len(names):
        raise ValueError("tool names must be unique")
    return tuple(tool.spec() for tool in tools)


def parse_arguments(tool: Tool, raw: Mapping[str, Any]) -> ToolArguments:
    """The model's arguments as the tool's argument model. Raises `ValidationError` on any
    unexpected or malformed field; the caller refuses the step."""
    return tool.arguments.model_validate(dict(raw))


def serialise(value: Mapping[str, Any]) -> str:
    """Compact JSON with `<`, `>` and `&` escaped as unicode escapes (still valid JSON)."""
    text = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


async def execute(tool: Tool, args: ToolArguments, ctx: ToolContext, *, max_chars: int) -> str:
    """Run one tool and return its result as JSON text no longer than `max_chars`. Domain errors
    propagate for the caller to refuse the step."""
    value = await tool.handler(ctx, args)
    return clip_result(serialise(value), max_chars)
