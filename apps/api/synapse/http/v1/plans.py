"""`/v1/plans`: a study plan a planning run proposed, its acceptance, and the accepted plan the home
page shows. The route holds no rules: the agents service reads and changes the plan in the caller's
scope, so another learner's plan is a 404 on every route.

Accepting a plan changes only its status. No concept state and no review date is written here.
"""

from datetime import UTC, date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from synapse.agents import service
from synapse.http.client import SIGNED_IN_LIMIT, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])


class ItemResponse(BaseModel):
    concept_id: UUID
    name: str
    kind: str
    minutes: int


class DayResponse(BaseModel):
    day: int
    on: date | None
    items: list[ItemResponse]


class PlanResponse(BaseModel):
    id: UUID
    run_id: UUID | None
    status: str
    goal: str
    due_on: date | None
    daily_minutes: int | None
    start_on: date | None
    accepted_at: datetime | None
    days: list[DayResponse]


class CurrentPlanResponse(BaseModel):
    """The accepted plan and the day to show now (`next_day` is null once the plan has no day from
    today on)."""

    plan: PlanResponse
    next_day: DayResponse | None


def _plan(view: service.PlanView) -> PlanResponse:
    return PlanResponse(
        id=view.id,
        run_id=view.run_id,
        status=view.status,
        goal=view.goal,
        due_on=view.due_on,
        daily_minutes=view.daily_minutes,
        start_on=view.start_on,
        accepted_at=view.accepted_at,
        days=[_day(day) for day in view.days],
    )


def _day(day: service.PlanDayView) -> DayResponse:
    return DayResponse(
        day=day.day,
        on=day.on,
        items=[
            ItemResponse(
                concept_id=item.concept_id,
                name=item.name,
                kind=item.kind,
                minutes=item.minutes,
            )
            for item in day.items
        ],
    )


@router.get(
    "/plans/current",
    openapi_extra=effects("read"),
    response_model=CurrentPlanResponse | None,
)
async def get_current_plan(
    _limit: Annotated[Limit, Depends(rate_limited("plan", per_user=True))],
    principal: CurrentSession,
) -> CurrentPlanResponse | None:
    """The learner's latest accepted plan, with its next day (today, or the first day after it).
    Null when no plan has been accepted."""
    current = await service.current_plan(principal.uow, now=datetime.now(UTC))
    if current is None:
        return None
    next_day = None if current.next_day is None else _day(current.next_day)
    return CurrentPlanResponse(plan=_plan(current.plan), next_day=next_day)


@router.get(
    "/plans/{plan_id}",
    openapi_extra=effects("read"),
    response_model=PlanResponse,
)
async def get_plan(
    plan_id: UUID,
    _limit: Annotated[Limit, Depends(rate_limited("plan", per_user=True))],
    principal: CurrentSession,
) -> PlanResponse:
    """One of the learner's study plans. 404 `not_found` for a plan that is not theirs."""
    return _plan(await service.get_plan(principal.uow, plan_id))


@router.post(
    "/plans/{plan_id}/accept",
    openapi_extra=effects("write") | csrf_header(),
    response_model=PlanResponse,
)
async def accept_plan(
    plan_id: UUID,
    _limit: Annotated[Limit, Depends(rate_limited("plan", per_user=True))],
    principal: CurrentSession,
) -> PlanResponse:
    """Accept a proposed plan. It changes only the plan's status; no concept state or review date
    changes. Accepting a plan again returns it as it is. 404 `not_found` for a plan that is not
    theirs."""
    return _plan(await service.accept_plan(principal.uow, plan_id, now=datetime.now(UTC)))


@router.post(
    "/plans/{plan_id}/discard",
    openapi_extra=effects("write") | csrf_header(),
    response_model=PlanResponse,
)
async def discard_plan(
    plan_id: UUID,
    _limit: Annotated[Limit, Depends(rate_limited("plan", per_user=True))],
    principal: CurrentSession,
) -> PlanResponse:
    """Discard a proposed plan. It is kept but never offered again; an accepted plan is returned
    as it is. No concept state or review date changes. 404 `not_found` for a plan that is not
    theirs."""
    return _plan(await service.discard_plan(principal.uow, plan_id))
