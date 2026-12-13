"""`GET /v1/usage`: how much of this month's LLM budget the signed-in user has used."""

from datetime import UTC, date, datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel

from synapse.budget import service
from synapse.budget.config import BudgetConfig
from synapse.budget.core.rules import month_start, next_reset
from synapse.http.client import SIGNED_IN_LIMIT
from synapse.http.effects import effects
from synapse.http.session import CurrentSession
from synapse.platform.settings import Settings

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])


class Usage(BaseModel):
    """Whole micro-USD (1_000_000 = $1). `limit_micro_usd` is null when this instance runs no
    budgets (self-host), and then `used_micro_usd` is 0."""

    used_micro_usd: int
    limit_micro_usd: int | None
    resets_on: date
    # True past the plan's soft cap: `large` calls run in reduced mode until `resets_on`.
    reduced: bool = False


@router.get("/usage", openapi_extra=effects("read"))
async def get_usage(request: Request, principal: CurrentSession) -> Usage:
    """This month's spend against the plan's limit, and the date it resets (UTC)."""
    settings: Settings = request.app.state.settings
    config: BudgetConfig = request.app.state.budget_config
    now = datetime.now(UTC)
    if not settings.flags().budgets:
        return Usage(
            used_micro_usd=0,
            limit_micro_usd=None,
            resets_on=next_reset(month_start(now)),
            reduced=False,
        )
    found = await service.usage(principal.uow, now=now, config=config)
    return Usage(
        used_micro_usd=found.used_micro_usd,
        limit_micro_usd=found.limit_micro_usd,
        resets_on=found.resets_on,
        reduced=found.reduced,
    )
