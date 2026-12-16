"""Sessions at the HTTP edge: the session cookies and the one dependency that authenticates.

`synapse_session` holds the random token (HttpOnly); the database keeps only its SHA-256.
`synapse_csrf` holds a value derived from that token (readable by the web app's script), which
unsafe requests echo in the `X-Synapse-CSRF` header. Another site can make the browser send the
cookies but cannot read them, so it cannot send the header.

`Max-Age` is the browser's cap on purpose: the session ends when the server says so (sign-out,
password reset, or 30 idle days), which the server can see, revoke and test.
"""

import hmac
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final
from uuid import UUID

from fastapi import Depends, Request, Response
from fastapi.security import APIKeyCookie

from synapse.http.effects import declared_effects
from synapse.identity import demo_sessions, service
from synapse.identity.errors import CsrfFailedError, DemoReadOnlyError, NotAuthenticatedError
from synapse.identity.tokens import csrf_value
from synapse.platform.db import Database, UnitOfWork
from synapse.platform.settings import Settings
from synapse.platform.signed_in import SignedInCheck

SESSION_COOKIE: Final = "synapse_session"
CSRF_COOKIE: Final = "synapse_csrf"
CSRF_HEADER: Final = "X-Synapse-CSRF"
COOKIE_MAX_AGE: Final = int(timedelta(days=400).total_seconds())  # the browsers' cap
UNSAFE_METHODS: Final = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# Reads the cookie and documents it as the `session` security scheme of every session route.
# No auto error: a missing cookie gets the same 401 problem as a dead one.
_session_cookie = APIKeyCookie(
    name=SESSION_COOKIE,
    scheme_name="session",
    description="Set by sign-in. Unsafe methods also need the `X-Synapse-CSRF` header.",
    auto_error=False,
)


def csrf_header() -> dict[str, Any]:
    """`openapi_extra` for an unsafe session route: documents the required CSRF header.

    The check itself is in `current_session` (403 `csrf_failed`, not FastAPI's 422); this puts
    the header into the generated client's types. A unit test fails on an unsafe session route
    without it.
    """
    return {
        "parameters": [
            {
                "name": CSRF_HEADER,
                "in": "header",
                "required": True,
                "description": f"The value of the `{CSRF_COOKIE}` cookie.",
                "schema": {"type": "string"},
            }
        ]
    }


@dataclass(frozen=True, slots=True)
class Principal:
    """The signed-in caller, with the unit of work the route runs in (scoped to that user).

    `session_id` is None for a visitor of the demo account, whose session is in Redis and in no
    table. `is_demo` marks that visitor, whose unit of work is read only. `signed_in` tells a
    long-lived response (a stream) whether this session still works, so it can end when it stops.
    """

    user_id: UUID
    session_id: UUID | None
    uow: UnitOfWork
    signed_in: SignedInCheck
    is_demo: bool = False


def now() -> datetime:
    return datetime.now(UTC)


def set_session_cookies(response: Response, settings: Settings, token: str) -> None:
    for name, value, http_only in (
        (SESSION_COOKIE, token, True),
        (CSRF_COOKIE, csrf_value(token), False),
    ):
        response.set_cookie(
            name,
            value,
            max_age=COOKIE_MAX_AGE,
            path="/",
            domain=settings.cookie_domain,
            secure=settings.cookie_secure,
            httponly=http_only,
            samesite="lax",
        )


def clear_session_cookies(response: Response, settings: Settings) -> None:
    for name, http_only in ((SESSION_COOKIE, True), (CSRF_COOKIE, False)):
        response.delete_cookie(
            name,
            path="/",
            domain=settings.cookie_domain,
            secure=settings.cookie_secure,
            httponly=http_only,
            samesite="lax",
        )


def _csrf_ok(request: Request, token: str) -> bool:
    sent = request.headers.get(CSRF_HEADER)
    if sent is None:
        return False
    return hmac.compare_digest(sent.encode("utf-8"), csrf_value(token).encode("utf-8"))


