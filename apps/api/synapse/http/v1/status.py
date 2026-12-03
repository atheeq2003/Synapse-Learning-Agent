"""`GET /v1/status`: whether the instance's daily spend breaker is open, for the web banner."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel

from synapse.budget import service
from synapse.budget.config import BudgetConfig
from synapse.budget.core.rules import day_start, next_day
from synapse.http.client import Limit, rate_limited
from synapse.http.effects import effects
from synapse.platform.db import Database
from synapse.platform.llm.budget import INSTANCE_ACCOUNT
from synapse.platform.settings import Settings

router = APIRouter()


class Status(BaseModel):
    """`breaker_open` is true while uncached LLM calls on the instance key are stopped.
    `resets_at` is when the day's spend starts again from zero (the next UTC midnight)."""

    breaker_open: bool
    resets_at: datetime


@router.get("/status", openapi_extra=effects("read"))
async def get_status(
    request: Request,
    response: Response,
    _limit: Annotated[Limit, Depends(rate_limited("status"))],
) -> Status:
    """No sign-in needed and no user data: the same answer for everyone, so it may be cached
    briefly by the browser."""
    response.headers["Cache-Control"] = "public, max-age=15"
    settings: Settings = request.app.state.settings
    now = datetime.now(UTC)
    if not settings.flags().budgets:
        return Status(breaker_open=False, resets_at=next_day(day_start(now)))
    database: Database = request.app.state.database
    config: BudgetConfig = request.app.state.budget_config
    async with database.user_tx(INSTANCE_ACCOUNT) as uow:  # the day totals have no owner
        found = await service.breaker_status(uow, now=now, config=config)
    return Status(breaker_open=found.is_open, resets_at=found.resets_at)
