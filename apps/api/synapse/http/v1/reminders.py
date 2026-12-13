"""Review reminder settings: `GET /v1/reminders` and `PATCH /v1/reminders` (the signed-in learner's
own), and `POST /v1/reminders/unsubscribe`, which turns reminders off from the signed link in an
email and needs no sign-in.

The web app shows the section only when `reminders` is on in `GET /v1/instance`. The time zone is
the learner's browser zone, sent with each save; the hour is the local hour a reminder may go out.
"""

from datetime import UTC, datetime
from typing import Annotated, Self

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, StringConstraints, model_validator

from synapse.http.client import Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from synapse.learning import reminders
from synapse.learning.errors import ReminderLinkError
from synapse.platform.settings import Settings

router = APIRouter()

Zone = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class RemindersOut(BaseModel):
    enabled: bool
    hour: int = Field(ge=0, le=23, description="The local hour (0 to 23) a reminder may go out.")
    timezone: str = Field(description="The IANA zone the local day and hour are taken in.")


class RemindersPatch(BaseModel):
    """Send the fields to change; leave the others out."""

    enabled: bool | None = None
    hour: int | None = Field(default=None, ge=0, le=23)
    timezone: Zone | None = None

    @model_validator(mode="after")
    def _one_field(self) -> Self:
        if self.enabled is None and self.hour is None and self.timezone is None:
            raise ValueError("send at least one field")
        return self


class UnsubscribeRequest(BaseModel):
    token: Annotated[str, StringConstraints(min_length=1, max_length=200)]


def _out(prefs: reminders.Prefs) -> RemindersOut:
    return RemindersOut(enabled=prefs.enabled, hour=prefs.hour, timezone=prefs.timezone)


@router.get("/reminders", openapi_extra=effects("read"))
async def get_reminders(
    _limit: Annotated[Limit, Depends(rate_limited("read", per_user=True))],
    principal: CurrentSession,
) -> RemindersOut:
    """The learner's reminder settings. Nothing is written."""
    return _out(await reminders.prefs(principal.uow))


@router.patch(
    "/reminders",
    openapi_extra={**effects("write"), **csrf_header()},
)
async def patch_reminders(
    body: RemindersPatch,
    _limit: Annotated[Limit, Depends(rate_limited("write", per_user=True))],
    principal: CurrentSession,
) -> RemindersOut:
    """Save the fields sent. 422 `reminder_settings_invalid` for a zone the runtime does not know.
    Needs the `X-Synapse-CSRF` header."""
    saved = await reminders.save_prefs(
        principal.uow,
        now=datetime.now(UTC),
        enabled=body.enabled,
        hour=body.hour,
        timezone=body.timezone,
    )
    return _out(saved)


@router.post(
    "/reminders/unsubscribe",
    status_code=204,
    response_class=Response,
    openapi_extra=effects("write"),
)
async def unsubscribe(
    body: UnsubscribeRequest,
    request: Request,
    _limit: Annotated[Limit, Depends(rate_limited("unsubscribe"))],
) -> Response:
    """Turn reminders off for the learner the signed token names. No sign-in and no CSRF header:
    the token is the proof. 400 `reminder_link_invalid` for a token this instance did not make."""
    settings: Settings = request.app.state.settings
    secret = settings.reminder_link_secret
    if secret is None:  # reminders are off on this instance: no link can be valid
        raise ReminderLinkError
    await reminders.unsubscribe(
        request.app.state.database,
        secret=secret.get_secret_value().encode(),
        token=body.token,
        now=datetime.now(UTC),
    )
    return Response(status_code=204)
