"""`/v1/auth/oauth/{provider}`: sign in with GitHub or Google, or link one to a signed-in account.

Both routes are visited by the browser itself (a redirect out, a redirect back), so they answer
with redirects, not JSON; a failure is still a problem+json body. `start` sends the browser to the
provider. If the browser holds a working session the flow is a *link* for that user; otherwise it
is a sign-in or sign-up. `callback` checks the `state` against the cookie `start` set and against
Redis (single use), reads the provider's profile and then either links, signs in or signs up.

An email that already has an account is never linked on the provider's word: the person signs in
with their existing method first, then runs this flow again.
"""

import hmac
from dataclasses import dataclass
from typing import Annotated, Final
from urllib.parse import urlencode

import structlog
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse
from starlette.background import BackgroundTask

from synapse.errors import DomainError, NotFoundError
from synapse.http.client import Limit, client_country, ip_hash, rate_limited
from synapse.http.effects import effects
from synapse.http.session import now, session_user, set_session_cookies
from synapse.http.v1.auth import links_for
from synapse.identity import service
from synapse.identity.errors import (
    AccountDeletingError,
    OAuthAccountInUseError,
    OAuthEmailInUseError,
    OAuthFailedError,
)
from synapse.platform.db import Database
from synapse.platform.email import send_quietly
from synapse.platform.ids import new_id
from synapse.platform.oauth import OAuthClient, OAuthError
from synapse.platform.settings import OAuthProviderName, Settings

STATE_COOKIE: Final = "synapse_oauth_state"
STATE_COOKIE_PATH: Final = "/v1/auth/oauth"
STATE_COOKIE_MAX_AGE: Final = 600
MAX_CODE_LENGTH: Final = 2048
MAX_STATE_LENGTH: Final = 512

log = structlog.get_logger("synapse.http")

router = APIRouter(prefix="/auth/oauth")


@dataclass(frozen=True, slots=True)
class _Parts:
    settings: Settings
    database: Database
    client: OAuthClient
    provider: OAuthProviderName


def _parts(request: Request, provider: str) -> _Parts:
    """The provider if this instance has it on; 404 otherwise (off and unknown look alike)."""
    client: OAuthClient = request.app.state.oauth
    if not client.is_on(provider):
        raise NotFoundError
    name: OAuthProviderName = "github" if provider == "github" else "google"
    return _Parts(request.app.state.settings, request.app.state.database, client, name)


@router.get(
    "/{provider}/start", status_code=302, response_class=Response, openapi_extra=effects("write")
)
async def oauth_start(
    provider: str,
    request: Request,
    _limit: Annotated[Limit, Depends(rate_limited("oauth_start"))],
) -> Response:
    """Send the browser to the provider. With a working session, the flow links the provider to
    that account.

    429 `rate_limited` above the per-IP limit.
    """
    parts = _parts(request, provider)
    link_user_id = await session_user(request)
    url, state = await parts.client.start(parts.provider, link_user_id)
    log.info("oauth_started", provider=parts.provider, link=link_user_id is not None)
    response = RedirectResponse(url, status_code=302)
    response.set_cookie(
        STATE_COOKIE,
        state,
        max_age=STATE_COOKIE_MAX_AGE,
        path=STATE_COOKIE_PATH,
        secure=parts.settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )
    return response


