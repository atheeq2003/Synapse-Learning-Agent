"""The process's metrics: a fixed list, nothing else is exported.

`synapse.breaker.state` is 1 while the daily circuit breaker is open and 0 while it is closed;
`synapse.llm.spend_musd` counts settled LLM spend in micro-USD; `synapse.topic.resolve.duration`
is a histogram of seconds to resolve a typed topic; `synapse.map.first_node.duration` is a
histogram of seconds from the API receiving a map stream request to its first `map.node` being
written (queue wait included); `synapse.tutor.first_token.duration` is a histogram of seconds
from the API receiving a tutor message to its first `msg.delta` being sent;
`synapse.jobs.age` is a gauge of the seconds the oldest waiting memory-extraction row has waited
(0 when none waits), so a job that keeps failing shows as a rising line;
`synapse.extraction.lag` is a histogram of seconds from a thread's last message to the end of its
extraction; `synapse.llm.traces.purged` counts LLM traces the nightly purge asked Langfuse to
delete; `synapse.agent.runs` counts ended agent runs by route and stop reason;
`synapse.agent.steps` counts model calls made by agent runs; `synapse.agent.run.cost_musd` is a
histogram of what each ended run spent (micro-USD); `synapse.agent.route.duration` is a histogram
of seconds from a run being queued to its route being decided (the SLO "route shown", queue wait
included); `synapse.agent.run.duration` is a histogram of seconds from a run being queued to its
end. `synapse.http.requests` counts responses by route template, method and status class (an
unmatched path is `unmatched`); `synapse.http.duration` is a histogram of their seconds by route
and method; `synapse.jobs.depth` is a gauge of the waiting memory-extraction rows. They are
exported over OTLP when `OTEL_EXPORTER_OTLP_ENDPOINT` is set. The only attributes are the fixed
words above: no user, no text.
"""

from typing import Final

from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.metrics import Counter, Histogram, _Gauge
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource

from synapse.platform.settings import Settings
from synapse.platform.telemetry.logs import SERVICE

BREAKER_STATE: Final = "synapse.breaker.state"
LLM_SPEND: Final = "synapse.llm.spend_musd"
TOPIC_RESOLVE_DURATION: Final = "synapse.topic.resolve.duration"
MAP_FIRST_NODE_DURATION: Final = "synapse.map.first_node.duration"
TUTOR_FIRST_TOKEN_DURATION: Final = "synapse.tutor.first_token.duration"  # noqa: S105 - a metric name
JOBS_AGE: Final = "synapse.jobs.age"
EXTRACTION_LAG: Final = "synapse.extraction.lag"
LLM_TRACES_PURGED: Final = "synapse.llm.traces.purged"
AGENT_RUNS: Final = "synapse.agent.runs"
AGENT_STEPS: Final = "synapse.agent.steps"
AGENT_RUN_COST: Final = "synapse.agent.run.cost_musd"
AGENT_ROUTE_DURATION: Final = "synapse.agent.route.duration"
AGENT_RUN_DURATION: Final = "synapse.agent.run.duration"
HTTP_REQUESTS: Final = "synapse.http.requests"
HTTP_DURATION: Final = "synapse.http.duration"
JOBS_DEPTH: Final = "synapse.jobs.depth"
METRIC_NAMES: Final = (
    BREAKER_STATE,
    LLM_SPEND,
    TOPIC_RESOLVE_DURATION,
    MAP_FIRST_NODE_DURATION,
    TUTOR_FIRST_TOKEN_DURATION,
    JOBS_AGE,
    EXTRACTION_LAG,
    LLM_TRACES_PURGED,
    AGENT_RUNS,
    AGENT_STEPS,
    AGENT_RUN_COST,
    AGENT_ROUTE_DURATION,
    AGENT_RUN_DURATION,
    HTTP_REQUESTS,
    HTTP_DURATION,
    JOBS_DEPTH,
)

