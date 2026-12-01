"""OpenTelemetry tracing: one SDK tracer provider per process.

The provider exists even with no exporter, so log lines always get trace and span ids. Spans are
exported (OTLP over HTTP) only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set.
"""

from collections.abc import Mapping
from typing import Final

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.sqlalchemy.engine import EngineTracer
from opentelemetry.instrumentation.sqlalchemy.version import __version__ as sqlalchemy_version
from opentelemetry.metrics import NoOpMeterProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.trace import Status
from opentelemetry.util.types import AttributeValue
from sqlalchemy.engine import Engine

from synapse.platform.settings import Settings
from synapse.platform.telemetry.logs import SERVICE

REDACTED: Final = "[redacted]"
# Span attributes that can hold a URL with its query string, and the query-only attribute.
URL_ATTRIBUTES: Final = ("http.url", "url.full", "http.target")
QUERY_ATTRIBUTES: Final = ("url.query", "http.query")
# Who sent the request: client address and user agent are personal data.
CLIENT_ATTRIBUTES: Final = frozenset(
    {
        "client.address",
        "client.port",
        "net.peer.ip",
        "net.peer.port",
        "net.sock.peer.addr",
        "net.sock.peer.port",
        "http.client_ip",
        "user_agent.original",
        "http.user_agent",
    }
)
# Exception events keep only these: the message and stack trace can quote user data.
EXCEPTION_KEEP: Final = ("exception.type", "exception.escaped")
# Header attributes, which the HTTP instrumentation adds when its env vars ask for them.
HEADER_PREFIXES: Final = ("http.request.header.", "http.response.header.")

_SQLALCHEMY_SCOPE: Final = "opentelemetry.instrumentation.sqlalchemy"

_provider: TracerProvider | None = None
# Instrumentation metrics stay off even after a global MeterProvider is set: metrics come only
# from the fixed list in `platform/telemetry/metrics.py`.
_NO_METRICS: Final = NoOpMeterProvider()


class RedactingSpanProcessor(SpanProcessor):
    """Hand ended spans to `delegate` as redacted copies (see `redacted`).

    Works on a copy at span end: the HTTP instrumentation sets URL attributes again after the
    span starts, and an ended span is read-only.
    """

    def __init__(self, delegate: SpanProcessor) -> None:
        self.delegate = delegate

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        self.delegate.on_start(span, parent_context)

    def on_end(self, span: ReadableSpan) -> None:
        self.delegate.on_end(redacted(span))

    def shutdown(self) -> None:
        self.delegate.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self.delegate.force_flush(timeout_millis)


def redact_attributes(attributes: Mapping[str, AttributeValue]) -> dict[str, AttributeValue]:
    clean: dict[str, AttributeValue] = {}
    for key, value in attributes.items():
        if key.startswith(HEADER_PREFIXES) or key in CLIENT_ATTRIBUTES:
            continue
        if key in URL_ATTRIBUTES and isinstance(value, str) and "?" in value:
            value = value.split("?", 1)[0] + "?" + REDACTED
        elif key in QUERY_ATTRIBUTES and value:
            value = REDACTED
        clean[key] = value
    return clean


def _redact_event(event: Event) -> Event:
    if event.name != "exception":
        return event
    attributes = event.attributes or {}
    kept = {key: attributes[key] for key in EXCEPTION_KEEP if key in attributes}
    return Event(event.name, kept, event.timestamp)


def redacted(span: ReadableSpan) -> ReadableSpan:
    """A copy safe to export: no query strings, headers, client data or exception text."""
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=redact_attributes(span.attributes or {}),
        events=[_redact_event(event) for event in span.events],
        links=span.links,
        kind=span.kind,
        status=Status(span.status.status_code),  # the description is str(exc)
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


def span_exporter(settings: Settings) -> SpanExporter | None:
    """The OTLP exporter when an endpoint is set, otherwise None (spans stay in the process)."""
    if settings.otel_exporter_otlp_endpoint is None:
        return None
    endpoint = settings.otel_exporter_otlp_endpoint.rstrip("/") + "/v1/traces"
    return OTLPSpanExporter(endpoint=endpoint)


def configure_tracing(settings: Settings, exporter: SpanExporter | None = None) -> TracerProvider:
    """Set up the process's tracer provider once; later calls only add `exporter` (for tests)."""
    global _provider  # one provider per process
    if _provider is None:
        resource = Resource.create({"service.name": SERVICE, "service.version": settings.release})
        provider = TracerProvider(resource=resource)
        if (otlp := span_exporter(settings)) is not None:
            provider.add_span_processor(RedactingSpanProcessor(BatchSpanProcessor(otlp)))
        trace.set_tracer_provider(provider)
        RedisInstrumentor().instrument(tracer_provider=provider)
        _provider = provider
    if exporter is not None:
        _provider.add_span_processor(RedactingSpanProcessor(SimpleSpanProcessor(exporter)))
    return _provider


def tracer_provider() -> TracerProvider:
    if _provider is None:
        raise RuntimeError("telemetry is not configured: call configure_telemetry first")
    return _provider


def instrument_app(app: FastAPI) -> None:
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=tracer_provider(),
        meter_provider=_NO_METRICS,
        exclude_spans=["receive", "send"],
    )


def instrument_engine(engine: Engine) -> None:
    """Trace one engine's queries. Only the app's engine is traced, not migrate or admin ones."""
    # EngineTracer, not SQLAlchemyInstrumentor().instrument(): the instrumentor also patches
    # create_engine for the whole process, which would trace every other engine too.
    tracer = trace.get_tracer(_SQLALCHEMY_SCOPE, sqlalchemy_version, tracer_provider())
    connections = _NO_METRICS.get_meter(
        _SQLALCHEMY_SCOPE, sqlalchemy_version
    ).create_up_down_counter("db.client.connections.usage", unit="connections")
    EngineTracer(tracer, engine, connections)  # type: ignore[no-untyped-call]
