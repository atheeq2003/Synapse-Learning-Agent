"""`config/budgets.yaml`: the plans' monthly limits and how reservations are sized."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from synapse.budget.core.rules import Knobs
from synapse.budget.errors import BudgetConfigError

DEFAULT_FILE: Final = Path(__file__).resolve().parents[4] / "config" / "budgets.yaml"
USER_PLAN: Final = "free"  # every user is on it until paid plans exist
INSTANCE_PLAN: Final = "instance"


class _Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    monthly_micro_usd: int = Field(ge=0)
    # Past this spend the plan's `large` calls run in reduced mode instead of stopping. Unset: no
    # soft cap, and the plan's limit is the only stop.
    soft_cap_micro_usd: int | None = Field(default=None, gt=0)


class _Reservation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    output_cap_tokens: int = Field(gt=0)
    seconds: int = Field(gt=0)
    chars_per_token: int = Field(gt=0)


class _Breaker(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    daily_micro_usd: int = Field(gt=0)


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    plans: dict[str, _Plan]
    reservation: _Reservation
    breaker: _Breaker
    new_maps_per_day: int = Field(ge=0)


@dataclass(frozen=True)
class BudgetConfig:
    limits: dict[str, int]
    knobs: Knobs
    # The instance's daily spend limit (an operator's `set-limit` overrides it) and how many new
    # uncached maps one user may start a day.
    breaker_daily_micro_usd: int = 10_000_000
    new_maps_per_day: int = 3
    # Only the plans that have a soft cap.
    soft_caps: dict[str, int] = field(default_factory=dict)

    def limit(self, plan: str) -> int:
        try:
            return self.limits[plan]
        except KeyError:
            raise BudgetConfigError(f"no plan {plan}") from None

    def soft_cap(self, plan: str) -> int | None:
        return self.soft_caps.get(plan)


def load_budget_config(path: Path | str | None = None) -> BudgetConfig:
    target = Path(path) if path else DEFAULT_FILE
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise BudgetConfigError(
            f"Cannot read the budgets file {target.name}: {type(error).__name__}"
        ) from None
    try:
        parsed = _File.model_validate(raw)
    except ValidationError as error:
        places = ", ".join(".".join(str(part) for part in e["loc"]) for e in error.errors())
        raise BudgetConfigError(f"{target.name}: invalid at {places or 'top level'}") from None
    missing = [name for name in (USER_PLAN, INSTANCE_PLAN) if name not in parsed.plans]
    if missing:
        raise BudgetConfigError(f"{target.name}: no plan {', '.join(missing)}")
    too_high = [
        name
        for name, plan in parsed.plans.items()
        if plan.soft_cap_micro_usd is not None and plan.soft_cap_micro_usd >= plan.monthly_micro_usd
    ]
    if too_high:
        raise BudgetConfigError(
            f"{target.name}: soft_cap_micro_usd must be below monthly_micro_usd in "
            f"{', '.join(too_high)}"
        )
    return BudgetConfig(
        limits={name: plan.monthly_micro_usd for name, plan in parsed.plans.items()},
        soft_caps={
            name: plan.soft_cap_micro_usd
            for name, plan in parsed.plans.items()
            if plan.soft_cap_micro_usd is not None
        },
        knobs=Knobs(
            output_cap_tokens=parsed.reservation.output_cap_tokens,
            reservation_seconds=parsed.reservation.seconds,
            chars_per_token=parsed.reservation.chars_per_token,
        ),
        breaker_daily_micro_usd=parsed.breaker.daily_micro_usd,
        new_maps_per_day=parsed.new_maps_per_day,
    )
