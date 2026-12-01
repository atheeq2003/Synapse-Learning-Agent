"""Sentry error reports: errors only, and nothing about the request or the user."""

from typing import Any, Final

import sentry_sdk
import structlog
from opentelemetry import trace
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.integrations.starlette import StarletteIntegration
from sentry_sdk.transport import Transport

from synapse.platform.settings import Settings

# Removed from every event: they can hold headers, cookies, bodies, user ids or log text.
DROPPED_FIELDS: Final = ("request", "user", "breadcrumbs", "extra", "server_name", "logentry")

# What the SDK may collect, every field set: any field left out of `data_collection` means
# "collect it". Together with `before_send` this sends no user, request or local-variable data.
DATA_COLLECTION: Final[dict[str, Any]] = {
    "user_info": False,
    "cookies": {"mode": "off"},
    "http_headers": {"request": {"mode": "off"}},
    "http_bodies": [],
    "url_query_params": {"mode": "off"},
    "graphql": {"document": False, "variables": False},
    "gen_ai": {"inputs": False, "outputs": False},
    "database_query_data": False,
    "queues": False,
    "stack_frame_variables": False,
}


def current_trace_id() -> str | None:
    context = trace.get_current_span().get_span_context()
    return format(context.trace_id, "032x") if context.is_valid else None


def tag_current_trace() -> None:
    """Tag error reports from the current request with its trace id."""
    if (trace_id := current_trace_id()) is not None:
        sentry_sdk.set_tag("trace_id", trace_id)


def report_exception(error: BaseException) -> None:
    """Send a handled error to Sentry (a no-op when Sentry is not configured)."""
    sentry_sdk.capture_exception(error)


def before_send(event: dict[str, Any], _hint: dict[str, Any]) -> dict[str, Any]:
    for field in DROPPED_FIELDS:
        event.pop(field, None)
    tags = event.setdefault("tags", {})
    if "trace_id" not in tags and (trace_id := current_trace_id()) is not None:
        tags["trace_id"] = trace_id
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    if "request_id" not in tags and isinstance(request_id, str):
        tags["request_id"] = request_id
    return event


def configure_sentry(settings: Settings, transport: Transport | None = None) -> bool:
    """Start Sentry when `SENTRY_DSN` is set. Returns whether it was started."""
    if settings.sentry_dsn is None:
        return False
    sentry_sdk.init(
        dsn=settings.sentry_dsn.get_secret_value(),
        release=settings.release,
        transport=transport,
        data_collection=DATA_COLLECTION,  # type: ignore[arg-type]
        max_request_body_size="never",
        include_local_variables=False,  # still read directly by some SDK paths
        traces_sample_rate=None,
        profiles_sample_rate=None,
        before_send=before_send,  # type: ignore[arg-type]
        before_send_transaction=None,
        auto_enabling_integrations=False,
        # Unhandled exceptions come from the ASGI integrations; log lines never become events.
        integrations=[
            StarletteIntegration(),
            FastApiIntegration(),
            LoggingIntegration(level=None, event_level=None),
        ],
    )
    return True
