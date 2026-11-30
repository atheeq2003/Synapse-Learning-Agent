import pytest

VALID_ENV = {
    "INSTANCE_MODE": "self_host",
    "DATABASE_URL": "postgresql+asyncpg://localhost/canary",
    "REDIS_URL": "redis://localhost:6379/0",
}


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name, value in VALID_ENV.items():
        monkeypatch.setenv(name, value)
    return monkeypatch