async def session_user(request: Request) -> UUID | None:
    """The user of the request's session cookie if it works, else None (never an error).

    For browser routes that behave differently when someone is signed in, such as starting an
    OAuth flow. Like `current_session`, it records use and revokes an idle session.
    """
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    database: Database = request.app.state.database
    user_id = await service.user_for_session(database, token)
    if user_id is None:
        return None
    async with database.user_tx(user_id) as uow:
        session_id = await service.authenticate(uow, token=token, now=now())
    return user_id if session_id is not None else None


def _refused_for_visitor(request: Request) -> bool:
    """A visitor may read only: a route that declares a write or an LLM call is refused."""
    return bool(declared_effects(request.scope.get("route")) & {"write", "llm"})


def _visitor_check(redis: Any, token: str) -> SignedInCheck:
    async def still_signed_in() -> bool:
        return await demo_sessions.visitor_user_id(redis, token) is not None

    return still_signed_in


def _account_check(database: Database, user_id: UUID, session_id: UUID) -> SignedInCheck:
    """Each call is its own short read of the caller's session row (RLS applies)."""

    async def still_signed_in() -> bool:
        async with database.user_tx(user_id) as uow:
            return await service.session_working(uow, session_id=session_id, now=now())

    return still_signed_in


def _session_dependency(*, demo_guard: bool) -> Any:
    """The session dependency. `demo_guard` off only for sign-out, which ends a visitor's session
    and writes nothing else; every other route keeps the guard."""

    async def dependency(
        request: Request, token: Annotated[str | None, Depends(_session_cookie)]
    ) -> AsyncIterator[Principal]:
        if not token:
            raise NotAuthenticatedError
        database: Database = request.app.state.database
        visitor = await demo_sessions.visitor_user_id(request.app.state.redis, token)
        if visitor is not None:
            # A visitor's transaction is `READ ONLY` in the database too, so a write that slipped
            # past the guard would still fail rather than change the demo account.
            async with database.user_tx(visitor, read_only=True) as uow:
                if request.method in UNSAFE_METHODS and not _csrf_ok(request, token):
                    raise CsrfFailedError
                if demo_guard and _refused_for_visitor(request):
                    raise DemoReadOnlyError
                yield Principal(
                    user_id=visitor,
                    session_id=None,
                    uow=uow,
                    signed_in=_visitor_check(request.app.state.redis, token),
                    is_demo=True,
                )
            return
        user_id = await service.user_for_session(database, token)
        if user_id is None:
            raise NotAuthenticatedError
        async with database.user_tx(user_id) as uow:
            session_id = await service.authenticate(uow, token=token, now=now())
            if session_id is not None:
                if request.method in UNSAFE_METHODS and not _csrf_ok(request, token):
                    raise CsrfFailedError
                yield Principal(
                    user_id=user_id,
                    session_id=session_id,
                    uow=uow,
                    signed_in=_account_check(database, user_id, session_id),
                )
                return
        # Outside the transaction, so an idle session's revocation is committed.
        raise NotAuthenticatedError

    return dependency


# The one session dependency. 401 `not_authenticated` when the cookie is missing or its session
# is unknown, revoked or idle (all alike); then 403 `csrf_failed` on an unsafe method without the
# matching header. A visitor of the demo account (a session kept in Redis) is refused, with 403
# `demo_read_only`, by any route that declares a write or an LLM call.
current_session = _session_dependency(demo_guard=True)
# Sign-out only: the same session check without the visitor guard.
current_session_for_exit = _session_dependency(demo_guard=False)

# `scope="function"`: the transaction ends before the response goes out, so a route's writes
# are committed (or their error answered) before the client sees the result.
CurrentSession = Annotated[Principal, Depends(current_session, scope="function")]
SessionForExit = Annotated[Principal, Depends(current_session_for_exit, scope="function")]
