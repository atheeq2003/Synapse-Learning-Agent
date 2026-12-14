"""The agent limits as plain data. Values are read from `config/agents.yaml` by `agents.config`.

Pure: no file, no clock. A run's cost is in micro-USD, like the budget module's figures.
"""

from dataclasses import dataclass
from typing import Final

SPECIALISTS: Final[tuple[str, ...]] = ("map", "tutor", "planner")
# Three refused steps in a row (an unknown tool, or arguments that do not parse) end the run.
REFUSALS_IN_A_ROW: Final = 3


@dataclass(frozen=True)
class SpecialistLimits:
    max_steps: int
    max_tool_calls: int
    max_result_chars: int


@dataclass(frozen=True)
class RunLimits:
    max_cost_musd: int
    deadline_seconds: int
    max_runs_per_day: int


@dataclass(frozen=True)
class AgentLimits:
    run: RunLimits
    # One entry per specialist in SPECIALISTS.
    specialists: dict[str, SpecialistLimits]

    def for_specialist(self, name: str) -> SpecialistLimits:
        return self.specialists[name]