_provider: MeterProvider | None = None
_state: _Gauge | None = None
_spend: Counter | None = None
_topic_resolve: Histogram | None = None
_first_node: Histogram | None = None
_first_token: Histogram | None = None
_jobs_age: _Gauge | None = None
_extraction_lag: Histogram | None = None
_traces_purged: Counter | None = None
_agent_runs: Counter | None = None
_agent_steps: Counter | None = None
_agent_run_cost: Histogram | None = None
_agent_route_duration: Histogram | None = None
_agent_run_duration: Histogram | None = None
_http_requests: Counter | None = None
_http_duration: Histogram | None = None
_jobs_depth: _Gauge | None = None


def configure_metrics(settings: Settings) -> MeterProvider:
    """Set up the process's meter provider once (exported only when an endpoint is set)."""
    if _provider is not None:
        return _provider
    readers: list[MetricReader] = []
    if settings.otel_exporter_otlp_endpoint is not None:
        endpoint = settings.otel_exporter_otlp_endpoint.rstrip("/") + "/v1/metrics"
        readers.append(PeriodicExportingMetricReader(OTLPMetricExporter(endpoint=endpoint)))
    resource = Resource.create({"service.name": SERVICE, "service.version": settings.release})
    return install(MeterProvider(resource=resource, metric_readers=readers, views=_views()))


# Bucket edges for the agent SLOs (route under 3 s, run under 60 s), so the dashboard can read
# the share under each target as well as a percentile.
AGENT_DURATION_BUCKETS: Final = (0.5, 1, 2, 3, 5, 10, 20, 30, 60, 90, 120, 300)
# Each SLO target is an edge, so the dashboard reads the share under it from the buckets:
# API latency under 0.3 s, first map node and first token under 3 s and 2 s, and the memory
# extraction lag under 120 s.
HTTP_DURATION_BUCKETS: Final = (0.05, 0.1, 0.3, 0.5, 1, 2, 3, 5, 10, 30, 60)
FIRST_NODE_BUCKETS: Final = (0.5, 1, 2, 3, 5, 10, 20, 30, 60)
FIRST_TOKEN_BUCKETS: Final = (0.25, 0.5, 1, 2, 3, 5, 10, 30)
EXTRACTION_LAG_BUCKETS: Final = (30, 60, 120, 300, 600, 1200, 3600)
_BUCKETS_BY_NAME: Final[dict[str, tuple[float, ...]]] = {
    AGENT_ROUTE_DURATION: AGENT_DURATION_BUCKETS,
    AGENT_RUN_DURATION: AGENT_DURATION_BUCKETS,
    HTTP_DURATION: HTTP_DURATION_BUCKETS,
    MAP_FIRST_NODE_DURATION: FIRST_NODE_BUCKETS,
    TUTOR_FIRST_TOKEN_DURATION: FIRST_TOKEN_BUCKETS,
    EXTRACTION_LAG: EXTRACTION_LAG_BUCKETS,
}


def _views() -> list[View]:
    return [
        View(
            instrument_name=name,
            aggregation=ExplicitBucketHistogramAggregation(buckets),
        )
        for name, buckets in _BUCKETS_BY_NAME.items()
    ]


