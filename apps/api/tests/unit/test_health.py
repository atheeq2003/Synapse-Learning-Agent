import asyncio

import pytest
from fastapi.testclient import TestClient

from synapse.http import health
from synapse.http.app import create_app
from synapse.platform.db import migrations_head

SECRET = "canary: secret detail"


class FakeDatabase:
    def __init__(self, *, up: bool = True, revision: str | None = "0001", delay: float = 0) -> None:
        self.up = up
        self.revision = revision
        self.delay = delay

    async def ping(self) -> bool:
        await asyncio.sleep(self.delay)
        if not self.up:
            raise ConnectionRefusedError(SECRET)
        return True

    async def schema_revision(self) -> str | None:
        if not self.up:
            raise ConnectionRefusedError(SECRET)
        return self.revision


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
    assert check(FakeDatabase(), FakeRedis()) == {"postgres": "ok", "redis": "ok", "schema": "ok"}


def test_database_down_fails_postgres_and_schema() -> None:
    result = check(FakeDatabase(up=False), FakeRedis())
    assert result == {"postgres": "fail", "redis": "ok", "schema": "fail"}


def test_redis_down_fails_only_redis() -> None:
    result = check(FakeDatabase(), FakeRedis(up=False))
    assert result == {"postgres": "ok", "redis": "fail", "schema": "ok"}


@pytest.mark.parametrize(("revision", "head"), [("0000", "0001"), (None, "0001"), ("0001", None)])
def test_schema_behind_or_unknown_fails(revision: str | None, head: str | None) -> None:
    result = check(FakeDatabase(revision=revision), FakeRedis(), head)
    assert result == {"postgres": "ok", "redis": "ok", "schema": "fail"}


def test_slow_check_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.05)
    assert check(FakeDatabase(delay=5), FakeRedis())["postgres"] == "fail"


def test_migrations_head_is_read_from_the_folder() -> None:
    assert migrations_head() == "0001"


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
        "checks": {"postgres": "fail", "redis": "fail", "schema": "fail"},
    }
    assert "canary" not in response.text
