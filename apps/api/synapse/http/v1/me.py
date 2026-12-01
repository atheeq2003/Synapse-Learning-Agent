"""`GET /v1/me`: the signed-in user's own account."""

from datetime import datetime
from typing import Self
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel

from synapse.http.effects import effects
from synapse.http.session import CurrentSession
from synapse.identity import service

router = APIRouter()


class Me(BaseModel):
    id: UUID
    email: str
    email_confirmed: bool
    created_at: datetime

    @classmethod
    def of(cls, account: service.Account) -> Self:
        return cls(
            id=account.id,
            email=account.email,
            email_confirmed=account.email_confirmed,
            created_at=account.created_at,
        )


@router.get("/me", openapi_extra=effects("read"))
async def get_me(principal: CurrentSession) -> Me:
    """The account of the session's user. 401 `not_authenticated` without a working session."""
    return Me.of(await service.me(principal.uow))
