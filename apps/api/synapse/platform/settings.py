"""The one settings class. Values come only from environment variables."""

from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import SecretStr, ValidationError, ValidationInfo, field_validator
from pydantic_core import PydanticCustomError
from pydantic_settings import BaseSettings, SettingsConfigDict
from sentry_sdk.utils import BadDsn, Dsn
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

POSTGRES_SCHEME = "postgresql+asyncpg://"
REDIS_SCHEMES = ("redis://", "rediss://")
APP_ROLE = "synapse_app"
MIGRATE_ROLE = "synapse_migrate"
# The app must log in as the RLS-bound role, and migrations as the schema owner.
_URL_ROLES = {"database_url": APP_ROLE, "migrate_database_url": MIGRATE_ROLE}

OptionalUrl = Literal["migrate_database_url", "admin_database_url"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
USER_REF_SECRET_MIN_LENGTH = 32
OTLP_SCHEMES = ("http", "https")


class SettingsError(Exception):
    """Settings are missing or invalid. The message never contains a value."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_ignore_empty=True, frozen=True, extra="ignore")

    instance_mode: Literal["hosted", "self_host"]
    database_url: SecretStr
    # Needed only by `alembic` (migrate role) and `synapse roles bootstrap` (admin role).
    migrate_database_url: SecretStr | None = None
    admin_database_url: SecretStr | None = None
    redis_url: SecretStr
    # Telemetry. Log lines carry `user_ref` (an HMAC of the user id with this secret), never the id.
    user_ref_secret: SecretStr
    release: str = "dev"
    log_level: LogLevel = "INFO"
    otel_exporter_otlp_endpoint: str | None = None
    sentry_dsn: SecretStr | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _blank_is_missing(cls, value: Any, info: ValidationInfo) -> Any:
        if isinstance(value, str) and not value.strip():
            field = cls.model_fields[info.field_name] if info.field_name else None
            if field is not None and not field.is_required():
                return field.get_default(call_default_factory=True)
            raise PydanticCustomError("missing", "Field required")
        return value

    @field_validator("database_url", "migrate_database_url", "admin_database_url")
    @classmethod
    def _is_asyncpg_url(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        if value is None:
            return None
        if not value.get_secret_value().startswith(POSTGRES_SCHEME):
            raise PydanticCustomError("url_scheme", "Must start with postgresql+asyncpg://")
        parsed = _parse(value.get_secret_value())
        if parsed is None:
            raise PydanticCustomError("url_parsing", "Not a valid database URL")
        role = _URL_ROLES.get(str(info.field_name))
        if role is not None and parsed.username != role:
            raise PydanticCustomError("url_role", "Must connect as {role}", {"role": role})
        return value

    @field_validator("redis_url")
    @classmethod
    def _is_redis_url(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(REDIS_SCHEMES):
            raise PydanticCustomError("url_scheme", "Must start with redis:// or rediss://")
        return value

    @field_validator("user_ref_secret")
    @classmethod
    def _is_long_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < USER_REF_SECRET_MIN_LENGTH:
            raise PydanticCustomError(
                "secret_too_short",
                "Must be at least {length} characters",
                {"length": USER_REF_SECRET_MIN_LENGTH},
            )
        return value

    @field_validator("sentry_dsn")
    @classmethod
    def _is_sentry_dsn(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        try:
            Dsn(value.get_secret_value())
            valid = True
        except (BadDsn, ValueError):  # BadDsn quotes the DSN; a bad port is a ValueError
            valid = False
        if not valid:
            raise PydanticCustomError("dsn_parsing", "Not a valid Sentry DSN")
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_level(cls, value: Any) -> Any:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("otel_exporter_otlp_endpoint")
    @classmethod
    def _is_http_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            parts = urlsplit(value)
            _ = parts.port  # urlsplit accepts `host:abc`; reading the port raises ValueError
            valid = parts.scheme in OTLP_SCHEMES and bool(parts.hostname)
        except ValueError:  # a bad port or an unclosed IPv6 bracket
            valid = False
        if not valid:
            raise PydanticCustomError("url_scheme", "Must start with http:// or https://")
        return value

    def require(self, name: OptionalUrl) -> str:
        """Return an optional setting that this command needs, or fail naming it."""
        value: SecretStr | None = getattr(self, name)
        if value is None:
            raise SettingsError(f"Missing setting {name.upper()}. See .env.example.")
        return value.get_secret_value()


def _parse(url: str) -> URL | None:
    # None instead of the parse error, whose message may hold parts of the URL.
    try:
        return make_url(url)
    except (ArgumentError, ValueError):
        return None


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as error:
        problem = _describe(error)
    # Raised outside the except block so the original error, which holds values, is not chained.
    raise SettingsError(problem)


def _describe(error: ValidationError) -> str:
    missing: list[str] = []
    invalid: list[str] = []
    for item in error.errors(include_url=False, include_input=False):
        name = str(item["loc"][0]).upper()
        if item["type"] == "url_role":
            name += f" (must connect as {item.get('ctx', {}).get('role')})"
        elif item["type"] == "secret_too_short":
            name += f" (at least {item.get('ctx', {}).get('length')} characters)"
        (missing if item["type"] == "missing" else invalid).append(name)
    parts = []
    if missing:
        parts.append(f"missing required settings: {', '.join(missing)}")
    if invalid:
        parts.append(f"invalid settings: {', '.join(invalid)}")
    return "Cannot start: " + "; ".join(parts) + ". See .env.example."
