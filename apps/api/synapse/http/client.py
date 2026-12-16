"""Who is calling, at the edge: the client's IP hash and the rate-limit dependencies.

Every route is limited by one of two dependencies:

- `rate_limited(route)` counts the attempt against the client's IP. With `per_user=True` it also
  counts it against the signed-in user, after the session has been checked. Routes that name an
  account in the body take the `Limit` it returns and call `for_account(email)` once they have
  read the body.
- `limited_by_method()` is for a whole signed-in router: `GET` and `HEAD` count as `read`, every
  other method as `write`, each per address and per user.

The IP is always counted before the session is checked, so a flood of unauthenticated requests
still meets the address limit. Nothing here keeps or logs the IP itself.
"""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Final
from uuid import UUID

from fastapi import Depends, Request

from synapse.http.session import CurrentSession, SessionForExit
from synapse.platform.net import client_ip, keyed_hash, split_forwarded
from synapse.platform.ratelimit import RateLimiter
from synapse.platform.settings import Settings

READ_METHODS: Final = frozenset({"GET", "HEAD"})


def _secret(request: Request) -> bytes:
    settings: Settings = request.app.state.settings
    return settings.user_ref_secret.get_secret_value().encode()


def ip_hash(request: Request) -> str:
    """Keyed hash of the client IP (behind `TRUSTED_PROXY_HOPS` proxies)."""
    settings: Settings = request.app.state.settings
    # A proxy may add its own header line instead of extending the first: read them all, in order.
    forwarded = split_forwarded(",".join(request.headers.getlist("x-forwarded-for")))
    peer = request.client.host if request.client else None
    ip = client_ip(peer, forwarded, settings.trusted_proxy_hops)
    return keyed_hash(_secret(request), "ip", ip)


def client_country(request: Request) -> str | None:
    """The country code a trusted proxy put in the configured header, or None.

    Read only behind at least one trusted proxy: without one the client could send the header
    itself. The service checks the value's shape before keeping it.
    """
    settings: Settings = request.app.state.settings
    if settings.country_header is None or settings.trusted_proxy_hops <= 0:
        return None
    return request.headers.get(settings.country_header)


def email_hash(request: Request, email: str) -> str:
    return keyed_hash(_secret(request), "email", email)


ClientIpHash = Annotated[str, Depends(ip_hash)]


@dataclass(frozen=True, slots=True)
class Limit:
    request: Request
    route: str

    async def for_account(self, email: str) -> None:
        """Count the attempt against this email address (already normalized)."""
        limiter: RateLimiter = self.request.app.state.limiter
        await limiter.hit(self.route, "account", email_hash(self.request, email), time.time())

    async def for_user(self, user_id: UUID) -> None:
        """Count the attempt against this signed-in user (the id is keyed-hashed for Redis)."""
        limiter: RateLimiter = self.request.app.state.limiter
        subject = keyed_hash(_secret(self.request), "user", str(user_id))
        await limiter.hit(self.route, "user", subject, time.time())


@dataclass(frozen=True, slots=True)
class RateSpec:
    """What a limit dependency counts: the route names it may use and whether it counts users.

    The route table in the tests reads this off every route, so a route cannot be limited by
    accident and a signed-in route cannot lack its per-user count.
    """

    routes: frozenset[str]
    per_user: bool


# What each limit dependency counts, by the dependency itself: the route table test reads it.
RATE_SPECS: Final[dict[Callable[..., Awaitable[Limit]], RateSpec]] = {}


def _build(
    route_for: Callable[[Request], str], spec: RateSpec, *, exit_session: bool = False
) -> Callable[..., Awaitable[Limit]]:
    async def by_ip(request: Request) -> Limit:
        route = route_for(request)
        limiter: RateLimiter = request.app.state.limiter
        await limiter.hit(route, "ip", ip_hash(request), time.time())
        return Limit(request, route)

    if not spec.per_user:
        dependency: Callable[..., Awaitable[Limit]] = by_ip
    else:

        async def by_user(
            limit: Annotated[Limit, Depends(by_ip)], principal: CurrentSession
        ) -> Limit:
            # `by_ip` resolves first (it is the first parameter), so a 401 still counts.
            await limit.for_user(principal.user_id)
            return limit

        async def by_user_exit(
            limit: Annotated[Limit, Depends(by_ip)], principal: SessionForExit
        ) -> Limit:
            # Sign-out only: a visitor of the demo may end its visit, which the guard would refuse.
            await limit.for_user(principal.user_id)
            return limit

        dependency = by_user_exit if exit_session else by_user
    RATE_SPECS[dependency] = spec
    return dependency


def rate_limited(
    route: str, *, per_user: bool = False, exit_session: bool = False
) -> Callable[..., Awaitable[Limit]]:
    """The limit for one named route in `config/limits.yaml`; see the module docstring.
    `exit_session` is for sign-out alone: its per-user count reads the session without the guard."""
    return _build(
        lambda _request: route, RateSpec(frozenset({route}), per_user), exit_session=exit_session
    )


def limited_by_method() -> Callable[..., Awaitable[Limit]]:
    """`read` for `GET` and `HEAD`, `write` for the rest; per address and per signed-in user."""
    return _build(
        lambda request: "read" if request.method in READ_METHODS else "write",
        RateSpec(frozenset({"read", "write"}), per_user=True),
    )


# A signed-in router's limit, set on the router itself so every route of it carries it.
SIGNED_IN_LIMIT: Final = Depends(limited_by_method())
