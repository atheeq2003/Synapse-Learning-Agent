"""`config/mastery.yaml`: the mastery weights, loaded once and converted to fixed-point integers.

The file is read at startup (and by the rescore job). Decimals are parsed with `Decimal`, so
`0.6` becomes exactly 600000 parts per million, with no float rounding.
"""

from decimal import Decimal
from functools import lru_cache
from importlib.metadata import version as installed_version
from pathlib import Path
from typing import Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from synapse.learning.core.mastery import DIFFICULTIES, SCALE, SIGNALS, Rules

DEFAULT_FILE: Final = Path(__file__).resolve().parents[4] / "config" / "mastery.yaml"


class MasteryConfigError(ValueError):
    """`config/mastery.yaml` is missing, unreadable or wrong. The message names the problem."""


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    config_version: int = Field(ge=1)
    fsrs_version: str = Field(min_length=1, max_length=32)
    weights: dict[str, Decimal]
    difficulty: dict[str, Decimal]

    @model_validator(mode="after")
    def _names_and_ranges(self) -> "_File":
        if set(self.weights) != SIGNALS:
            raise ValueError(f"weights must name exactly {sorted(SIGNALS)}")
        if set(self.difficulty) != DIFFICULTIES:
            raise ValueError(f"difficulty must name exactly {sorted(DIFFICULTIES)}")
        for value in self.weights.values():
            if not Decimal(0) <= value <= Decimal(1):
                raise ValueError("weights must be between 0 and 1")
        for value in self.difficulty.values():
            if not Decimal(0) <= value <= Decimal(2):
                raise ValueError("difficulty multipliers must be between 0 and 2")
        return self

    @model_validator(mode="after")
    def _fsrs_is_the_installed_one(self) -> "_File":
        installed = installed_version("fsrs")
        if installed != self.fsrs_version and not installed.startswith(f"{self.fsrs_version}."):
            raise ValueError(f"fsrs_version is {self.fsrs_version} but fsrs {installed} is used")
        return self


def _ppm(value: Decimal) -> int:
    """Exact conversion of a decimal in [0, 1] to parts per million."""
    scaled = value * SCALE
    if scaled != scaled.to_integral_value():
        raise ValueError(f"{value} has more than six decimal places")
    return int(scaled)


def parse(raw: object) -> Rules:
    """Validate the parsed YAML and build the rules. Raises `MasteryConfigError`."""
    try:
        data = _File.model_validate(raw)
        weights = {name: _ppm(value) for name, value in data.weights.items()}
        difficulty = {name: _ppm(value) for name, value in data.difficulty.items()}
        version = f"{data.config_version}+fsrs-{data.fsrs_version}"
        return Rules(version=version, weights=weights, difficulty=difficulty)
    except (ValidationError, ValueError) as error:
        raise MasteryConfigError(f"config/mastery.yaml is wrong: {error}") from error


def load(path: Path = DEFAULT_FILE) -> Rules:
    """Read and validate one mastery file. Raises `MasteryConfigError` on any problem."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise MasteryConfigError(f"{path.name} is missing or unreadable") from error
    return parse(raw)


@lru_cache(maxsize=1)
def current() -> Rules:
    """The rules from the committed file, loaded once per process."""
    return load()
