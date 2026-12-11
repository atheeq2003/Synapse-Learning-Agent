from collections.abc import Iterator

import pytest
import structlog
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from synapse.platform.settings import Settings, load_settings
from synapse.platform.telemetry.logs import configure_logging
from tests.llm import schemas  # noqa: F401 - the fixture, shared by the LLM tests
from tests.telemetry import LogCapture, memory_spans

VALID_ENV = {
    "INSTANCE_MODE": "self_host",
    "DATABASE_URL": "postgresql+asyncpg://synapse_app@localhost/canary",
    "REDIS_URL": "redis://localhost:6379/0",
    "USER_REF_SECRET": "unit-test-user-ref-secret-0123456789abcdef",
    "EXPORT_LINK_SECRET": "unit-test-export-link-secret-0123456789abcdef",
    "REMINDER_LINK_SECRET": "unit-test-reminder-link-secret-0123456789abcdef",
}
OPTIONAL_ENV = (
    "SCHED_DATABASE_URL",
    "MAINT_DATABASE_URL",
    "MAP_MAX_DEPTH",
    "MAP_MAX_NODES",
    "MIGRATE_DATABASE_URL",
    "ADMIN_DATABASE_URL",
    "RELEASE",
    "LOG_LEVEL",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "SENTRY_DSN",
    "FEATURE_BUDGETS",
    "FEATURE_DEMO",
    "FEATURE_BYO_KEYS",
    "FEATURE_EMAIL",
    "FEATURE_REQUIRE_EMAIL_CONFIRMATION",
    "FEATURE_REMINDERS",
    "FEATURE_PUSH",
    "FEATURE_BILLING",
    "WEB_BASE_URL",
    "RESEND_API_KEY",
    "EMAIL_FROM",
    "COOKIE_DOMAIN",
    "COOKIE_SECURE",
    "GITHUB_CLIENT_ID",
    "GITHUB_CLIENT_SECRET",
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "API_BASE_URL",
    "EXPORT_STORE",
    "EXPORT_LOCAL_DIR",
    "S3_BUCKET",
    "S3_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY",
    "S3_REGION",
    "S3_ENDPOINT_URL",
    "TRUSTED_PROXY_HOPS",
    "LIMITS_FILE",
    "ANTHROPIC_API_KEY",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_HOST",
    "LLM_TRACE_CONTENT",
    "LANGFUSE_ENVIRONMENT",
    "LANGFUSE_RETAINS_30_DAYS",
    "LANGFUSE_PURGE_CALLS_PER_MINUTE",
    "LLM_CALL_DEADLINE_SECONDS",
)
# What an instance that sends email needs on top of VALID_ENV.
EMAIL_ENV = {
    "WEB_BASE_URL": "https://app.synapse.test",
    "RESEND_API_KEY": "re_unit_test_key",
    "EMAIL_FROM": "Synapse <no-reply@synapse.test>",
}


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name, value in VALID_ENV.items():
        monkeypatch.setenv(name, value)
    for name in OPTIONAL_ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.fixture
def settings(env: pytest.MonkeyPatch) -> Settings:
    return load_settings()


@pytest.fixture
def logs(settings: Settings) -> Iterator[LogCapture]:
    capture = LogCapture(settings)
    yield capture
    structlog.contextvars.clear_contextvars()
    configure_logging(settings)  # back to stdout


@pytest.fixture
def spans(settings: Settings) -> InMemorySpanExporter:
    return memory_spans(settings)


@pytest.fixture
def anyio_backend() -> str:
    """Async tests (`pytest.mark.anyio`) run on asyncio only."""
    return "asyncio"
