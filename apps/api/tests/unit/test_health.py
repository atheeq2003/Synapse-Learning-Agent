import asyncio

import pytest
from fastapi.testclient import TestClient

from synapse.http import health
from synapse.http.app import create_app
from synapse.platform.db import migrations_head
from synapse.platform.embedder import EMBEDDING_DIM, EMBEDDING_MODEL
from tests.telemetry import LogCapture

SECRET = "canary: secret detail"


class FakeDatabase:
    def __init__(self, *, up: bool = True, revision: str | None = "0001", delay: float = 0) -> None:
        self.up = up
        self.revision = revision
        self.delay = delay
        self.embedding: tuple[str, int] | None = (EMBEDDING_MODEL, EMBEDDING_DIM)

    async def ping(self) -> bool:
        await asyncio.sleep(self.delay)
        if not self.up:
            raise ConnectionRefusedError(SECRET)
        return True

    async def schema_revision(self) -> str | None:
        if not self.up:
            raise ConnectionRefusedError(SECRET)
        return self.revision

    async def embedding_config(self) -> tuple[str, int] | None:
        if not self.up:
            raise ConnectionRefusedError(SECRET)
        return self.embedding


class FakeRedis:
    def __init__(self, *, up: bool = True) -> None:
        self.up = up

    async def ping(self) -> bool:
        if not self.up:
            raise ConnectionError(SECRET)
        return True


def check(database: FakeDatabase, redis: FakeRedis, head: str | None = "0001") -> dict[str, str]:
    return dict(asyncio.run(health.readiness(database, redis, head)))


def test_all_checks_ok() -> None:
    assert check(FakeDatabase(), FakeRedis()) == {
        "postgres": "ok",
        "redis": "ok",
        "schema": "ok",
        "embedding": "ok",
    }


def test_database_down_fails_postgres_and_schema() -> None:
    result = check(FakeDatabase(up=False), FakeRedis())
    assert result == {"postgres": "fail", "redis": "ok", "schema": "fail", "embedding": "fail"}


def test_redis_down_fails_only_redis() -> None:
    result = check(FakeDatabase(), FakeRedis(up=False))
    assert result == {"postgres": "ok", "redis": "fail", "schema": "ok", "embedding": "ok"}


@pytest.mark.parametrize(("revision", "head"), [("0000", "0001"), (None, "0001"), ("0001", None)])
def test_schema_behind_or_unknown_fails(revision: str | None, head: str | None) -> None:
    result = check(FakeDatabase(revision=revision), FakeRedis(), head)
    assert result == {"postgres": "ok", "redis": "ok", "schema": "fail", "embedding": "ok"}


def test_slow_check_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.05)
    assert check(FakeDatabase(delay=5), FakeRedis())["postgres"] == "fail"


def test_migrations_head_is_read_from_the_folder() -> None:
    assert migrations_head() == "0020"


def test_livez_needs_no_backing_services(env: pytest.MonkeyPatch) -> None:
    with TestClient(create_app()) as client:
        response = client.get("/livez")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_reports_failures_without_error_text(env: pytest.MonkeyPatch) -> None:
    app = create_app()
    with TestClient(app) as client:
        app.state.database = FakeDatabase(up=False)
        app.state.redis = FakeRedis(up=False)
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {
        "status": "fail",
        "release": "dev",
        "checks": {
            "postgres": "fail",
            "redis": "fail",
            "schema": "fail",
            "embedding": "fail",
        },
    }
    assert "canary" not in response.text


def test_failed_checks_are_logged_without_error_text(logs: LogCapture) -> None:
    check(FakeDatabase(up=False), FakeRedis(), head=None)
    failed = {line["check"]: line for line in logs.events("readiness_check_failed")}
    assert failed.keys() == {"postgres", "schema", "embedding"}
    assert failed["postgres"]["error"] == "ConnectionRefusedError"
    assert failed["postgres"]["level"] == "warning"
    assert "canary" not in logs.text


def test_check_that_says_no_is_logged_without_error(logs: LogCapture) -> None:
    check(FakeDatabase(revision="0000"), FakeRedis())
    (line,) = logs.events("readiness_check_failed")
    assert line["check"] == "schema"
    assert line["error"] is None


def test_timed_out_check_is_logged(logs: LogCapture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.05)
    check(FakeDatabase(delay=5), FakeRedis())
    (line,) = logs.events("readiness_check_failed")
    assert (line["check"], line["error"]) == ("postgres", "TimeoutError")


@pytest.mark.parametrize(
    "stored", [("BAAI/other-model", EMBEDDING_DIM), (EMBEDDING_MODEL, 768), None]
)
def test_embedding_model_or_dimension_mismatch_fails_only_that_check(
    stored: tuple[str, int] | None,
) -> None:
    database = FakeDatabase()
    database.embedding = stored
    assert check(database, FakeRedis()) == {
        "postgres": "ok",
        "redis": "ok",
        "schema": "ok",
        "embedding": "fail",
    }
