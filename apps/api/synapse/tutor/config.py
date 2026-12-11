"""`config/relate.yaml`: the relevance threshold and limits for relate anchors, loaded once.

The file is read on first use and cached. A bad file raises `RelateConfigError` naming the problem.
"""

from functools import lru_cache
from pathlib import Path
from typing import Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

DEFAULT_FILE: Final = Path(__file__).resolve().parents[4] / "config" / "relate.yaml"


class RelateConfigError(ValueError):
    """`config/relate.yaml` is missing, unreadable or wrong. The message names the problem."""


class RelateConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    config_version: int = Field(ge=1)
    similarity_threshold: float = Field(ge=0.0, le=1.0)
    embedding_neighbours: int = Field(ge=1, le=50)
    min_learned: int = Field(ge=0, le=100)
    # The judge's lowest acceptable score (0 to 1) on each rubric line before a bridge is used.
    judge_threshold: float = Field(ge=0.0, le=1.0)
    # Retries with the next candidate after a failed judge. At most two; attempts are retries + 1.
    judge_retries: int = Field(ge=0, le=2)
    # Steps the relate planner graph may take. A run uses about 4 steps per attempt.
    recursion_limit: int = Field(ge=5, le=100)
    # A plan job that stops making progress for this long may be taken over by another run.
    lease_seconds: int = Field(ge=30, le=3600)


def parse(raw: object) -> RelateConfig:
    try:
        return RelateConfig.model_validate(raw)
    except ValidationError as error:
        raise RelateConfigError(f"config/relate.yaml is wrong: {error}") from error


def load(path: Path = DEFAULT_FILE) -> RelateConfig:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise RelateConfigError(f"{path.name} is missing or unreadable") from error
    return parse(raw)


@lru_cache(maxsize=1)
def get() -> RelateConfig:
    return load()
