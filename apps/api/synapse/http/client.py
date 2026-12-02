"""Who is calling, at the edge: the client's IP hash and the rate-limit dependency.

`rate_limited(route)` is the one dependency every limited route uses. It counts the attempt
against the client's IP at once and hands back a `Limit` whose `for_account(email)` the route
calls when it has read the body. Nothing here keeps or logs the IP itself.
"""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request

from synapse.platform.net import client_ip, keyed_hash, split_forwarded
from synapse.platform.ratelimit import RateLimiter
from synapse.platform.settings import Settings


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


def rate_limited(route: str) -> Callable[[Request], Awaitable[Limit]]:
    async def dependency(request: Request) -> Limit:
        limiter: RateLimiter = request.app.state.limiter
        await limiter.hit(route, "ip", ip_hash(request), time.time())
        return Limit(request, route)

    return dependency
