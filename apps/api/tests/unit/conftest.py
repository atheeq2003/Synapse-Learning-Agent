import pytest

VALID_ENV = {
    "INSTANCE_MODE": "self_host",
    "DATABASE_URL": "postgresql+asyncpg://synapse_app@localhost/canary",
    "REDIS_URL": "redis://localhost:6379/0",
}
OPTIONAL_ENV = ("MIGRATE_DATABASE_URL", "ADMIN_DATABASE_URL")


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name, value in VALID_ENV.items():
        monkeypatch.setenv(name, value)
    for name in OPTIONAL_ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch
