"""The SLO dashboard file: its JSON Schema, its panels against the fixed metric list, its targets
and error budgets, and its bucket edges."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from synapse.platform.telemetry import metrics

ROOT = Path(__file__).resolve().parents[4]
DASHBOARD = ROOT / "infra" / "grafana" / "dashboards" / "slo.json"
SCHEMA = Path(__file__).with_name("grafana_dashboard.schema.json")

# Each fixed metric's name as the OTLP-to-Prometheus path writes it, without the suffixes that a
# counter (`_total`) or a histogram (`_bucket`, `_count`, `_sum`) gets.
PROMETHEUS_BASE = {
    "synapse.http.requests": "synapse_http_requests",
    "synapse.http.duration": "synapse_http_duration_seconds",
    "synapse.jobs.depth": "synapse_jobs_depth",
    "synapse.jobs.age": "synapse_jobs_age_seconds",
    "synapse.llm.spend_musd": "synapse_llm_spend_musd",
    "synapse.breaker.state": "synapse_breaker_state",
    "synapse.map.first_node.duration": "synapse_map_first_node_duration_seconds",
    "synapse.tutor.first_token.duration": "synapse_tutor_first_token_duration_seconds",
    "synapse.extraction.lag": "synapse_extraction_lag_seconds",
    "synapse.llm.traces.purged": "synapse_llm_traces_purged",
    "synapse.agent.runs": "synapse_agent_runs",
    "synapse.agent.steps": "synapse_agent_steps",
    "synapse.agent.run.cost_musd": "synapse_agent_run_cost_musd",
    "synapse.agent.route.duration": "synapse_agent_route_duration_seconds",
    "synapse.agent.run.duration": "synapse_agent_run_duration_seconds",
    "synapse.topic.resolve.duration": "synapse_topic_resolve_duration_seconds",
}
BUCKETS_BY_BASE = {
    "synapse_http_duration_seconds": metrics.HTTP_DURATION_BUCKETS,
    "synapse_map_first_node_duration_seconds": metrics.FIRST_NODE_BUCKETS,
    "synapse_tutor_first_token_duration_seconds": metrics.FIRST_TOKEN_BUCKETS,
    "synapse_extraction_lag_seconds": metrics.EXTRACTION_LAG_BUCKETS,
    "synapse_agent_route_duration_seconds": metrics.AGENT_DURATION_BUCKETS,
    "synapse_agent_run_duration_seconds": metrics.AGENT_DURATION_BUCKETS,
}
SUFFIX = re.compile(r"_(total|bucket|count|sum)$")
SERIES = re.compile(r"\bsynapse_[a-z_]+")
BUCKET_EDGE = re.compile(r"(synapse_[a-z_]+?)_bucket\{le=\"([0-9.]+)\"")
# Each service level: the panel title, its red threshold (the target) and its objective.
LATENCY_LEVELS = {
    "First map node, p95": 3,
    "Tutor first token, p95": 2,
    "Memory extraction after quiet, p95": 120,
    "API latency, non-LLM, p95": 0.3,
    "Route shown, p95": 3,
    "Run complete, p95": 60,
}


@pytest.fixture(scope="module")
def dashboard() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    return document


def panels(dashboard: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = dashboard["panels"]
    return found


def titled(dashboard: dict[str, Any], prefix: str) -> dict[str, Any]:
    matches = [p for p in panels(dashboard) if p["title"].startswith(prefix)]
    assert len(matches) == 1, prefix
    return matches[0]


def red_at(panel: dict[str, Any]) -> float:
    steps = panel["fieldConfig"]["defaults"]["thresholds"]["steps"]
    return float(next(step["value"] for step in steps if step["color"] == "red"))


def exprs(dashboard: dict[str, Any]) -> list[str]:
    return [target["expr"] for panel in panels(dashboard) for target in panel["targets"]]


def test_the_file_matches_its_json_schema(dashboard: dict[str, Any]) -> None:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    errors = sorted(Draft202012Validator(schema).iter_errors(dashboard), key=str)
    assert not errors, [error.message for error in errors[:3]]


def test_panel_ids_are_unique_and_the_grid_fits(dashboard: dict[str, Any]) -> None:
    ids = [panel["id"] for panel in panels(dashboard)]
    assert len(ids) == len(set(ids))
    for panel in panels(dashboard):
        grid = panel["gridPos"]
        assert grid["x"] + grid["w"] <= 24, panel["title"]


def test_every_service_level_shows_its_p95_against_its_target(dashboard: dict[str, Any]) -> None:
    for prefix, target in LATENCY_LEVELS.items():
        panel = titled(dashboard, prefix)
        assert red_at(panel) == target, prefix
        assert "histogram_quantile(0.95" in panel["targets"][0]["expr"], prefix


def test_every_service_level_has_its_error_budget_left(dashboard: dict[str, Any]) -> None:
    budgets = [p for p in panels(dashboard) if "error budget left (30 d)" in p["title"]]
    # Four latency levels, two agent levels and availability.
    assert len(budgets) == 7
    expected = {
        "First map node",
        "Tutor first token",
        "Memory extraction after quiet",
        "API latency, non-LLM",
        "Route shown",
        "Run complete",
        "Availability",
    }
    titles = [p["title"] for p in budgets]
    for label in expected:
        assert any(title.startswith(label) for title in titles), label
    for panel in budgets:
        assert "clamp_min(1 -" in panel["targets"][0]["expr"], panel["title"]


def test_availability_has_the_99_5_percent_target_and_its_budget(dashboard: dict[str, Any]) -> None:
    avail = titled(dashboard, "Availability, 30 d")
    assert "99.5%" in avail["title"]
    steps = avail["fieldConfig"]["defaults"]["thresholds"]["steps"]
    assert {"color": "green", "value": 0.995} in steps
    assert avail["fieldConfig"]["defaults"]["unit"] == "percentunit"
    assert 'status_class="5xx"' in avail["targets"][0]["expr"]


def test_the_dashboard_reads_only_fixed_metrics(dashboard: dict[str, Any]) -> None:
    assert set(PROMETHEUS_BASE) == set(metrics.METRIC_NAMES)
    known = set(PROMETHEUS_BASE.values())
    read = {SUFFIX.sub("", name) for expr in exprs(dashboard) for name in SERIES.findall(expr)}
    assert read <= known, read - known


def test_every_bucket_edge_the_dashboard_reads_is_a_real_bucket(dashboard: dict[str, Any]) -> None:
    for expr in exprs(dashboard):
        for base, edge in BUCKET_EDGE.findall(expr):
            assert base in BUCKETS_BY_BASE, base
            assert float(edge) in BUCKETS_BY_BASE[base], (base, edge)


def test_each_latency_objective_reads_its_target_edge(dashboard: dict[str, Any]) -> None:
    text = json.dumps(dashboard)
    for base, edge in (
        ("synapse_map_first_node_duration_seconds", "3"),
        ("synapse_tutor_first_token_duration_seconds", "2"),
        ("synapse_extraction_lag_seconds", "120"),
        ("synapse_agent_route_duration_seconds", "3"),
        ("synapse_agent_run_duration_seconds", "60"),
    ):
        assert f'{base}_bucket{{le=\\"{edge}\\"' in text, base
    assert 'synapse_http_duration_seconds_bucket{le=\\"0.3\\"' in text


def test_the_dashboard_queries_the_request_and_queue_metrics(dashboard: dict[str, Any]) -> None:
    text = json.dumps(dashboard)
    for needle in (
        "synapse_http_requests_total",
        "synapse_http_duration_seconds_bucket",
        "synapse_jobs_depth",
        "synapse_jobs_age_seconds",
        "synapse_llm_spend_musd_total",
        "synapse_breaker_state",
    ):
        assert needle in text, needle


def test_the_dashboard_labels_are_routes_and_fixed_words_only(dashboard: dict[str, Any]) -> None:
    for expr in exprs(dashboard):
        for label in re.findall(r"by \(([^)]*)\)", expr):
            assert set(p.strip() for p in label.split(",")) <= {"le", "route", "stop_reason"}, expr
