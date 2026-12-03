"""The process's metrics: a fixed list, nothing else is exported.

`synapse.breaker.state` is 1 while the daily circuit breaker is open and 0 while it is closed;
`synapse.llm.spend_musd` counts settled LLM spend in micro-USD; `synapse.topic.resolve.duration`
is a histogram of seconds to resolve a typed topic. They are exported over OTLP when
`OTEL_EXPORTER_OTLP_ENDPOINT` is set. Attributes are never added: no user, no text.
"""

from typing import Final

from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.metrics import Counter, Histogram, _Gauge
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource

from synapse.platform.settings import Settings
from synapse.platform.telemetry.logs import SERVICE

BREAKER_STATE: Final = "synapse.breaker.state"
LLM_SPEND: Final = "synapse.llm.spend_musd"
TOPIC_RESOLVE_DURATION: Final = "synapse.topic.resolve.duration"
METRIC_NAMES: Final = (BREAKER_STATE, LLM_SPEND, TOPIC_RESOLVE_DURATION)

_provider: MeterProvider | None = None
_state: _Gauge | None = None
_spend: Counter | None = None
_topic_resolve: Histogram | None = None


def configure_metrics(settings: Settings) -> MeterProvider:
    """Set up the process's meter provider once (exported only when an endpoint is set)."""
    if _provider is not None:
        return _provider
    readers: list[MetricReader] = []
    if settings.otel_exporter_otlp_endpoint is not None:
        endpoint = settings.otel_exporter_otlp_endpoint.rstrip("/") + "/v1/metrics"
        readers.append(PeriodicExportingMetricReader(OTLPMetricExporter(endpoint=endpoint)))
    resource = Resource.create({"service.name": SERVICE, "service.version": settings.release})
    return install(MeterProvider(resource=resource, metric_readers=readers))


def install(provider: MeterProvider) -> MeterProvider:
    """Create the fixed instruments on `provider` (tests pass one with an in-memory reader)."""
    global _provider, _state, _spend, _topic_resolve
    _provider = provider
    meter = provider.get_meter("synapse")
    _state = meter.create_gauge(BREAKER_STATE, description="1 while the breaker is open")
    _spend = meter.create_counter(LLM_SPEND, unit="musd", description="Settled LLM spend")
    _topic_resolve = meter.create_histogram(
        TOPIC_RESOLVE_DURATION, unit="s", description="Seconds to resolve a typed topic"
    )
    return provider


def set_breaker_state(is_open: bool) -> None:
    if _state is not None:
        _state.set(1 if is_open else 0)


def add_spend(micro_usd: int) -> None:
    if _spend is not None and micro_usd > 0:
        _spend.add(micro_usd)


def record_topic_resolve(seconds: float) -> None:
    if _topic_resolve is not None:
        _topic_resolve.record(max(seconds, 0.0))
