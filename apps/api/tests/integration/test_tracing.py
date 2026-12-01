import asyncio

import pytest
from fastapi.testclient import TestClient
from opentelemetry.trace import SpanKind

from synapse.http.app import create_app
from tests.integration.conftest import Stack, run_sql
from tests.telemetry import LogCapture, memory_spans

pytestmark = pytest.mark.integration


def test_matrix_readyz_is_one_trace_across_fastapi_sqlalchemy_and_redis(stack: Stack) -> None:
    settings = stack.settings()
    spans = memory_spans(settings)
    logs = LogCapture(settings)
    with TestClient(create_app(settings)) as client:
        response = client.get("/readyz")
    assert response.status_code == 200

    finished = spans.get_finished_spans()
    by_scope: dict[str, list[int]] = {}
    for span in finished:
        assert span.instrumentation_scope is not None
        assert span.context is not None
        by_scope.setdefault(span.instrumentation_scope.name, []).append(span.context.trace_id)
    fastapi = by_scope["opentelemetry.instrumentation.fastapi"]
    sqlalchemy = by_scope["opentelemetry.instrumentation.sqlalchemy"]
    redis = by_scope["opentelemetry.instrumentation.redis"]
    assert {*fastapi, *sqlalchemy, *redis} == {fastapi[0]}

    (server,) = [span for span in finished if span.kind is SpanKind.SERVER]
    assert server.parent is None
    (line,) = logs.events("http_request")
    assert line["trace_id"] == format(fastapi[0], "032x")
    assert line["route"] == "/readyz"


def test_migrate_and_admin_engines_are_not_traced(stack: Stack) -> None:
    spans = memory_spans(stack.settings())
    asyncio.run(run_sql(stack.migrate_url, "SELECT 1"))
    asyncio.run(run_sql(stack.admin_url, "SELECT 1"))
    assert not [span for span in spans.get_finished_spans() if span.kind is SpanKind.CLIENT]
