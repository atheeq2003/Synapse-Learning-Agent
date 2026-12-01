"""Structured JSON logs: one object per line, with request and trace ids and no personal data.

structlog loggers and stdlib loggers (uvicorn, sqlalchemy) share one handler, so every line goes
through the same processors. `redact` runs last before rendering and drops secrets and message
text at any depth.
"""

import hashlib
import hmac
import logging
import re
import sys
from collections.abc import Mapping
from typing import IO, Any, Final
from uuid import UUID

import structlog
from opentelemetry import trace
from structlog.typing import EventDict, Processor, WrappedLogger

from synapse.platform.settings import Settings

SERVICE: Final = "synapse-api"

# Keys dropped at any depth (lower-cased, `-` as `_`): secrets, personal data, and text a user
# typed or a model wrote.
SECRET_KEYS: Final = frozenset(
    {
        "password",
        "token",
        "api_key",
        "apikey",
        "private_key",
        "cookie",
        "set_cookie",
        "session",
        "authorization",
        "secret",
        "dsn",
        "user_id",
        "user_ids",
        "email",
    }
)
MESSAGE_TEXT_KEYS: Final = frozenset({"text", "content", "body", "message", "prompt", "answer"})
SECRET_SUFFIXES: Final = (
    "_token",
    "_password",
    "_secret",
    "_key",
    "_dsn",
    "_cookie",
    "_user_id",  # owner_user_id and the like: raw user ids
    "_user_ids",
)
# `scheme://user:pass@host`: the credentials part, masked before emails are looked for.
URL_CREDENTIALS: Final = re.compile(r"(?<![A-Za-z0-9+.-])([A-Za-z][A-Za-z0-9+.-]*://)[^/\s@]+@")
URL_CREDENTIALS_MARK: Final = r"\g<1>[redacted]@"
EMAIL: Final = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
EMAIL_MARK: Final = "[email]"

# Every line has these keys, null when not known.
_DEFAULT_KEYS: Final = ("request_id", "trace_id", "span_id", "user_ref")

_user_ref_key: bytes | None = None


def set_user_ref_secret(settings: Settings) -> None:
    global _user_ref_key  # one key per process, set at startup
    _user_ref_key = settings.user_ref_secret.get_secret_value().encode()


def user_ref(user_id: UUID) -> str:
    """A stable, non-reversible stand-in for a user id: hex HMAC-SHA256 of its 16 bytes."""
    if _user_ref_key is None:
        raise RuntimeError("telemetry is not configured: call configure_telemetry first")
    return hmac.new(_user_ref_key, user_id.bytes, hashlib.sha256).hexdigest()


def bind_user(user_id: UUID) -> None:
    """Add the user's `user_ref` (never the id) to every log line of the current request."""
    structlog.contextvars.bind_contextvars(user_ref=user_ref(user_id))


def _is_denied(key: object) -> bool:
    name = str(key).lower().replace("-", "_")
    return name in SECRET_KEYS or name in MESSAGE_TEXT_KEYS or name.endswith(SECRET_SUFFIXES)


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        return EMAIL.sub(EMAIL_MARK, URL_CREDENTIALS.sub(URL_CREDENTIALS_MARK, value))
    if isinstance(value, Mapping):
        return {key: _scrub(item) for key, item in value.items() if not _is_denied(key)}
    if isinstance(value, list | tuple | set | frozenset):
        return [_scrub(item) for item in value]
    return value


def redact(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    """Drop denylisted keys at any depth; mask URL credentials and emails in every string."""
    return {key: _scrub(value) for key, value in event_dict.items() if not _is_denied(key)}


def add_trace_ids(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    context = trace.get_current_span().get_span_context()
    if context.is_valid:
        event_dict["trace_id"] = format(context.trace_id, "032x")
        event_dict["span_id"] = format(context.span_id, "016x")
    return event_dict


def _add_defaults(service: str, release: str) -> Processor:
    def add(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
        event_dict["service"] = service
        event_dict["release"] = release
        for key in _DEFAULT_KEYS:
            event_dict.setdefault(key, None)
        return event_dict

    return add


class _Stdout:
    """Writes to whatever `sys.stdout` is at the time, so a swapped stdout is never stale."""

    def write(self, text: str) -> int:
        return sys.stdout.write(text)

    def flush(self) -> None:
        sys.stdout.flush()


def configure_logging(settings: Settings, stream: IO[str] | None = None) -> None:
    """Send structlog and stdlib logging, as JSON lines, to `stream` (stdout by default)."""
    set_user_ref_secret(settings)
    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True, key="ts"),
        add_trace_ids,
        _add_defaults(SERVICE, settings.release),
    ]
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.format_exc_info,
            redact,
            structlog.processors.JSONRenderer(),
        ],
    )
    handler = logging.StreamHandler(stream or _Stdout())
    handler.setFormatter(formatter)
    root = logging.getLogger()
    for old in root.handlers[:]:
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(settings.log_level)
    # HTTP clients log full URLs, query strings included, at INFO.
    for name in ("httpx", "httpx2", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    # uvicorn adds its own handlers only when given a log config; make sure its lines reach ours.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.PositionalArgumentsFormatter(),
            *shared,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
