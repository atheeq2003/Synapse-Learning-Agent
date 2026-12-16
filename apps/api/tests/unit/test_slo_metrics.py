"""The fixed metric list: every name is exported once its recorder runs, the attributes are fixed
words only, the SLO histograms have their targets as bucket edges, and the request metrics come
from the real app's middleware."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from synapse.http.app import create_app
from synapse.platform.settings import load_settings
from synapse.platform.telemetry import metrics

# Attribute keys the fixed list may use. None of them can hold a user id or learner text.
ALLOWED_ATTRIBUTES = {"route", "method", "status_class", "stop_reason"}


@pytest.fixture
def reader() -> Iterator[InMemoryMetricReader]:
    memory = InMemoryMetricReader()
    metrics.install(MeterProvider(metric_readers=[memory], views=metrics._views()))
    yield memory
    metrics.install(MeterProvider())


def exported(reader: InMemoryMetricReader) -> dict[str, Any]:
    found: dict[str, Any] = {}
    data = reader.get_metrics_data()
    for resource in data.resource_metrics if data else []:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                found[metric.name] = metric
    return found


def record_every_metric() -> None:
    metrics.record_http(route="/v1/instance", method="GET", status=200, seconds=0.12)
    metrics.record_http(route="unmatched", method="GET", status=404, seconds=0.01)
    metrics.set_jobs_depth(3)
    metrics.set_jobs_age(42.0)
    metrics.set_breaker_state(False)
    metrics.add_spend(1_200)
    metrics.record_topic_resolve(0.4)
    metrics.record_first_node(1.8)
    metrics.record_first_token(0.6)
    metrics.record_extraction_lag(90.0)
    metrics.add_traces_purged(2)
    metrics.record_agent_run(route="map", stop="done")
    metrics.add_agent_steps(2)
    metrics.record_agent_cost(900)
    metrics.record_agent_route(1.1)
    metrics.record_agent_run_duration(14.0)


def test_the_fixed_list_names_the_slo_metrics() -> None:
    required = {
        "synapse.http.requests",
        "synapse.http.duration",
        "synapse.jobs.depth",
        "synapse.jobs.age",
        "synapse.llm.spend_musd",
        "synapse.breaker.state",
        "synapse.map.first_node.duration",
        "synapse.tutor.first_token.duration",
        "synapse.extraction.lag",
    }
    assert required <= set(metrics.METRIC_NAMES)
    assert len(metrics.METRIC_NAMES) == len(set(metrics.METRIC_NAMES))


def test_every_metric_in_the_fixed_list_is_exported_once_its_recorder_runs(
    reader: InMemoryMetricReader,
) -> None:
    record_every_metric()
    assert set(exported(reader)) >= set(metrics.METRIC_NAMES)


def test_every_attribute_is_a_fixed_word_and_never_a_user(reader: InMemoryMetricReader) -> None:
    record_every_metric()
    for name, metric in exported(reader).items():
        for point in metric.data.data_points:
            keys = set(point.attributes or {})
            assert keys <= ALLOWED_ATTRIBUTES, (name, keys)
            for value in (point.attributes or {}).values():
                assert "@" not in str(value), name


def test_http_responses_are_counted_by_route_method_and_status_class(
    reader: InMemoryMetricReader,
) -> None:
    record_every_metric()
    points = exported(reader)["synapse.http.requests"].data.data_points
    seen = {tuple(sorted(point.attributes.items())) for point in points}
    assert (
        ("method", "GET"),
        ("route", "/v1/instance"),
        ("status_class", "2xx"),
    ) in seen
    assert (("method", "GET"), ("route", "unmatched"), ("status_class", "4xx")) in seen


def test_an_unknown_method_is_counted_as_other(reader: InMemoryMetricReader) -> None:
    metrics.record_http(route="unmatched", method="X-RANDOM-42", status=405, seconds=0.01)
    points = exported(reader)["synapse.http.requests"].data.data_points
    seen = {tuple(sorted(point.attributes.items())) for point in points}
    assert (("method", "OTHER"), ("route", "unmatched"), ("status_class", "4xx")) in seen
    assert not any("X-RANDOM-42" in str(point.attributes) for point in points)


def test_the_slo_histograms_have_their_targets_as_bucket_edges(
    reader: InMemoryMetricReader,
) -> None:
    record_every_metric()
    found = exported(reader)
    edges = {
        "synapse.map.first_node.duration": 3,
        "synapse.tutor.first_token.duration": 2,
        "synapse.extraction.lag": 120,
        "synapse.http.duration": 0.3,
    }
    for name, edge in edges.items():
        point = found[name].data.data_points[0]
        assert float(edge) in point.explicit_bounds, name


def test_a_negative_duration_is_recorded_as_zero(reader: InMemoryMetricReader) -> None:
    metrics.set_jobs_depth(-4)
    metrics.record_http(route="/v1/x", method="GET", status=200, seconds=-1.0)
    found = exported(reader)
    assert found["synapse.jobs.depth"].data.data_points[0].value == 0
    assert found["synapse.http.duration"].data.data_points[0].sum == 0


def test_the_app_counts_its_own_responses(
    reader: InMemoryMetricReader, env: pytest.MonkeyPatch
) -> None:
    with TestClient(create_app(load_settings())) as client:
        assert client.get("/v1/instance").status_code == 200
        assert client.get("/no-such-page").status_code == 404
    points = exported(reader)["synapse.http.requests"].data.data_points
    seen = {tuple(sorted(point.attributes.items())) for point in points}
    assert (
        ("method", "GET"),
        ("route", "/v1/instance"),
        ("status_class", "2xx"),
    ) in seen
    assert (("method", "GET"), ("route", "unmatched"), ("status_class", "4xx")) in seen
