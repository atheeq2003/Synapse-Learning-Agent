"""Request context: a request id on every response and one `http_request` log line per request.

The id is also put in `scope["state"]` (`request.state.request_id`) for problem+json bodies.
"""

import asyncio
import re
import time
import uuid
from typing import Final

import structlog
from fastapi.routing import iter_route_contexts
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from synapse.http.problems import internal_error
from synapse.platform.telemetry import tag_current_trace
from synapse.platform.telemetry.metrics import record_http

REQUEST_ID_HEADER: Final = "X-Request-ID"
# Logged (never sent) when the client disconnects before a response starts, as nginx does.
CLIENT_CLOSED_REQUEST: Final = 499
_VALID_REQUEST_ID: Final = re.compile(r"[A-Za-z0-9._-]{8,64}")

NO_STORE: Final = "no-store"
# Sent on every response. The API has no page of its own to frame, so framing is refused.
SECURITY_HEADERS: Final = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
)

log = structlog.get_logger("synapse.http")


def request_id_from(scope: Scope) -> str:
    """The client's `X-Request-ID` when it is safe to log, otherwise a new 32-hex id."""
    for name, value in scope.get("headers", []):
        if name.lower() == b"x-request-id":
            candidate: str = value.decode("latin-1")
            if _VALID_REQUEST_ID.fullmatch(candidate):
                return candidate
            break
    return uuid.uuid4().hex


def _route_template(scope: Scope) -> str | None:
    # The matched route's template (`/v1/items/{id}`), never the raw path or the query.
    route = scope.get("route")
    if route is None:
        return None
    # A route from an included router knows only its own path; FastAPI adds the prefix.
    for context in iter_route_contexts(getattr(scope.get("app"), "routes", [])):
        if context.original_route is route:
            return context.path
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else None


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = request_id_from(scope)
        scope.setdefault("state", {})["request_id"] = request_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        tag_current_trace()
        status = 500
        started = False
        start = time.perf_counter()

        async def send_with_id(message: Message) -> None:
            nonlocal status, started
            if message["type"] == "http.response.start":
                started = True
                status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        error: str | None = None
        try:
            await self.app(scope, receive, send_with_id)
        except asyncio.CancelledError:
            # The client went away (or the server is stopping): not a server error.
            error = "CancelledError"
            if not started:
                status = CLIENT_CLOSED_REQUEST
            raise
        except Exception as exc:
            error = type(exc).__name__
            if not started:
                # Answer here so the 500 is a problem with the id; the error still propagates to
                # the outer layers (tracing, Sentry), which see that a response was already sent.
                await internal_error(request_id)(scope, receive, send_with_id)
            raise
        finally:
            route = _route_template(scope)
            seconds = time.perf_counter() - start
            record_http(
                route=route or "unmatched",
                method=scope["method"],
                status=status,
                seconds=seconds,
            )
            # 5xx at error, so failed requests still show with LOG_LEVEL=WARNING.
            emit = log.error if status >= 500 else log.info
            emit(
                "http_request",
                method=scope["method"],
                route=route,
                status=status,
                duration_ms=round(seconds * 1000, 2),
                **({"error": error} if error else {}),
            )


class NoStoreMiddleware:
    """`Cache-Control: no-store` on every `/v1` response, errors and problems included.

    Answers are per user, so no browser or proxy may keep one. A route that sets its own
    `Cache-Control` keeps it. Health probes and other paths outside `/v1` are left alone.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path: str = scope.get("path", "")
        if scope["type"] != "http" or not (path == "/v1" or path.startswith("/v1/")):
            await self.app(scope, receive, send)
            return

        async def send_no_store(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if "cache-control" not in headers:
                    headers["Cache-Control"] = NO_STORE
            await send(message)

        await self.app(scope, receive, send_no_store)


class SecurityHeadersMiddleware:
    """Anti-sniffing, anti-framing and no-referrer headers on every response.

    A route that sets one of them itself keeps its value.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS:
                    if name not in headers:
                        headers[name] = value
            await send(message)

        await self.app(scope, receive, send_with_headers)
