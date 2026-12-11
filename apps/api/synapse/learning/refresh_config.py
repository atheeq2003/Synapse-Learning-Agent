"""`config/refresh.yaml`: the mastery level below which a learned prerequisite is offered for a
refresh, loaded once and converted to parts per million (the scale of mastery).

The file is read on first use and cached. A bad file raises `RefreshConfigError` naming the problem.
"""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from synapse.learning.core.mastery import SCALE

DEFAULT_FILE: Final = Path(__file__).resolve().parents[4] / "config" / "refresh.yaml"


class RefreshConfigError(ValueError):
    """`config/refresh.yaml` is missing, unreadable or wrong. The message names the problem."""


class RefreshConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    config_version: int = Field(ge=1)
    mastery_below: Decimal = Field(ge=Decimal(0), le=Decimal(1))

    @property
    def threshold(self) -> int:
        """`mastery_below` in parts per million, exact (no float rounding)."""
        return int(self.mastery_below * SCALE)


def parse(raw: object) -> RefreshConfig:
    try:
        return RefreshConfig.model_validate(raw)
    except ValidationError as error:
        raise RefreshConfigError(f"config/refresh.yaml is wrong: {error}") from error


def load(path: Path = DEFAULT_FILE) -> RefreshConfig:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise RefreshConfigError(f"{path.name} is missing or unreadable") from error
    return parse(raw)


@lru_cache(maxsize=1)
def get() -> RefreshConfig:
    return load()
