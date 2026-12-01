import json
import logging
import warnings
from collections.abc import Iterator
from typing import Any

import pytest
import sentry_sdk
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from synapse.http.app import create_app
from synapse.platform.settings import Settings, load_settings
from synapse.platform.telemetry.errors import before_send, configure_sentry
from tests.telemetry import DSN, FakeTransport, LogCapture


@pytest.fixture
def sentry(env: pytest.MonkeyPatch) -> Iterator[tuple[Settings, FakeTransport]]:
    env.setenv("SENTRY_DSN", DSN)
    env.setenv("RELEASE", "v9.9.9")
    settings = load_settings()
    transport = FakeTransport()
    assert configure_sentry(settings, transport)
    yield settings, transport
    sentry_sdk.get_client().close()
    env.delenv("SENTRY_DSN")
    sentry_sdk.init()  # no DSN: later tests send nothing


def failing_app(settings: Settings) -> FastAPI:
    app = create_app(settings)

    @app.post("/boom")
    async def boom() -> None:
        raise RuntimeError("boom")

    return app


def test_no_dsn_starts_nothing(settings: Settings) -> None:
    assert configure_sentry(settings) is False


def test_before_send_removes_request_user_and_context() -> None:
    event: dict[str, Any] = {
        "request": {"headers": {"Cookie": "canary"}},
        "user": {"id": "canary"},
        "breadcrumbs": {"values": [{"message": "canary"}]},
        "extra": {"sys.argv": ["canary"]},
        "server_name": "canary-host",
        "exception": {"values": [{"type": "RuntimeError"}]},
    }
    result = before_send(event, {})
    assert "canary" not in json.dumps(result)
    assert result["exception"] == {"values": [{"type": "RuntimeError"}]}


def test_before_send_tags_the_current_trace(spans: InMemorySpanExporter) -> None:
    with trace.get_tracer("tests").start_as_current_span("work") as span:
        result = before_send({}, {})
    assert result["tags"] == {"trace_id": format(span.get_span_context().trace_id, "032x")}


def test_before_send_keeps_an_existing_tag() -> None:
    assert before_send({"tags": {"trace_id": "abc"}}, {})["tags"] == {"trace_id": "abc"}


def test_before_send_without_trace_adds_no_tag() -> None:
    assert before_send({}, {})["tags"] == {}


def test_before_send_tags_the_bound_request_id() -> None:
    structlog.contextvars.bind_contextvars(request_id="req-bound-1")
    try:
        assert before_send({}, {})["tags"] == {"request_id": "req-bound-1"}
    finally:
        structlog.contextvars.clear_contextvars()


def test_matrix_error_in_route_reaches_sentry_without_request_data(
    sentry: tuple[Settings, FakeTransport], spans: InMemorySpanExporter, logs: LogCapture
) -> None:
    settings, transport = sentry
    with TestClient(failing_app(settings), raise_server_exceptions=False) as client:
        client.cookies.set("session", "canary-cookie")
        response = client.post(
            "/boom?token=canary-query",
            json={"answer": "canary-body"},
            headers={"Authorization": "Bearer canary-auth", "X-Request-ID": "req-sentry-1"},
        )
    sentry_sdk.flush()
    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == "req-sentry-1"
    (event,) = transport.events
    assert event["release"] == "v9.9.9"
    (server,) = [span for span in spans.get_finished_spans() if span.kind is SpanKind.SERVER]
    assert event["tags"]["trace_id"] == format(server.context.trace_id, "032x")
    assert event["tags"]["request_id"] == "req-sentry-1"
    for field in ("request", "user", "breadcrumbs", "extra", "server_name"):
        assert field not in event
    assert event["exception"]["values"][-1]["type"] == "RuntimeError"
    dumped = json.dumps(event, default=str)
    assert "canary" not in dumped
    assert '"vars"' not in dumped  # no local variables in stack frames
    assert logs.events("http_request")[0]["status"] == 500


def test_sdk_collects_no_personal_data(sentry: tuple[Settings, FakeTransport]) -> None:
    collection = sentry_sdk.get_client().options["data_collection"]
    assert collection["provided_by_user"] is True
    assert collection["user_info"] is False
    assert collection["cookies"]["mode"] == "off"
    assert collection["http_headers"]["request"]["mode"] == "off"
    assert collection["http_bodies"] == []
    assert collection["url_query_params"]["mode"] == "off"
    assert collection["graphql"] == {"document": False, "variables": False}
    assert collection["gen_ai"] == {"inputs": False, "outputs": False}
    assert collection["database_query_data"] is False
    assert collection["queues"] is False
    assert collection["stack_frame_variables"] is False


def test_sentry_starts_without_deprecated_options(env: pytest.MonkeyPatch) -> None:
    env.setenv("SENTRY_DSN", DSN)
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        assert configure_sentry(load_settings(), FakeTransport())
    sentry_sdk.get_client().close()
    sentry_sdk.init()


def test_error_log_lines_never_become_sentry_events(
    sentry: tuple[Settings, FakeTransport], logs: LogCapture
) -> None:
    _, transport = sentry
    log = structlog.get_logger("tests.errors")
    log.error("canary_failed", email="canary@example.com", answer="canary-text")
    try:
        raise RuntimeError("canary")
    except RuntimeError:
        log.exception("canary_exception")
        logging.getLogger("tests.errors").error("canary %s", "stdlib")
    sentry_sdk.flush()
    assert transport.events == []
    assert len(logs.lines()) == 3  # the lines were written, just not sent


def test_before_send_drops_log_text() -> None:
    event: dict[str, Any] = {"logentry": {"message": "canary %s", "params": ["canary"]}}
    assert "logentry" not in before_send(event, {})
