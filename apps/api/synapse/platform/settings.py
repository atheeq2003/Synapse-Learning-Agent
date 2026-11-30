"""The one settings class. Values come only from environment variables."""

from typing import Any, Literal

from pydantic import SecretStr, ValidationError, ValidationInfo, field_validator
from pydantic_core import PydanticCustomError
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

POSTGRES_SCHEME = "postgresql+asyncpg://"
REDIS_SCHEMES = ("redis://", "rediss://")
APP_ROLE = "synapse_app"
MIGRATE_ROLE = "synapse_migrate"
# The app must log in as the RLS-bound role, and migrations as the schema owner.
_URL_ROLES = {"database_url": APP_ROLE, "migrate_database_url": MIGRATE_ROLE}

OptionalUrl = Literal["migrate_database_url", "admin_database_url"]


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

    @field_validator("*", mode="before")
    @classmethod
    def _blank_is_missing(cls, value: Any, info: ValidationInfo) -> Any:
        if isinstance(value, str) and not value.strip():
            if info.field_name and not cls.model_fields[info.field_name].is_required():
                return None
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
        (missing if item["type"] == "missing" else invalid).append(name)
    parts = []
    if missing:
        parts.append(f"missing required settings: {', '.join(missing)}")
    if invalid:
        parts.append(f"invalid settings: {', '.join(invalid)}")
    return "Cannot start: " + "; ".join(parts) + ". See .env.example."
