import json
from collections.abc import Iterator
from typing import Any

import pytest
import sentry_sdk
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport

from synapse.http.app import create_app
from synapse.platform.settings import Settings, load_settings
from synapse.platform.telemetry.errors import before_send, configure_sentry
from tests.telemetry import LogCapture

DSN = "https://public-key@sentry.invalid/1"


class FakeTransport(Transport):
    """Keeps events in memory instead of sending them."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict[str, Any]] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        event = envelope.get_event()
        if event is not None:
            self.events.append(dict(event))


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
    for field in ("request", "user", "breadcrumbs", "extra", "server_name"):
        assert field not in event
    assert event["exception"]["values"][-1]["type"] == "RuntimeError"
    dumped = json.dumps(event, default=str)
    assert "canary" not in dumped
    assert '"vars"' not in dumped  # no local variables in stack frames
    assert logs.events("http_request")[0]["status"] == 500
