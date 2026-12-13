"""A learner's own LLM provider key: `PUT`, `GET` and `DELETE /v1/llm-keys`. The key goes in on
save and never comes back: a response holds the provider, the last four characters and the date.
Routes exist only where `byo_keys` is on; elsewhere they answer 404."""

from datetime import UTC, date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Request, Response
from pydantic import BaseModel, StringConstraints

from synapse.byo_keys import service as keys
from synapse.errors import NotFoundError
from synapse.http.client import SIGNED_IN_LIMIT
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])

Provider = Annotated[Literal["anthropic"], Path()]


class KeySave(BaseModel):
    """`api_key` is the key as the learner typed it. `idempotency_key` makes a retry safe: the same
    key sent again returns the saved key and stores nothing new."""

    api_key: Annotated[str, StringConstraints(max_length=600)]
    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=100)
    ]


class KeyOut(BaseModel):
    """Metadata of a saved key. There is no field that could hold the key itself."""

    provider: str
    last_four: str
    added_on: date


def _out(meta: keys.KeyMeta) -> KeyOut:
    return KeyOut(provider=meta.provider, last_four=meta.last_four, added_on=meta.added_on)


def _require_enabled(request: Request) -> None:
    if not request.app.state.settings.flags().byo_keys:
        raise NotFoundError()


@router.get("/llm-keys", openapi_extra=effects("read"))
async def list_keys(request: Request, principal: CurrentSession) -> list[KeyOut]:
    """The learner's saved keys: metadata only."""
    _require_enabled(request)
    return [_out(meta) for meta in await keys.list_keys(principal.uow)]


@router.put("/llm-keys/{provider}", openapi_extra=effects("write") | csrf_header())
async def save_key(
    provider: Provider, body: KeySave, request: Request, principal: CurrentSession
) -> KeyOut:
    """Save the learner's key for `provider`, replacing an earlier one. The response never holds
    the key. Needs the `X-Synapse-CSRF` header."""
    _require_enabled(request)
    meta = await keys.save(
        principal.uow,
        request.app.state.byo_cipher,
        provider=provider,
        raw_key=body.api_key,
        request_key=body.idempotency_key,
        now=datetime.now(UTC),
    )
    return _out(meta)


@router.delete(
    "/llm-keys/{provider}",
    status_code=204,
    response_class=Response,
    openapi_extra=effects("write") | csrf_header(),
)
async def delete_key(provider: Provider, request: Request, principal: CurrentSession) -> Response:
    """Delete the learner's key for `provider`. 404 when there is none. Needs the CSRF header."""
    _require_enabled(request)
    await keys.delete(principal.uow, provider=provider, now=datetime.now(UTC))
    return Response(status_code=204)
