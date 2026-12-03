"""Logs, traces and error reports for the API process."""

from synapse.platform.settings import Settings
from synapse.platform.telemetry.errors import (
    configure_sentry,
    report_exception,
    tag_current_trace,
)
from synapse.platform.telemetry.logs import (
    bind_user,
    configure_logging,
    set_user_ref_secret,
    user_ref,
)
from synapse.platform.telemetry.metrics import configure_metrics
from synapse.platform.telemetry.tracing import (
    configure_tracing,
    instrument_app,
    instrument_engine,
)

__all__ = [
    "bind_user",
    "configure_telemetry",
    "instrument_app",
    "instrument_engine",
    "report_exception",
    "tag_current_trace",
    "user_ref",
]

_configured = False


def configure_telemetry(settings: Settings) -> None:
    """Set up logging, tracing and Sentry once per process; later calls change nothing else.

    The `user_ref` key is set on every call, so it always matches the latest settings.
    """
    global _configured  # process-wide, like the loggers and tracer provider it sets up
    set_user_ref_secret(settings)
    if _configured:
        return
    configure_logging(settings)
    configure_tracing(settings)
    configure_metrics(settings)
    configure_sentry(settings)
    _configured = True
