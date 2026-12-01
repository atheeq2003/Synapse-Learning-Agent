import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind
from sqlalchemy import create_engine, text

from synapse.http.app import create_app
from synapse.platform.settings import Settings, load_settings
from synapse.platform.telemetry.tracing import (
    REDACTED,
    RedactingSpanProcessor,
    configure_tracing,
    instrument_engine,
    span_exporter,
)
from tests.telemetry import LogCapture


def test_matrix_no_endpoint_builds_no_exporter(settings: Settings) -> None:
    assert span_exporter(settings) is None


@pytest.mark.parametrize("base", ["http://collector:4318", "http://collector:4318/"])
def test_endpoint_builds_an_otlp_http_exporter(env: pytest.MonkeyPatch, base: str) -> None:
    env.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", base)
    exporter = span_exporter(load_settings())
    assert isinstance(exporter, OTLPSpanExporter)
    assert exporter._endpoint == "http://collector:4318/v1/traces"


def test_one_provider_per_process(settings: Settings, spans: InMemorySpanExporter) -> None:
    provider = configure_tracing(settings)
    assert configure_tracing(settings) is provider
    assert trace.get_tracer_provider() is provider
    assert isinstance(provider, TracerProvider)
    assert provider.resource.attributes["service.name"] == "synapse-api"
    assert provider.resource.attributes["service.version"] == "dev"


def test_query_strings_and_headers_are_removed_before_export(spans: InMemorySpanExporter) -> None:
    attributes = {
        "http.url": "http://testserver/items?token=canary",
        "url.full": "https://testserver/items?token=canary",
        "http.target": "/items?token=canary",
        "url.query": "token=canary",
        "url.path": "/items",
        "http.request.header.cookie": ("canary",),
        "http.response.header.set_cookie": ("canary",),
    }
    with trace.get_tracer("tests").start_as_current_span("request", attributes=attributes):
        pass
    (span,) = spans.get_finished_spans()
    assert span.attributes == {
        "http.url": f"http://testserver/items?{REDACTED}",
        "url.full": f"https://testserver/items?{REDACTED}",
        "http.target": f"/items?{REDACTED}",
        "url.query": REDACTED,
        "url.path": "/items",
    }


def test_matrix_request_span_and_log_share_a_trace(
    env: pytest.MonkeyPatch, spans: InMemorySpanExporter, logs: LogCapture
) -> None:
    env.setenv("OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SERVER_REQUEST", "x-canary")
    env.setenv("OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SERVER_RESPONSE", "x-request-id")
    with TestClient(create_app()) as client:
        response = client.get("/livez?token=canary", headers={"X-Canary": "canary"})
    assert response.status_code == 200
    (server,) = [span for span in spans.get_finished_spans() if span.kind is SpanKind.SERVER]
    assert server.name == "GET /livez"
    attributes = dict(server.attributes or {})
    assert "canary" not in repr(attributes)
    assert not [key for key in attributes if ".header." in key]
    (line,) = logs.events("http_request")
    assert line["trace_id"] == format(server.context.trace_id, "032x")
    assert line["span_id"] == format(server.context.span_id, "016x")


def test_instrument_engine_traces_only_that_engine(spans: InMemorySpanExporter) -> None:
    traced = create_engine("sqlite://")
    untraced = create_engine("sqlite://")
    instrument_engine(traced)
    for engine in (traced, untraced):
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    statements = [span for span in spans.get_finished_spans() if span.kind is SpanKind.CLIENT]
    assert len(statements) == 1
    assert statements[0].instrumentation_scope is not None
    assert statements[0].instrumentation_scope.name == "opentelemetry.instrumentation.sqlalchemy"


def test_redacting_processor_forwards_flush_and_shutdown() -> None:
    calls: list[str] = []

    class Recorder(SpanProcessor):
        def force_flush(self, timeout_millis: int = 30000) -> bool:
            calls.append(f"flush {timeout_millis}")
            return True

        def shutdown(self) -> None:
            calls.append("shutdown")

    processor = RedactingSpanProcessor(Recorder())
    assert processor.force_flush(5)
    processor.shutdown()
    assert calls == ["flush 5", "shutdown"]
