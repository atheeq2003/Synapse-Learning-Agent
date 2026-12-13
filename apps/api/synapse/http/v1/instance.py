"""`GET /v1/instance`: how this instance runs, so clients show only what it supports."""

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from synapse.http.client import rate_limited
from synapse.http.effects import effects
from synapse.platform.settings import InstanceFlags, InstanceMode, OAuthProviderName, Settings

router = APIRouter(dependencies=[Depends(rate_limited("instance"))])


class Instance(BaseModel):
    mode: InstanceMode
    flags: InstanceFlags
    oauth_providers: list[OAuthProviderName]


@router.get("/instance", openapi_extra=effects("read"))
async def get_instance(request: Request) -> Instance:
    settings: Settings = request.app.state.settings
    return Instance(
        mode=settings.instance_mode,
        flags=settings.flags(),
        oauth_providers=settings.oauth_providers(),
    )
