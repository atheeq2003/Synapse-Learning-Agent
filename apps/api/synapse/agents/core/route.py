"""The route table and the reading of the supervisor's answer. Pure: no model, no clock, no I/O.

A route is a chain of specialists in a fixed legal order (`ROUTE_ORDER`): any non-empty chain of at
most `MAX_CHAIN` specialists that keeps that order is legal, so `map`, `map,tutor` and
`map,planner,tutor` are; `tutor,map` and a repeated name are not. The supervisor's answer is one
JSON object with a single key, `route`. Anything else (a name outside the list, a route out of
order, an extra key, text that is not JSON) is not a route, and the run ends `unroutable`.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from synapse.agents.core.stops import StopReason

ROUTE_ORDER: Final = ("map", "planner", "tutor")
MAX_CHAIN: Final = 3
LEGAL_ROUTES: Final = frozenset(
    chain for size in range(1, MAX_CHAIN + 1) for chain in combinations(ROUTE_ORDER, size)
)
# The plain message a learner gets when no specialist fits. Fixed text, never the model's words.
UNROUTABLE_TEXT: Final = "I can't help with that here."


class SupervisorAnswer(BaseModel):
    """The supervisor's one JSON answer. No other key is allowed: a state, a limit or a tool list
    in the answer is not a route, so the whole answer is refused."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    route: list[str] = Field(max_length=MAX_CHAIN)


@dataclass(frozen=True)
class RouteDecision:
    """What the supervisor decided. `route` is empty when nothing fits. `stop` is set when the
    supervisor could not answer at all (an open breaker, a spent budget, a provider error): the run
    ends with it and no specialist runs. `answered` says a model answer was read, so its cost is
    recorded on the run as a step."""

    route: tuple[str, ...] = ()
    stop: StopReason | None = None
    answered: bool = False
    cost_musd: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


def checked_route(names: Sequence[str]) -> tuple[str, ...]:
    """The route when it is a legal chain, else `()` (which reads as unroutable)."""
    chain = tuple(names)
    return chain if chain in LEGAL_ROUTES else ()


def parse_answer(text: str) -> tuple[str, ...]:
    """The route in the supervisor's answer, or `()` when the answer is not one legal route."""
    try:
        answer = SupervisorAnswer.model_validate_json(text)
    except ValidationError:
        return ()
    return checked_route(answer.route)
