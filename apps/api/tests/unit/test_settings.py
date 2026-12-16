import re
import traceback
from pathlib import Path

import pytest
from fastapi import FastAPI

from synapse import __main__ as entry
from synapse.http.app import create_app
from synapse.platform.settings import OptionalUrl, Settings, SettingsError, load_settings
from tests.unit.conftest import EMAIL_ENV

REPO = Path(__file__).resolve().parents[4]


def test_app_is_created_with_valid_settings(env: pytest.MonkeyPatch) -> None:
    app = create_app()
    assert isinstance(app, FastAPI)
    assert app.state.settings.instance_mode == "self_host"


@pytest.mark.parametrize("name", ["INSTANCE_MODE", "DATABASE_URL", "REDIS_URL"])
def test_missing_setting_is_named(env: pytest.MonkeyPatch, name: str) -> None:
    env.delenv(name)
    with pytest.raises(SettingsError) as caught:
        create_app()
    assert str(caught.value) == (
        f"Cannot start: missing required settings: {name}. See .env.example."
    )


def test_all_missing_settings_are_in_one_message(env: pytest.MonkeyPatch) -> None:
    env.delenv("DATABASE_URL")
    env.delenv("REDIS_URL")
    with pytest.raises(SettingsError, match="DATABASE_URL, REDIS_URL"):
        load_settings()


@pytest.mark.parametrize("blank", ["", "   "])
@pytest.mark.parametrize("name", ["INSTANCE_MODE", "DATABASE_URL", "REDIS_URL"])
def test_blank_counts_as_missing(env: pytest.MonkeyPatch, name: str, blank: str) -> None:
    env.setenv(name, blank)
    with pytest.raises(SettingsError, match=f"missing required settings: {name}"):
        load_settings()


def test_invalid_value_is_named_and_never_shown(env: pytest.MonkeyPatch) -> None:
    env.setenv("INSTANCE_MODE", "cloud-canary")
    with pytest.raises(SettingsError, match="invalid settings: INSTANCE_MODE") as caught:
        load_settings()
    assert "canary" not in "".join(traceback.format_exception(caught.value))