@router.get(
    "/{provider}/callback", status_code=303, response_class=Response, openapi_extra=effects("write")
)
async def oauth_callback(
    provider: str,
    request: Request,
    _limit: Annotated[Limit, Depends(rate_limited("oauth_callback"))],
    code: Annotated[str | None, Query()] = None,
    state: Annotated[str | None, Query()] = None,
    error: Annotated[str | None, Query()] = None,
) -> Response:
    """Finish the flow the provider sent the browser back from.

    A refused flow sends the browser to the web app's `/sign-in?error=<code>`, where the code is
    `oauth_failed` (not a clean, fresh, matching answer), `oauth_email_in_use` (the address has an
    account that has not linked this provider), `oauth_account_in_use`, or `account_deleting` (the
    account is being deleted; nothing is created). An instance with no web app answers the same
    refusals as problems: 400, 409, 409 and 409. 429 `rate_limited` above the per-IP limit.
    """
    parts = _parts(request, provider)
    try:
        return await _finish(request, parts, code=code, state=state, error=error)
    except (
        OAuthFailedError,
        OAuthEmailInUseError,
        OAuthAccountInUseError,
        AccountDeletingError,
    ) as refused:
        if not isinstance(refused, OAuthAccountInUseError | AccountDeletingError):
            # The attempt's transaction (if any) has rolled back: audit the refusal on its own.
            await service.record_sign_in_failure(
                parts.database, None, now=now(), ip_hash=ip_hash(request)
            )
        return _refusal(parts, refused)


def _refusal(parts: _Parts, refused: DomainError) -> Response:
    """Back to the sign-in screen with the refusal's code; no web app, no redirect: re-raise."""
    base = parts.settings.web_base_url
    if base is None:
        raise refused
    response = RedirectResponse(
        f"{base.rstrip('/')}/sign-in?{urlencode({'error': refused.code})}", status_code=303
    )
    response.delete_cookie(
        STATE_COOKIE,
        path=STATE_COOKIE_PATH,
        secure=parts.settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )
    return response


async def _finish(
    request: Request, parts: _Parts, *, code: str | None, state: str | None, error: str | None
) -> Response:
    ip = ip_hash(request)
    cookie = request.cookies.get(STATE_COOKIE)
    if (
        error
        or not code
        or not state
        or not cookie
        or len(code) > MAX_CODE_LENGTH
        or len(state) > MAX_STATE_LENGTH
        or not _same(state, cookie)
    ):
        log.info("oauth_failed", provider=parts.provider)
        raise OAuthFailedError
    try:
        profile, flow = await parts.client.finish(parts.provider, code=code, state=state)
    except OAuthError:
        log.info("oauth_failed", provider=parts.provider)
        raise OAuthFailedError from None

    destination = parts.settings.web_base_url or "/"
    response = RedirectResponse(destination, status_code=303)
    response.delete_cookie(
        STATE_COOKIE,
        path=STATE_COOKIE_PATH,
        secure=parts.settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )
    owner = await service.user_for_oauth(parts.database, parts.provider, profile.subject)

    if flow.link_user_id is not None:
        # The session that started the link must still be the one asking, or anyone holding a
        # callback URL could attach their provider account to someone else's sign-in.
        if await session_user(request) != flow.link_user_id:
            log.info("oauth_failed", provider=parts.provider)
            raise OAuthFailedError
        if owner is None:
            async with parts.database.user_tx(flow.link_user_id) as uow:
                await service.link_oauth(
                    uow, provider=parts.provider, subject=profile.subject, now=now(), ip_hash=ip
                )
        elif owner != flow.link_user_id:
            raise OAuthAccountInUseError
        return response  # already linked to this user: nothing to change

    agent = request.headers.get("user-agent")
    country = client_country(request)
    message = None
    if owner is not None:
        async with parts.database.user_tx(owner) as uow:
            signed_in = await service.oauth_sign_in(
                uow,
                provider=parts.provider,
                user_agent=agent,
                country=country,
                now=now(),
                ip_hash=ip,
            )
    else:
        async with parts.database.user_tx(new_id()) as uow:
            signed_in, message = await service.oauth_sign_up(
                uow,
                provider=parts.provider,
                subject=profile.subject,
                email=profile.email,
                email_verified=profile.email_verified,
                user_agent=agent,
                country=country,
                now=now(),
                links=links_for(parts.settings),
                ip_hash=ip,
            )
    set_session_cookies(response, parts.settings, signed_in.token)
    # After the response, so a slow mail provider changes neither the answer nor its timing.
    response.background = BackgroundTask(send_quietly, request.app.state.mailer, message)
    return response


def _same(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))
