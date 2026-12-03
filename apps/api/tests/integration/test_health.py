import pytest
from fastapi.testclient import TestClient

from synapse.http.app import create_app
from tests.integration.conftest import Stack

pytestmark = pytest.mark.integration

ALL_OK = {"postgres": "ok", "redis": "ok", "schema": "ok", "embedding": "ok"}
CLOSED_POSTGRES = "postgresql+asyncpg://synapse_app:pw@127.0.0.1:1/synapse"
CLOSED_REDIS = "redis://127.0.0.1:1/0"


def get(stack: Stack, path: str, **overrides: str) -> tuple[int, object]:
    with TestClient(create_app(stack.settings(**overrides))) as client:
        response = client.get(path)
    return response.status_code, response.json()


def test_ready_when_everything_is_up(stack: Stack) -> None:
    assert get(stack, "/readyz") == (200, {"status": "ok", "release": "dev", "checks": ALL_OK})


def test_livez_is_ok(stack: Stack) -> None:
    assert get(stack, "/livez") == (200, {"status": "ok"})


def test_postgres_down_is_not_ready(stack: Stack) -> None:
    checks = {"postgres": "fail", "redis": "ok", "schema": "fail", "embedding": "fail"}
    status = get(stack, "/readyz", database_url=CLOSED_POSTGRES)
    assert status == (503, {"status": "fail", "release": "dev", "checks": checks})


def test_redis_down_is_not_ready_but_alive(stack: Stack) -> None:
    checks = {"postgres": "ok", "redis": "fail", "schema": "ok", "embedding": "ok"}
    assert get(stack, "/readyz", redis_url=CLOSED_REDIS) == (
        503,
        {"status": "fail", "release": "dev", "checks": checks},
    )
    assert get(stack, "/livez", redis_url=CLOSED_REDIS) == (200, {"status": "ok"})


def test_schema_behind_head_is_not_ready(stack: Stack) -> None:
    app = create_app(stack.settings())
    with TestClient(app) as client:
        app.state.schema_head = "9999"  # as if a newer migration shipped but was not applied
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"] == {
        "postgres": "ok",
        "redis": "ok",
        "schema": "fail",
        "embedding": "ok",
    }


def test_readyz_is_at_the_root_not_under_v1(stack: Stack) -> None:
    with TestClient(create_app(stack.settings())) as client:
        assert client.get("/v1/readyz").status_code == 404
