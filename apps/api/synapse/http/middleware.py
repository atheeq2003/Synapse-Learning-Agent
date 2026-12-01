"""Request context: a request id on every response and one `http_request` log line per request."""

import asyncio
import re
import time
import uuid
from typing import Final

import structlog
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from synapse.platform.telemetry import tag_current_trace

REQUEST_ID_HEADER: Final = "X-Request-ID"
# Logged (never sent) when the client disconnects before a response starts, as nginx does.
CLIENT_CLOSED_REQUEST: Final = 499
_VALID_REQUEST_ID: Final = re.compile(r"[A-Za-z0-9._-]{8,64}")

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
    # The matched route's template (`/items/{id}`), never the raw path or the query.
    path = getattr(scope.get("route"), "path", None)
    return path if isinstance(path, str) else None


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = request_id_from(scope)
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
                # Answer here so the 500 carries the id too; the error still propagates to the
                # outer layers (tracing, Sentry), which see that a response was already sent.
                await send_with_id(
                    {
                        "type": "http.response.start",
                        "status": 500,
                        "headers": [(b"content-type", b"text/plain; charset=utf-8")],
                    }
                )
                await send({"type": "http.response.body", "body": b"Internal Server Error"})
            raise
        finally:
            # 5xx at error, so failed requests still show with LOG_LEVEL=WARNING.
            emit = log.error if status >= 500 else log.info
            emit(
                "http_request",
                method=scope["method"],
                route=_route_template(scope),
                status=status,
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
                **({"error": error} if error else {}),
            )