def install(provider: MeterProvider) -> MeterProvider:
    """Create the fixed instruments on `provider` (tests pass one with an in-memory reader)."""
    global _provider, _state, _spend, _topic_resolve, _first_node, _first_token
    global _jobs_age, _extraction_lag, _traces_purged
    global _agent_runs, _agent_steps, _agent_run_cost
    global _agent_route_duration, _agent_run_duration
    global _http_requests, _http_duration, _jobs_depth
    _provider = provider
    meter = provider.get_meter("synapse")
    _state = meter.create_gauge(BREAKER_STATE, description="1 while the breaker is open")
    _spend = meter.create_counter(LLM_SPEND, unit="musd", description="Settled LLM spend")
    _topic_resolve = meter.create_histogram(
        TOPIC_RESOLVE_DURATION, unit="s", description="Seconds to resolve a typed topic"
    )
    _first_node = meter.create_histogram(
        MAP_FIRST_NODE_DURATION, unit="s", description="Seconds from stream request to first node"
    )
    _first_token = meter.create_histogram(
        TUTOR_FIRST_TOKEN_DURATION, unit="s", description="Seconds from message to first delta"
    )
    _jobs_age = meter.create_gauge(
        JOBS_AGE, unit="s", description="Age of the oldest waiting extraction job"
    )
    _extraction_lag = meter.create_histogram(
        EXTRACTION_LAG, unit="s", description="Seconds from a thread's last message to its notes"
    )
    _traces_purged = meter.create_counter(
        LLM_TRACES_PURGED, unit="{trace}", description="LLM traces sent for deletion by the purge"
    )
    _agent_runs = meter.create_counter(
        AGENT_RUNS, unit="{run}", description="Ended agent runs by route and stop reason"
    )
    _agent_steps = meter.create_counter(
        AGENT_STEPS, unit="{step}", description="Model calls made by agent runs"
    )
    _agent_run_cost = meter.create_histogram(
        AGENT_RUN_COST, unit="musd", description="Micro-USD each ended agent run spent"
    )
    _agent_route_duration = meter.create_histogram(
        AGENT_ROUTE_DURATION, unit="s", description="Seconds from queueing a run to its route"
    )
    _agent_run_duration = meter.create_histogram(
        AGENT_RUN_DURATION, unit="s", description="Seconds from queueing a run to its end"
    )
    _http_requests = meter.create_counter(
        HTTP_REQUESTS, unit="{response}", description="Responses by route, method and status class"
    )
    _http_duration = meter.create_histogram(
        HTTP_DURATION, unit="s", description="Seconds to answer a request, by route and method"
    )
    _jobs_depth = meter.create_gauge(
        JOBS_DEPTH, unit="{job}", description="Waiting memory-extraction rows"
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


def record_first_node(seconds: float) -> None:
    if _first_node is not None:
        _first_node.record(max(seconds, 0.0))


def record_first_token(seconds: float) -> None:
    if _first_token is not None:
        _first_token.record(max(seconds, 0.0))


def set_jobs_age(seconds: float) -> None:
    if _jobs_age is not None:
        _jobs_age.set(max(seconds, 0.0))


def record_extraction_lag(seconds: float) -> None:
    if _extraction_lag is not None:
        _extraction_lag.record(max(seconds, 0.0))


def add_traces_purged(count: int) -> None:
    if _traces_purged is not None and count > 0:
        _traces_purged.add(count)


def record_agent_run(*, route: str, stop: str) -> None:
    """One run ended. Only the route name and the stop reason are attributes (fixed words)."""
    if _agent_runs is not None:
        _agent_runs.add(1, {"route": route, "stop_reason": stop})


def add_agent_steps(count: int) -> None:
    if _agent_steps is not None and count > 0:
        _agent_steps.add(count)


def record_agent_cost(micro_usd: int) -> None:
    if _agent_run_cost is not None:
        _agent_run_cost.record(max(micro_usd, 0))


def record_agent_route(seconds: float) -> None:
    if _agent_route_duration is not None:
        _agent_route_duration.record(max(seconds, 0.0))


def record_agent_run_duration(seconds: float) -> None:
    if _agent_run_duration is not None:
        _agent_run_duration.record(max(seconds, 0.0))


_STANDARD_METHODS: Final = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"}
)


def record_http(*, route: str, method: str, status: int, seconds: float) -> None:
    """One response was sent. Attributes are the route template (or `unmatched`), the method and
    the status class: never the raw path, the query or a user. A method outside the standard set
    is `OTHER`, so a client cannot mint series by sending made-up methods."""
    if _http_requests is None or _http_duration is None:
        return
    fixed_method = method if method in _STANDARD_METHODS else "OTHER"
    attributes = {
        "route": route,
        "method": fixed_method,
        "status_class": f"{status // 100}xx",
    }
    _http_requests.add(1, attributes)
    _http_duration.record(max(seconds, 0.0), {"route": route, "method": fixed_method})


def set_jobs_depth(count: int) -> None:
    if _jobs_depth is not None:
        _jobs_depth.set(max(count, 0))
