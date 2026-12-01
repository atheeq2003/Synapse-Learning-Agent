import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry import trace as otel_trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from opentelemetry.util._once import Once
from sqlalchemy import create_engine, text

from synapse.http.app import create_app
from synapse.platform.settings import Settings, load_settings
from synapse.platform.telemetry import tracing
from synapse.platform.telemetry.tracing import (
    CLIENT_ATTRIBUTES,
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
    try:
        for engine in (traced, untraced):
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
    finally:
        traced.dispose()
        untraced.dispose()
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


def test_client_address_and_user_agent_are_not_exported(spans: InMemorySpanExporter) -> None:
    client = {key: "canary" for key in CLIENT_ATTRIBUTES}
    with trace.get_tracer("tests").start_as_current_span("request", attributes=client):
        pass
    (span,) = spans.get_finished_spans()
    assert dict(span.attributes or {}) == {}


def test_exception_text_is_not_exported(spans: InMemorySpanExporter) -> None:
    with (
        pytest.raises(RuntimeError),
        trace.get_tracer("tests").start_as_current_span("work") as live,
    ):
        live.add_event("checkpoint", {"step": 1})
        raise RuntimeError("canary detail")
    (span,) = spans.get_finished_spans()
    assert span.status.status_code is StatusCode.ERROR
    assert span.status.description is None
    checkpoint, exception = span.events
    assert dict(checkpoint.attributes or {}) == {"step": 1}
    assert exception.name == "exception"
    assert dict(exception.attributes or {}) == {
        "exception.type": "RuntimeError",
        "exception.escaped": "False",
    }
    assert "canary" not in span.to_json()


def test_otlp_branch_exports_redacted_spans(
    env: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    exported = InMemorySpanExporter()
    monkeypatch.setattr(tracing, "_provider", None)
    monkeypatch.setattr(tracing, "span_exporter", lambda settings: exported)
    monkeypatch.setattr(RedisInstrumentor, "instrument", lambda self, **kwargs: None)
    # The OTel global may be set only once per process; let this provider replace it for now.
    monkeypatch.setattr(otel_trace, "_TRACER_PROVIDER_SET_ONCE", Once())
    monkeypatch.setattr(otel_trace, "_TRACER_PROVIDER", None)
    provider = configure_tracing(load_settings())
    try:
        attributes = {"http.url": "http://testserver/items?token=canary"}
        with provider.get_tracer("tests").start_as_current_span("request", attributes=attributes):
            pass
        assert provider.force_flush()
        (span,) = exported.get_finished_spans()
        assert span.attributes == {"http.url": f"http://testserver/items?{REDACTED}"}
    finally:
        provider.shutdown()
