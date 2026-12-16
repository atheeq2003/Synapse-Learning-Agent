"""The agent metrics: their names, their attributes and their duration buckets."""

from typing import Any

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from synapse.platform.telemetry import metrics

AGENT_METRICS = {
    "synapse.agent.runs",
    "synapse.agent.steps",
    "synapse.agent.run.cost_musd",
    "synapse.agent.route.duration",
    "synapse.agent.run.duration",
}
# How the OTLP-to-Prometheus path names each agent metric: counters get `_total`, histograms
# get `_bucket`, `_count` and `_sum`, and a duration gets its unit as a suffix.
PROMETHEUS_STEMS = {
    "synapse.agent.runs": "synapse_agent_runs_total",
    "synapse.agent.steps": "synapse_agent_steps_total",
    "synapse.agent.run.cost_musd": "synapse_agent_run_cost_musd_bucket",
    "synapse.agent.route.duration": "synapse_agent_route_duration_seconds_bucket",
    "synapse.agent.run.duration": "synapse_agent_run_duration_seconds_bucket",
}


@pytest.fixture
def reader() -> InMemoryMetricReader:
    memory = InMemoryMetricReader()
    metrics.install(MeterProvider(metric_readers=[memory], views=metrics._views()))
    return memory


def exported(reader: InMemoryMetricReader) -> dict[str, Any]:
    """Each exported metric by name, with its data points."""
    found: dict[str, Any] = {}
    data = reader.get_metrics_data()
    for resource in data.resource_metrics if data else []:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                found[metric.name] = metric
    return found


def test_the_agent_metrics_are_in_the_fixed_list() -> None:
    assert set(metrics.METRIC_NAMES) >= AGENT_METRICS


def test_each_agent_metric_is_exported_with_fixed_attributes_only(
    reader: InMemoryMetricReader,
) -> None:
    metrics.record_agent_run(route="map,tutor", stop="done")
    metrics.add_agent_steps(3)
    metrics.record_agent_cost(1200)
    metrics.record_agent_route(1.7)
    metrics.record_agent_run_duration(42.0)
    found = exported(reader)
    assert set(found) >= AGENT_METRICS
    runs = found["synapse.agent.runs"].data.data_points
    assert [dict(point.attributes) for point in runs] == [
        {"route": "map,tutor", "stop_reason": "done"}
    ]
    assert runs[0].value == 1


def test_the_duration_buckets_have_the_slo_targets_as_edges(reader: InMemoryMetricReader) -> None:
    metrics.record_agent_route(2.5)
    metrics.record_agent_run_duration(45.0)
    found = exported(reader)
    route = found["synapse.agent.route.duration"].data.data_points[0]
    run = found["synapse.agent.run.duration"].data.data_points[0]
    assert 3.0 in route.explicit_bounds
    assert 60.0 in run.explicit_bounds
    assert route.sum == pytest.approx(2.5) and run.sum == pytest.approx(45.0)


def test_negative_durations_are_recorded_as_zero(reader: InMemoryMetricReader) -> None:
    metrics.record_agent_route(-4.0)
    point = exported(reader)["synapse.agent.route.duration"].data.data_points[0]
    assert point.sum == 0
