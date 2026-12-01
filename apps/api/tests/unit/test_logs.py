import hashlib
import hmac
import json
import logging
import re
import uuid
from typing import Any

import pytest
import structlog
from opentelemetry import trace

from synapse.platform.settings import Settings, load_settings
from synapse.platform.telemetry import bind_user, user_ref
from synapse.platform.telemetry import logs as telemetry_logs
from synapse.platform.telemetry.logs import configure_logging, redact
from tests.telemetry import NINE_FIELDS, LogCapture

log = structlog.get_logger("tests.logs")


def test_every_line_has_the_nine_fields(logs: LogCapture) -> None:
    log.info("something_happened")
    (line,) = logs.lines()
    assert line.keys() >= NINE_FIELDS
    assert line["event"] == "something_happened"
    assert line["logger"] == "tests.logs"  # documented in the README next to the nine
    assert line["level"] == "info"
    assert line["service"] == "synapse-api"
    assert line["release"] == "dev"
    assert line["request_id"] is None
    assert line["user_ref"] is None
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+Z", line["ts"])


def test_release_comes_from_settings(env: pytest.MonkeyPatch) -> None:
    env.setenv("RELEASE", "v0.1.0")
    capture = LogCapture(load_settings())
    log.info("x")
    assert capture.lines()[0]["release"] == "v0.1.0"


def test_log_level_filters_lines(env: pytest.MonkeyPatch) -> None:
    env.setenv("LOG_LEVEL", "warning")
    capture = LogCapture(load_settings())
    log.info("quiet")
    log.warning("loud")
    logging.getLogger("sqlalchemy.engine").info("quiet too")
    assert [line["event"] for line in capture.lines()] == ["loud"]


def test_stdlib_loggers_share_the_format(logs: LogCapture) -> None:
    logging.getLogger("uvicorn.error").warning("Started server for a@b.co")
    (line,) = logs.lines()
    assert line.keys() >= NINE_FIELDS
    assert line["event"] == "Started server for [email]"
    assert line["level"] == "warning"
    assert line["logger"] == "uvicorn.error"


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "Password",
        "token",
        "api_key",
        "cookie",
        "authorization",
        "secret",
        "refresh_token",
        "db_password",
        "client_secret",
        "text",
        "content",
        "body",
        "message",
        "prompt",
        "answer",
        "dsn",
        "sentry_dsn",
        "user_id",
        "user_ids",
        "owner_user_id",
        "Owner-User-Ids",
        "email",
        "session",
        "set_cookie",
        "Set-Cookie",
        "session_cookie",
        "apikey",
        "private_key",
        "signing_key",
        "X-Api-Key",
        "refresh-token",
    ],
)
def test_denylisted_key_is_dropped(logs: LogCapture, key: str) -> None:
    log.info("x", **{key: "canary"}, kept="yes")
    (line,) = logs.lines()
    assert key not in line
    assert line["kept"] == "yes"
    assert "canary" not in logs.text


def test_matrix_denylisted_keys_at_any_depth(logs: LogCapture) -> None:
    log.info(
        "x",
        password="p-canary",  # noqa: S106
        api_key="k-canary",
        nested={"token": "t-canary", "deeper": [{"Authorization": "a-canary", "ok": 1}]},
    )
    (line,) = logs.lines()
    assert "password" not in line
    assert "api_key" not in line
    assert line["nested"] == {"deeper": [{"ok": 1}]}
    assert "canary" not in logs.text


def test_matrix_email_in_value_is_masked(logs: LogCapture) -> None:
    log.info("x", note="mail a@b.co now")
    assert logs.lines()[0]["note"] == "mail [email] now"


def test_email_is_masked_everywhere(logs: LogCapture) -> None:
    log.info("sent to first.last+tag@mail.example.org", items=["x y@z.io", ("q@w.ee",)])
    (line,) = logs.lines()
    assert line["event"] == "sent to [email]"
    assert line["items"] == ["x [email]", ["[email]"]]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            "dial postgresql+asyncpg://app:canary@db:5432/synapse",
            "dial postgresql+asyncpg://[redacted]@db:5432/synapse",
        ),
        ("redis://:canary@cache:6379/0", "redis://[redacted]@cache:6379/0"),
        ("https://canary@sentry.invalid/1", "https://[redacted]@sentry.invalid/1"),
        ("see https://example.com/a?b=c", "see https://example.com/a?b=c"),
    ],
)
def test_url_credentials_are_masked(logs: LogCapture, value: str, expected: str) -> None:
    log.info("x", target=value)
    assert logs.lines()[0]["target"] == expected
    assert "canary" not in logs.text


def test_default_stream_is_stdout(settings: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(settings)
    try:
        log.info("to_stdout")
        captured = capsys.readouterr()
    finally:
        structlog.contextvars.clear_contextvars()
        configure_logging(settings)
    (line,) = [json.loads(text) for text in captured.out.splitlines()]
    assert line["event"] == "to_stdout"
    assert captured.err == ""


def test_matrix_message_text_is_dropped(logs: LogCapture) -> None:
    log.info("x", content="hello")
    assert "content" not in logs.lines()[0]
    assert "hello" not in logs.text


def test_redact_keeps_other_values() -> None:
    event = {"event": "x", "count": 3, "ratio": 0.5, "flag": None, "ids": {1, 2}}
    assert redact(None, "info", event) == {**event, "ids": [1, 2]}


def test_user_ref_is_an_hmac_of_the_id_bytes(settings: Settings) -> None:
    user_id = uuid.UUID("12345678-1234-5678-1234-567812345678")
    key = settings.user_ref_secret.get_secret_value().encode()
    telemetry_logs.set_user_ref_secret(settings)
    expected = hmac.new(key, user_id.bytes, hashlib.sha256).hexdigest()
    assert user_ref(user_id) == expected
    assert len(expected) == 64
    assert user_ref(uuid.uuid4()) != expected


def test_user_ref_needs_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telemetry_logs, "_user_ref_key", None)
    with pytest.raises(RuntimeError, match="not configured"):
        user_ref(uuid.uuid4())


def test_bind_user_logs_only_the_user_ref(logs: LogCapture) -> None:
    user_id = uuid.uuid4()
    bind_user(user_id)
    log.info("x")
    (line,) = logs.lines()
    assert line["user_ref"] == user_ref(user_id)
    assert str(user_id) not in logs.text
    assert user_id.hex not in logs.text


def test_trace_ids_come_from_the_current_span(logs: LogCapture, spans: Any) -> None:
    with trace.get_tracer("tests").start_as_current_span("work") as span:
        log.info("inside")
    log.info("outside")
    inside, outside = logs.lines()
    context = span.get_span_context()
    assert inside["trace_id"] == format(context.trace_id, "032x")
    assert inside["span_id"] == format(context.span_id, "016x")
    assert outside["trace_id"] is None
    assert outside["span_id"] is None


def test_exceptions_are_rendered(logs: LogCapture) -> None:
    try:
        raise ValueError("bad for a@b.co")
    except ValueError:
        log.exception("failed")
    (line,) = logs.lines()
    assert "ValueError: bad for [email]" in line["exception"]


def test_settings_values_never_reach_logs(logs: LogCapture, settings: Settings) -> None:
    log.info("x")
    logging.getLogger("uvicorn.error").info("y")
    assert settings.user_ref_secret.get_secret_value() not in logs.text
    assert "canary" not in logs.text  # the unit DATABASE_URL names a `canary` database