def test_entry_point_prints_one_line_and_fails(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.delenv("DATABASE_URL")
    assert entry.main() == 1
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert "DATABASE_URL" in lines[0]


def test_entry_point_serves_the_app(env: pytest.MonkeyPatch) -> None:
    served: list[tuple[object, dict[str, object]]] = []
    env.setattr("uvicorn.run", lambda app, **options: served.append((app, options)))
    assert entry.main() == 0
    app, options = served[0]
    assert isinstance(app, FastAPI)
    assert options == {
        "host": "127.0.0.1",
        "port": 8000,
        "access_log": False,
        "log_config": None,
    }


# Read by apps/web (not by the API's Settings), listed in the same file.
WEB_ONLY_SETTINGS = {
    "NEXT_PUBLIC_API_BASE_URL",
    "NEXT_PUBLIC_SENTRY_DSN",
    "NEXT_PUBLIC_RELEASE",
    "SENTRY_AUTH_TOKEN",
    # Read by `synapse smoke`, not by the API.
    "SMOKE_EMAIL",
    "SMOKE_PASSWORD",
}
# Read by the compose stack (infra/compose) to start its containers, not by the API's Settings.
COMPOSE_ONLY_SETTINGS = {
    "POSTGRES_PASSWORD",
    "SITE_ADDRESS",
    "HTTP_PORT",
    "HTTPS_PORT",
    "SYNAPSE_API_IMAGE",
    "LANGFUSE_WEB_URL",
    "LANGFUSE_DB_PASSWORD",
    "LANGFUSE_CLICKHOUSE_PASSWORD",
    "LANGFUSE_S3_PASSWORD",
    "LANGFUSE_NEXTAUTH_SECRET",
    "LANGFUSE_SALT",
    "LANGFUSE_ENCRYPTION_KEY",
}


def test_env_example_lists_every_setting_with_a_comment() -> None:
    lines = (REPO / ".env.example").read_text(encoding="utf-8").splitlines()
    names = set()
    for previous, line in zip(["", *lines], lines, strict=False):
        if match := re.match(r"([A-Z0-9_]+)=", line):
            names.add(match[1])
            assert previous.startswith("#"), f"{match[1]} has no comment"
    assert names == (
        {name.upper() for name in Settings.model_fields} | WEB_ONLY_SETTINGS | COMPOSE_ONLY_SETTINGS
    )


def test_env_example_user_ref_secret_does_not_start_the_app(env: pytest.MonkeyPatch) -> None:
    # A shared, public HMAC key would let anyone link user ids to `user_ref`s.
    lines = (REPO / ".env.example").read_text(encoding="utf-8").splitlines()
    (line,) = [line for line in lines if line.startswith("USER_REF_SECRET=")]
    env.setenv("USER_REF_SECRET", line.split("=", 1)[1])
    with pytest.raises(SettingsError, match="USER_REF_SECRET"):
        load_settings()


def test_optional_database_urls_default_to_none(env: pytest.MonkeyPatch) -> None:
    settings = load_settings()
    assert settings.migrate_database_url is None
    assert settings.admin_database_url is None


@pytest.mark.parametrize("blank", ["", "   "])
@pytest.mark.parametrize("name", ["MIGRATE_DATABASE_URL", "ADMIN_DATABASE_URL"])
def test_blank_optional_url_is_unset(env: pytest.MonkeyPatch, name: str, blank: str) -> None:
    env.setenv(name, blank)
    assert getattr(load_settings(), name.lower()) is None


@pytest.mark.parametrize("name", ["DATABASE_URL", "MIGRATE_DATABASE_URL", "ADMIN_DATABASE_URL"])
@pytest.mark.parametrize(
    "url",
    [
        "postgres://user:canary@localhost/synapse",
        "postgresql://user:canary@localhost/synapse",
        "postgresql+psycopg://user:canary@localhost/synapse",
        "canary",
    ],
)
def test_database_url_needs_asyncpg(env: pytest.MonkeyPatch, name: str, url: str) -> None:
    env.setenv(name, url)
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == f"Cannot start: invalid settings: {name}. See .env.example."
    assert "canary" not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("name", ["DATABASE_URL", "MIGRATE_DATABASE_URL", "ADMIN_DATABASE_URL"])
@pytest.mark.parametrize("port", ["54x2", "[::1"])
def test_unparsable_database_url_is_named_without_value(
    env: pytest.MonkeyPatch, name: str, port: str
) -> None:
    env.setenv(name, f"postgresql+asyncpg://synapse_app:canary@host:{port}/db")
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == f"Cannot start: invalid settings: {name}. See .env.example."
    assert "canary" not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize(
    ("name", "role", "user"),
    [
        ("DATABASE_URL", "synapse_app", "postgres"),
        ("DATABASE_URL", "synapse_app", "synapse_migrate"),
        ("DATABASE_URL", "synapse_app", ""),
        ("MIGRATE_DATABASE_URL", "synapse_migrate", "postgres"),
        ("MIGRATE_DATABASE_URL", "synapse_migrate", "synapse_app"),
        ("CONTENT_DATABASE_URL", "synapse_content", "synapse_app"),
        ("CONTENT_DATABASE_URL", "synapse_content", "postgres"),
        ("SCHED_DATABASE_URL", "synapse_sched", "synapse_app"),
        ("SCHED_DATABASE_URL", "synapse_sched", "postgres"),
        ("MAINT_DATABASE_URL", "synapse_maint", "synapse_app"),
        ("MAINT_DATABASE_URL", "synapse_maint", "postgres"),
    ],
)
def test_database_url_must_use_its_role(
    env: pytest.MonkeyPatch, name: str, role: str, user: str
) -> None:
    login = f"{user}:canary@" if user else ""
    env.setenv(name, f"postgresql+asyncpg://{login}localhost/synapse")
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == (
        f"Cannot start: invalid settings: {name} (must connect as {role}). See .env.example."
    )
    assert "canary" not in "".join(traceback.format_exception(caught.value))


def test_admin_url_may_use_any_role(env: pytest.MonkeyPatch) -> None:
    env.setenv("ADMIN_DATABASE_URL", "postgresql+asyncpg://postgres:pw@localhost/synapse")
    assert load_settings().admin_database_url is not None


def test_wrong_app_role_stops_startup(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.setenv("DATABASE_URL", "postgresql+asyncpg://postgres:canary@localhost/synapse")
    assert entry.main() == 1
    err = capsys.readouterr().err
    assert "DATABASE_URL (must connect as synapse_app)" in err
    assert "canary" not in err


@pytest.mark.parametrize("url", ["http://canary:6379", "localhost:6379", "unix:///canary"])
def test_redis_url_needs_redis_scheme(env: pytest.MonkeyPatch, url: str) -> None:
    env.setenv("REDIS_URL", url)
    with pytest.raises(SettingsError, match="invalid settings: REDIS_URL") as caught:
        load_settings()
    assert "canary" not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("url", ["redis://localhost:6379/0", "rediss://localhost:6380/0"])
def test_redis_url_accepts_tls(env: pytest.MonkeyPatch, url: str) -> None:
    env.setenv("REDIS_URL", url)
    assert load_settings().redis_url.get_secret_value() == url


def test_bad_url_stops_startup_naming_it(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.setenv("DATABASE_URL", "postgres://app:canary@localhost/synapse")
    assert entry.main() == 1
    err = capsys.readouterr().err
    assert "DATABASE_URL" in err
    assert "canary" not in err


@pytest.mark.parametrize(
    "name",
    [
        "migrate_database_url",
        "admin_database_url",
        "content_database_url",
        "sched_database_url",
        "maint_database_url",
    ],
)
def test_require_names_the_missing_setting(env: pytest.MonkeyPatch, name: OptionalUrl) -> None:
    settings = load_settings()
    with pytest.raises(SettingsError) as caught:
        settings.require(name)
    assert str(caught.value) == f"Missing setting {name.upper()}. See .env.example."


def test_require_returns_the_value(env: pytest.MonkeyPatch) -> None:
    env.setenv("ADMIN_DATABASE_URL", "postgresql+asyncpg://postgres:pw@localhost/synapse")
    url = load_settings().require("admin_database_url")
    assert url == "postgresql+asyncpg://postgres:pw@localhost/synapse"


def test_telemetry_settings_have_defaults(env: pytest.MonkeyPatch) -> None:
    settings = load_settings()
    assert settings.release == "dev"
    assert settings.log_level == "INFO"
    assert settings.otel_exporter_otlp_endpoint is None
    assert settings.sentry_dsn is None


@pytest.mark.parametrize("name", ["RELEASE", "LOG_LEVEL", "OTEL_EXPORTER_OTLP_ENDPOINT"])
def test_blank_optional_telemetry_setting_uses_its_default(
    env: pytest.MonkeyPatch, name: str
) -> None:
    env.setenv(name, "   ")
    default = Settings.model_fields[name.lower()].default
    assert getattr(load_settings(), name.lower()) == default


def test_user_ref_secret_is_required(env: pytest.MonkeyPatch) -> None:
    env.delenv("USER_REF_SECRET")
    with pytest.raises(SettingsError, match="missing required settings: USER_REF_SECRET"):
        load_settings()


def test_matrix_short_user_ref_secret_is_named_without_value(env: pytest.MonkeyPatch) -> None:
    env.setenv("USER_REF_SECRET", "canary-" + "x" * 24)  # 31 characters
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == (
        "Cannot start: invalid settings: USER_REF_SECRET (at least 32 characters). "
        "See .env.example."
    )
    assert "canary" not in "".join(traceback.format_exception(caught.value))


def test_short_user_ref_secret_stops_startup(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.setenv("USER_REF_SECRET", "canary")
    assert entry.main() == 1
    err = capsys.readouterr().err
    assert "USER_REF_SECRET" in err
    assert "canary" not in err


@pytest.mark.parametrize("level", ["debug", "Warning", " ERROR "])
def test_log_level_is_case_insensitive(env: pytest.MonkeyPatch, level: str) -> None:
    env.setenv("LOG_LEVEL", level)
    assert load_settings().log_level == level.strip().upper()


def test_unknown_log_level_is_invalid(env: pytest.MonkeyPatch) -> None:
    env.setenv("LOG_LEVEL", "LOUD")
    with pytest.raises(SettingsError, match="invalid settings: LOG_LEVEL"):
        load_settings()


@pytest.mark.parametrize("url", ["http://localhost:4318", "https://otel.example.com/base/"])
def test_otlp_endpoint_accepts_http_urls(env: pytest.MonkeyPatch, url: str) -> None:
    env.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", url)
    assert load_settings().otel_exporter_otlp_endpoint == url


@pytest.mark.parametrize(
    "url", ["grpc://canary:4317", "canary:4318", "http://", "http://[::1", "http://canary:abc"]
)
def test_otlp_endpoint_must_be_an_http_url(env: pytest.MonkeyPatch, url: str) -> None:
    env.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", url)
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == (
        "Cannot start: invalid settings: OTEL_EXPORTER_OTLP_ENDPOINT. See .env.example."
    )
    assert "canary" not in "".join(traceback.format_exception(caught.value))


def test_sentry_dsn_is_secret(env: pytest.MonkeyPatch) -> None:
    env.setenv("SENTRY_DSN", "https://canary@sentry.invalid/1")
    settings = load_settings()
    assert settings.sentry_dsn is not None
    assert "canary" not in repr(settings)


@pytest.mark.parametrize(
    "dsn", ["canary", "http://canary", "ftp://canary@host/1", "https://canary@host:abc/1"]
)
def test_malformed_sentry_dsn_is_named_without_value(env: pytest.MonkeyPatch, dsn: str) -> None:
    env.setenv("SENTRY_DSN", dsn)
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == "Cannot start: invalid settings: SENTRY_DSN. See .env.example."
    assert "canary" not in "".join(traceback.format_exception(caught.value))


EMAIL_SETTINGS = ["WEB_BASE_URL", "RESEND_API_KEY", "EMAIL_FROM"]


def email_on(env: pytest.MonkeyPatch, **values: str) -> None:
    env.setenv("FEATURE_EMAIL", "true")
    for name, value in {**EMAIL_ENV, **values}.items():
        env.setenv(name, value)


def test_email_settings_are_optional_when_email_is_off(env: pytest.MonkeyPatch) -> None:
    settings = load_settings()
    assert settings.web_base_url is None
    assert settings.resend_api_key is None
    assert settings.email_from is None


@pytest.mark.parametrize("mode", ["hosted", "self_host"])
def test_email_on_without_its_settings_names_them_all(env: pytest.MonkeyPatch, mode: str) -> None:
    env.setenv("INSTANCE_MODE", mode)
    if mode == "self_host":
        env.setenv("FEATURE_EMAIL", "true")
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == (
        "Cannot start: missing required settings: "
        + ", ".join(f"{name} (needed when FEATURE_EMAIL is on)" for name in EMAIL_SETTINGS)
        + ". See .env.example."
    )


@pytest.mark.parametrize("name", EMAIL_SETTINGS)
@pytest.mark.parametrize("blank", ["", "  "])
def test_each_missing_email_setting_is_named(
    env: pytest.MonkeyPatch, name: str, blank: str
) -> None:
    email_on(env, **{name: blank})
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == (
        f"Cannot start: missing required settings: {name} (needed when FEATURE_EMAIL is on). "
        "See .env.example."
    )


def test_hosted_without_email_needs_no_email_settings(env: pytest.MonkeyPatch) -> None:
    env.setenv("INSTANCE_MODE", "hosted")
    env.setenv("FEATURE_EMAIL", "false")
    assert load_settings().flags().email is False


def test_email_settings_with_email_on(env: pytest.MonkeyPatch) -> None:
    email_on(env, WEB_BASE_URL="https://app.synapse.test/")
    settings = load_settings()
    assert settings.web_base_url == "https://app.synapse.test"  # trailing slash dropped
    assert settings.resend_api_key is not None
    assert settings.email_from == EMAIL_ENV["EMAIL_FROM"]
    assert "re_unit_test_key" not in repr(settings)


def test_web_base_url_is_trimmed(env: pytest.MonkeyPatch) -> None:
    email_on(env, WEB_BASE_URL="  https://app.synapse.test/ ")
    assert load_settings().web_base_url == "https://app.synapse.test"


def test_invalid_email_flag_skips_the_email_settings_check(env: pytest.MonkeyPatch) -> None:
    env.setenv("FEATURE_EMAIL", "canary")
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == "Cannot start: invalid settings: FEATURE_EMAIL. See .env.example."


@pytest.mark.parametrize(
    "url",
    [
        "app.synapse.test",
        "ftp://canary.test",
        "https://",
        "https://canary.test:abc",
        "https://canary.test/?a=1",
        "https://canary.test/#x",
        "https://canary:secret@app.synapse.test",
        "https://canary@app.synapse.test",
    ],
)
def test_web_base_url_must_be_a_plain_http_url(env: pytest.MonkeyPatch, url: str) -> None:
    email_on(env, WEB_BASE_URL=url)
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == "Cannot start: invalid settings: WEB_BASE_URL. See .env.example."


def test_email_from_needs_an_address(env: pytest.MonkeyPatch) -> None:
    email_on(env, EMAIL_FROM="Synapse")
    with pytest.raises(SettingsError, match="invalid settings: EMAIL_FROM"):
        load_settings()


def test_missing_email_settings_stop_startup(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.setenv("INSTANCE_MODE", "hosted")
    assert entry.main() == 1
    err = capsys.readouterr().err
    assert all(name in err for name in EMAIL_SETTINGS)


def test_cookie_settings_default_to_host_only_and_secure(env: pytest.MonkeyPatch) -> None:
    settings = load_settings()
    assert settings.cookie_domain is None
    assert settings.cookie_secure is True


@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_cookie_settings_use_their_defaults(env: pytest.MonkeyPatch, blank: str) -> None:
    env.setenv("COOKIE_DOMAIN", blank)
    env.setenv("COOKIE_SECURE", blank)
    settings = load_settings()
    assert (settings.cookie_domain, settings.cookie_secure) == (None, True)


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("synapse.test", "synapse.test"),
        (" .Synapse.Test ", ".synapse.test"),
        ("localhost", "localhost"),
    ],
)
def test_cookie_domain_is_trimmed_and_lower_cased(
    env: pytest.MonkeyPatch, raw: str, stored: str
) -> None:
    env.setenv("COOKIE_DOMAIN", raw)
    assert load_settings().cookie_domain == stored


@pytest.mark.parametrize(
    "domain",
    [
        "https://canary.test",
        "canary.test:8000",
        "canary.test/path",
        "canary test",
        "-canary.test",
        "a;b",
    ],
)
def test_cookie_domain_must_be_a_bare_domain(env: pytest.MonkeyPatch, domain: str) -> None:
    env.setenv("COOKIE_DOMAIN", domain)
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == "Cannot start: invalid settings: COOKIE_DOMAIN. See .env.example."
    assert "canary" not in "".join(traceback.format_exception(caught.value))


def test_cookie_secure_can_be_turned_off(env: pytest.MonkeyPatch) -> None:
    env.setenv("COOKIE_SECURE", "false")
    assert load_settings().cookie_secure is False


def test_cookie_secure_must_be_a_boolean(env: pytest.MonkeyPatch) -> None:
    env.setenv("COOKIE_SECURE", "canary")
    with pytest.raises(SettingsError, match="invalid settings: COOKIE_SECURE"):
        load_settings()


def test_rate_limit_settings_default_to_no_proxy_and_the_shipped_file(
    env: pytest.MonkeyPatch,
) -> None:
    settings = load_settings()
    assert settings.trusted_proxy_hops == 0
    assert settings.limits_file is None


def test_trusted_proxy_hops_is_read_from_the_environment(env: pytest.MonkeyPatch) -> None:
    env.setenv("TRUSTED_PROXY_HOPS", "2")
    assert load_settings().trusted_proxy_hops == 2


@pytest.mark.parametrize("value", ["-1", "many"])
def test_trusted_proxy_hops_must_be_a_count(env: pytest.MonkeyPatch, value: str) -> None:
    env.setenv("TRUSTED_PROXY_HOPS", value)
    with pytest.raises(SettingsError, match="invalid settings: TRUSTED_PROXY_HOPS"):
        load_settings()


@pytest.mark.parametrize(
    ("mode", "override", "expected"),
    [
        ("hosted", None, True),
        ("self_host", None, False),
        ("self_host", "true", True),
        ("hosted", "false", False),
    ],
)
def test_text_goes_to_langfuse_only_on_hosted_unless_overridden(
    env: pytest.MonkeyPatch, mode: str, override: str | None, expected: bool
) -> None:
    env.setenv("INSTANCE_MODE", mode)
    for name, value in EMAIL_ENV.items():  # a hosted instance sends email, so it needs these
        env.setenv(name, value)
    if override is not None:
        env.setenv("LLM_TRACE_CONTENT", override)
    assert load_settings().llm_text_traced() is expected


@pytest.mark.parametrize(
    ("name", "other"),
    [
        ("LANGFUSE_SECRET_KEY", "LANGFUSE_PUBLIC_KEY"),
        ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"),
    ],
)
def test_langfuse_keys_come_as_a_pair(env: pytest.MonkeyPatch, name: str, other: str) -> None:
    env.setenv(name, "canary-key")
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert "LANGFUSE_SECRET_KEY (set together with LANGFUSE_PUBLIC_KEY)" in str(caught.value)
    assert "canary" not in str(caught.value)
    env.setenv(other, "canary-other")
    settings = load_settings()
    assert settings.langfuse_public_key is not None and settings.langfuse_secret_key is not None


def test_langfuse_host_must_be_a_web_address(env: pytest.MonkeyPatch) -> None:
    env.setenv("LANGFUSE_HOST", "langfuse.example.com")
    with pytest.raises(SettingsError, match="invalid settings: LANGFUSE_HOST"):
        load_settings()


def test_llm_settings_are_optional_and_the_key_stays_secret(env: pytest.MonkeyPatch) -> None:
    settings = load_settings()
    assert settings.anthropic_api_key is None
    assert settings.langfuse_public_key is None
    env.setenv("ANTHROPIC_API_KEY", "sk-ant-canary")
    assert "canary" not in repr(load_settings())


def test_content_url_must_use_the_content_role_and_is_optional(env: pytest.MonkeyPatch) -> None:
    assert load_settings().content_database_url is None
    env.setenv("CONTENT_DATABASE_URL", "postgresql+asyncpg://synapse_content:pw@localhost/synapse")
    settings = load_settings()
    assert settings.require("content_database_url").startswith(
        "postgresql+asyncpg://synapse_content"
    )


def test_sched_url_is_optional_and_map_limits_have_defaults(env: pytest.MonkeyPatch) -> None:
    settings = load_settings()
    assert settings.sched_database_url is None
    assert (settings.map_max_depth, settings.map_max_nodes) == (3, 40)
    assert settings.map_build_timeout_seconds == 600
    env.setenv("MAP_BUILD_TIMEOUT_SECONDS", "90")
    assert load_settings().map_build_timeout_seconds == 90
    env.delenv("MAP_BUILD_TIMEOUT_SECONDS")
    env.setenv("SCHED_DATABASE_URL", "postgresql+asyncpg://synapse_sched:pw@localhost/synapse")
    env.setenv("MAP_MAX_DEPTH", "2")
    env.setenv("MAP_MAX_NODES", "10")
    settings = load_settings()
    assert settings.require("sched_database_url").startswith("postgresql+asyncpg://synapse_sched")
    assert (settings.map_max_depth, settings.map_max_nodes) == (2, 10)


def test_the_llm_call_deadline_has_a_default_and_stays_under_the_reservation_lifetime(
    env: pytest.MonkeyPatch,
) -> None:
    assert load_settings().llm_call_deadline_seconds == 300
    env.setenv("LLM_CALL_DEADLINE_SECONDS", "60")
    assert load_settings().llm_call_deadline_seconds == 60
    for bad in ("900", "5"):  # 900 s is how long a budget reservation lives
        env.setenv("LLM_CALL_DEADLINE_SECONDS", bad)
        with pytest.raises(SettingsError):
            load_settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MAP_MAX_DEPTH", "0"),
        ("MAP_MAX_DEPTH", "7"),
        ("MAP_MAX_NODES", "1"),
        ("MAP_MAX_NODES", "x"),
    ],
)
def test_map_limits_must_be_in_range(env: pytest.MonkeyPatch, name: str, value: str) -> None:
    env.setenv(name, value)
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == f"Cannot start: invalid settings: {name}. See .env.example."


def test_fixture_llm_is_refused_on_the_hosted_instance(env: pytest.MonkeyPatch) -> None:
    env.setenv("INSTANCE_MODE", "hosted")
    env.setenv("LLM_PROVIDER", "fixture")
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert "LLM_PROVIDER" in str(caught.value)
    assert "fixture" not in str(caught.value).lower().replace("llm_provider", "")


def test_fixture_llm_is_allowed_on_a_self_hosted_instance(env: pytest.MonkeyPatch) -> None:
    env.setenv("INSTANCE_MODE", "self_host")
    env.setenv("LLM_PROVIDER", "fixture")
    assert load_settings().llm_provider == "fixture"


def test_blank_llm_provider_means_the_configured_roles(env: pytest.MonkeyPatch) -> None:
    env.setenv("LLM_PROVIDER", "")
    assert load_settings().llm_provider is None


def test_unknown_llm_provider_is_rejected(env: pytest.MonkeyPatch) -> None:
    env.setenv("LLM_PROVIDER", "openai")
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert "LLM_PROVIDER" in str(caught.value)


def test_fixture_latency_defaults_to_no_wait(env: pytest.MonkeyPatch) -> None:
    assert load_settings().llm_fixture_latency_ms == 0


def test_fixture_latency_is_read_in_milliseconds(env: pytest.MonkeyPatch) -> None:
    env.setenv("LLM_FIXTURE_LATENCY_MS", "800")
    assert load_settings().llm_fixture_latency_ms == 800


def test_fixture_latency_above_ten_seconds_is_rejected(env: pytest.MonkeyPatch) -> None:
    env.setenv("LLM_FIXTURE_LATENCY_MS", "10001")
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert "LLM_FIXTURE_LATENCY_MS" in str(caught.value)
