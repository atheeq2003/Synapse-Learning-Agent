"""Role map (`config/llm.yaml`) and price table (`config/prices.yaml`), loaded once at startup."""

from pathlib import Path
from typing import Final, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from synapse.platform.llm.errors import LlmConfigError

Role = Literal["large", "small"]
Provider = Literal["anthropic", "fixture"]
ROLES: Final[tuple[Role, ...]] = ("large", "small")
CONFIG_DIR: Final = Path(__file__).resolve().parents[5] / "config"
DEFAULT_ROLES_FILE: Final = CONFIG_DIR / "llm.yaml"
DEFAULT_PRICES_FILE: Final = CONFIG_DIR / "prices.yaml"
# The recorded replies the `fixture` provider answers from (one file per prompt id).
FIXTURE_REPLIES_DIR: Final = CONFIG_DIR / "llm-fixtures"
FIXTURE_MODEL: Final = "fixture"


class RoleSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: Provider
    model: str = Field(min_length=1)
    # Whether this model can make tool calls (a tool step). A model set to false is refused one.
    tool_use: bool = True


class ReducedProfile(RoleSpec):
    """Reduced mode (past a plan's soft cap): the `large` role runs on this model instead, answers
    are capped at `max_output_tokens`, and the messages a caller passes are cut to the last
    `max_history_messages`."""

    max_output_tokens: int = Field(ge=1)
    max_history_messages: int = Field(ge=1)


class Price(BaseModel):
    """Whole micro-USD per million tokens."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    input_per_mtok: int = Field(ge=0)
    output_per_mtok: int = Field(ge=0)


class LlmConfig(BaseModel):
    """What each role runs on, and what each model costs."""

    model_config = ConfigDict(frozen=True)

    roles: dict[Role, RoleSpec]
    prices: dict[str, Price]
    # Unset: this instance has no reduced mode, and a `large` call is never remapped.
    reduced: ReducedProfile | None = None

    def spec(self, role: Role) -> RoleSpec:
        return self.roles[role]

    def price(self, model: str) -> Price:
        try:
            return self.prices[model]
        except KeyError:
            raise LlmConfigError(f"no price for model {model}") from None


class _RolesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    roles: dict[Role, RoleSpec]
    reduced: ReducedProfile | None = None


class _PricesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    models: dict[str, Price]


def with_fixture_roles(config: LlmConfig) -> LlmConfig:
    """Every role on the `fixture` provider, at no cost, answered from the recordings."""
    spec = RoleSpec(provider="fixture", model=FIXTURE_MODEL)
    prices = {**config.prices, FIXTURE_MODEL: Price(input_per_mtok=0, output_per_mtok=0)}
    reduced = None
    if config.reduced is not None:
        reduced = ReducedProfile(
            provider="fixture",
            model=FIXTURE_MODEL,
            max_output_tokens=config.reduced.max_output_tokens,
            max_history_messages=config.reduced.max_history_messages,
        )
    return LlmConfig(roles={role: spec for role in ROLES}, prices=prices, reduced=reduced)


def load_llm_config(
    roles_file: Path = DEFAULT_ROLES_FILE, prices_file: Path = DEFAULT_PRICES_FILE
) -> LlmConfig:
    """Read both files. Every role needs a model, and every model a price."""
    parsed = _read(roles_file, _RolesFile)
    roles = parsed.roles
    prices = _read(prices_file, _PricesFile).models
    missing = [role for role in ROLES if role not in roles]
    if missing:
        raise LlmConfigError(f"{roles_file.name}: no entry for role {', '.join(missing)}")
    used = {spec.model for spec in roles.values()}
    if parsed.reduced is not None:
        used.add(parsed.reduced.model)
    unpriced = sorted(used - prices.keys())
    if unpriced:
        raise LlmConfigError(f"{prices_file.name}: no price for model {', '.join(unpriced)}")
    return LlmConfig(roles=roles, prices=prices, reduced=parsed.reduced)


def _read[T: BaseModel](path: Path, model: type[T]) -> T:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        raise LlmConfigError(f"{path.name}: cannot read it") from None
    try:
        return model.model_validate(raw)
    except ValidationError as error:
        places = ", ".join(".".join(str(part) for part in e["loc"]) for e in error.errors())
        raise LlmConfigError(f"{path.name}: invalid at {places or 'top level'}") from None
