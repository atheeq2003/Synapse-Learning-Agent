"""The one settings class. Values come only from environment variables."""

from typing import Any, Literal

from pydantic import SecretStr, ValidationError, field_validator
from pydantic_core import PydanticCustomError
from pydantic_settings import BaseSettings, SettingsConfigDict


class SettingsError(Exception):
    """Settings are missing or invalid. The message never contains a value."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_ignore_empty=True, frozen=True, extra="ignore")

    instance_mode: Literal["hosted", "self_host"]
    database_url: SecretStr
    redis_url: SecretStr

    @field_validator("*", mode="before")
    @classmethod
    def _blank_is_missing(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            raise PydanticCustomError("missing", "Field required")
        return value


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
        (missing if item["type"] == "missing" else invalid).append(name)
    parts = []
    if missing:
        parts.append(f"missing required settings: {', '.join(missing)}")
    if invalid:
        parts.append(f"invalid settings: {', '.join(invalid)}")
    return "Cannot start: " + "; ".join(parts) + ". See .env.example."
