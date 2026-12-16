"""Every route in the app has a rate limit, and every signed-in route also counts per user.

The table is read off the built app, not kept by hand: a new route that forgets its limit fails
here, and so does a limit name the shipped `config/limits.yaml` does not define.
"""

from collections.abc import Iterable, Iterator
from typing import Final

from fastapi import APIRouter
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from starlette.routing import BaseRoute

from synapse.http.app import build_app
from synapse.http.client import RATE_SPECS, RateSpec
from synapse.http.session import current_session, current_session_for_exit
from synapse.platform.ratelimit import DEFAULT_FILE, ROUTES, load_limits


def walk(dependant: Dependant) -> Iterator[Dependant]:
    for sub in dependant.dependencies:
        yield sub
        yield from walk(sub)


def specs_of(route: APIRoute) -> list[RateSpec]:
    return [RATE_SPECS[sub.call] for sub in walk(route.dependant) if sub.call in RATE_SPECS]


def is_signed_in(route: APIRoute) -> bool:
    return any(
        sub.call in (current_session, current_session_for_exit) for sub in walk(route.dependant)
    )


def describe(route: APIRoute) -> str:
    methods = ",".join(sorted(route.methods or []))
    return f"{methods} {route.path}"


def flatten(routes: Iterable[BaseRoute]) -> Iterator[APIRoute]:
    """Every API route under the app, through the included routers (FastAPI keeps them nested)."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
            continue
        inner = getattr(route, "original_router", None)  # what `include_router` wrapped
        if isinstance(inner, APIRouter):
            yield from flatten(inner.routes)


def routes() -> list[APIRoute]:
    found = list(flatten(build_app().router.routes))
    assert len(found) > 60, "the route walk found too few routes to mean anything"
    return found


def test_every_route_has_a_limit() -> None:
    missing = [describe(route) for route in routes() if not specs_of(route)]
    assert missing == []


def test_every_limit_is_defined_in_the_shipped_file() -> None:
    limits = load_limits(DEFAULT_FILE)
    for route in routes():
        for spec in specs_of(route):
            for name in spec.routes:
                assert name in limits, f"{describe(route)} uses undefined limit {name}"
                assert limits[name].ip.limit > 0


def test_every_signed_in_route_counts_the_user() -> None:
    limits = load_limits(DEFAULT_FILE)
    unlimited_per_user = []
    for route in routes():
        if not is_signed_in(route):
            continue
        counted = [spec for spec in specs_of(route) if spec.per_user]
        if not counted:
            unlimited_per_user.append(describe(route))
            continue
        for spec in counted:
            for name in spec.routes:
                assert limits[name].user is not None, f"{describe(route)}: {name} has no user rule"
    assert unlimited_per_user == []


# The routes reached without a session, by design: sign-in and the other auth routes, the
# OAuth round trip, the probes, the public instance and status reads, and the links in emails
# (reminder unsubscribe and the signed export file). Any other route must be signed in.
ANONYMOUS: Final = frozenset(
    {
        "GET /auth/oauth/{provider}/callback",
        "GET /auth/oauth/{provider}/start",
        "GET /instance",
        "GET /livez",
        "GET /readyz",
        "GET /status",
        "GET /exports/files/{key}",
        "POST /auth/confirm-email",
        "POST /auth/confirm-email/resend",
        "POST /auth/demo",
        "POST /auth/password-reset",
        "POST /auth/password-reset/confirm",
        "POST /auth/sign-in",
        "POST /auth/sign-up",
        "POST /reminders/unsubscribe",
    }
)


def test_the_anonymous_routes_are_exactly_the_listed_ones() -> None:
    anonymous = {describe(route) for route in routes() if not is_signed_in(route)}
    assert anonymous == ANONYMOUS


def test_the_anonymous_routes_are_per_address_only() -> None:
    for route in routes():
        if not is_signed_in(route):
            assert not any(spec.per_user for spec in specs_of(route)), describe(route)


def test_every_configured_route_is_used_by_some_route() -> None:
    used = {name for route in routes() for spec in specs_of(route) for name in spec.routes}
    assert set(ROUTES) - used == set()
