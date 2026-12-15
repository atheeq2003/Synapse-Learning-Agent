"""The agent metrics: their names, their duration buckets, and the dashboard that reads them."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from synapse.platform.telemetry import metrics

DASHBOARD = Path(__file__).resolve().parents[4] / "infra" / "grafana" / "dashboards" / "slo.json"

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
PANEL_TYPES = {"stat", "timeseries"}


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


def load_dashboard() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    return document


def test_the_dashboard_has_the_grafana_fields_and_a_grid_for_each_panel() -> None:
    dashboard = load_dashboard()
    assert isinstance(dashboard["title"], str) and dashboard["title"]
    assert isinstance(dashboard["uid"], str) and dashboard["uid"]
    assert isinstance(dashboard["schemaVersion"], int)
    assert dashboard["templating"]["list"][0]["type"] == "datasource"
    panels = dashboard["panels"]
    assert panels
    ids = [panel["id"] for panel in panels]
    assert len(ids) == len(set(ids))
    for panel in panels:
        assert panel["type"] in PANEL_TYPES
        assert isinstance(panel["title"], str) and panel["title"]
        grid = panel["gridPos"]
        assert all(isinstance(grid[key], int) for key in ("x", "y", "w", "h"))
        assert grid["w"] > 0 and grid["h"] > 0
        assert grid["x"] + grid["w"] <= 24
        assert panel["targets"]
        for target in panel["targets"]:
            assert target["expr"].strip()


def test_the_dashboard_queries_each_agent_metric() -> None:
    text = json.dumps(load_dashboard())
    for name, stem in PROMETHEUS_STEMS.items():
        assert stem in text, name


def test_the_dashboard_thresholds_are_the_agent_slos() -> None:
    panels = {panel["title"]: panel for panel in load_dashboard()["panels"]}
    route = next(p for t, p in panels.items() if t.startswith("Route shown, p95"))
    run = next(p for t, p in panels.items() if t.startswith("Run complete, p95"))
    assert _red_at(route) == 3
    assert _red_at(run) == 60
    assert route["fieldConfig"]["defaults"]["unit"] == "s"
    assert run["fieldConfig"]["defaults"]["unit"] == "s"


def _red_at(panel: dict[str, Any]) -> float:
    steps = panel["fieldConfig"]["defaults"]["thresholds"]["steps"]
    return float(next(step["value"] for step in steps if step["color"] == "red"))


def test_every_bucket_edge_the_dashboard_reads_is_a_real_bucket() -> None:
    text = json.dumps(load_dashboard())
    edges = {float(edge) for edge in re.findall(r'le=\\?"([0-9.]+)\\?"', text)}
    assert edges == {3.0, 60.0}
    for edge in edges:
        assert edge in metrics.AGENT_DURATION_BUCKETS
