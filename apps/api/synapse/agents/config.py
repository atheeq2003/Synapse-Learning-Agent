"""`config/agents.yaml`: the limits of each specialist and of a run, read once at startup."""

from pathlib import Path
from typing import Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from synapse.agents.core.limits import SPECIALISTS, AgentLimits, RunLimits, SpecialistLimits
from synapse.agents.errors import AgentsConfigError

DEFAULT_FILE: Final = Path(__file__).resolve().parents[4] / "config" / "agents.yaml"


class _Specialist(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    max_steps: int = Field(gt=0)
    max_tool_calls: int = Field(gt=0)
    max_result_chars: int = Field(gt=0)


class _Specialists(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    map: _Specialist
    tutor: _Specialist
    planner: _Specialist


class _Run(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    max_cost_musd: int = Field(gt=0)
    deadline_seconds: int = Field(gt=0)
    max_runs_per_day: int = Field(gt=0)


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run: _Run
    specialists: _Specialists


def load_agents_config(path: Path | str | None = None) -> AgentLimits:
    """Read the limits file. Any mistake raises `AgentsConfigError` with a one-line message."""
    target = Path(path) if path else DEFAULT_FILE
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise AgentsConfigError(
            f"Cannot read the agents file {target.name}: {type(error).__name__}"
        ) from None
    try:
        parsed = _File.model_validate(raw)
    except ValidationError as error:
        # Field paths only: an input value could be a learner's text.
        places = sorted({".".join(str(part) for part in e["loc"]) for e in error.errors()})
        raise AgentsConfigError(
            f"The agents file {target.name} is invalid at {', '.join(places) or 'the top level'}"
        ) from None
    specialists = {
        name: SpecialistLimits(**getattr(parsed.specialists, name).model_dump())
        for name in SPECIALISTS
    }
    return AgentLimits(run=RunLimits(**parsed.run.model_dump()), specialists=specialists)
