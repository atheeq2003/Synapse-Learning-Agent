"""`GET /v1/streak`: the learner's practice streak, in days. Reads only: nothing is written and no
model is called."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from synapse.http.client import SIGNED_IN_LIMIT
from synapse.http.effects import effects
from synapse.http.session import CurrentSession
from synapse.learning import service as learning

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])


class StreakOut(BaseModel):
    """Consecutive local days with a completed check or review, ending today (or yesterday while
    today has none yet)."""

    days: int = Field(ge=0)


@router.get("/streak", openapi_extra=effects("read"))
async def get_streak(
    principal: CurrentSession,
    tz: Annotated[
        str | None,
        Query(max_length=64, description="The browser's IANA zone; the saved zone when absent."),
    ] = None,
) -> StreakOut:
    days = await learning.practice_streak(principal.uow, now=datetime.now(UTC), zone=tz)
    return StreakOut(days=days)
