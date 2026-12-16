"""The one settings class. Values come only from environment variables."""

import base64
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
)
from pydantic_core import PydanticCustomError
from pydantic_settings import BaseSettings, SettingsConfigDict
from sentry_sdk.utils import BadDsn, Dsn
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

POSTGRES_SCHEME = "postgresql+asyncpg://"
REDIS_SCHEMES = ("redis://", "rediss://")
APP_ROLE = "synapse_app"
MIGRATE_ROLE = "synapse_migrate"
CONTENT_ROLE = "synapse_content"
SCHED_ROLE = "synapse_sched"
MAINT_ROLE = "synapse_maint"
# The app must log in as the RLS-bound role, and migrations as the schema owner.
_URL_ROLES = {
    "database_url": APP_ROLE,
    "migrate_database_url": MIGRATE_ROLE,
    "content_database_url": CONTENT_ROLE,
    "sched_database_url": SCHED_ROLE,
    "maint_database_url": MAINT_ROLE,
}

OptionalUrl = Literal[
    "migrate_database_url",
    "admin_database_url",
    "content_database_url",
    "sched_database_url",
    "maint_database_url",
]
InstanceMode = Literal["hosted", "self_host"]
OAuthProviderName = Literal["github", "google"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
USER_REF_SECRET_MIN_LENGTH = 32
OTLP_SCHEMES = ("http", "https")
WEB_SCHEMES = ("http", "https")
# A host name, optionally with the leading dot browsers ignore: no scheme, port, path or spaces.
_COOKIE_DOMAIN = re.compile(r"\.?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")


class SettingsError(Exception):
    """Settings are missing or invalid. The message never contains a value."""


class InstanceFlags(BaseModel):
    """What this instance offers, derived from `INSTANCE_MODE` and `FEATURE_*` overrides."""

    model_config = ConfigDict(frozen=True)

    budgets: bool
    agents: bool
    demo: bool
    byo_keys: bool
    email: bool
    require_email_confirmation: bool
    reminders: bool
    push: bool
    billing: bool


# Flags that need email: unset, they follow the resolved `email` flag; set on without it, invalid.
_NEEDS_EMAIL = ("require_email_confirmation", "reminders")
_OAUTH_PROVIDERS: tuple[OAuthProviderName, ...] = ("github", "google")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_ignore_empty=True, frozen=True, extra="ignore")

    instance_mode: InstanceMode
    database_url: SecretStr
    # Needed only by `alembic` (migrate role) and `synapse roles bootstrap` (admin role).
    migrate_database_url: SecretStr | None = None
    admin_database_url: SecretStr | None = None
    # Needed by workers that write the shared concept graph (role synapse_content, AD-22).
    content_database_url: SecretStr | None = None
    # Needed by Beat sweepers, which find work through id-only views (role synapse_sched, AD-22).
    sched_database_url: SecretStr | None = None
    # Needed by the account-deletion job, the only worker that deletes user rows (role
    # synapse_maint).
    maint_database_url: SecretStr | None = None
    # A map build stops at the first of these limits (AD-10).
    map_max_depth: int = Field(default=3, ge=1, le=6)
    map_max_nodes: int = Field(default=40, ge=2, le=200)
    # A build that has not finished by then fails (it holds the topic's one build slot).
    map_build_timeout_seconds: int = Field(default=600, ge=10, le=3600)
    # "More depth" on a concept adds at most this many levels below it, and at most this many
    # new concepts in one go. Both are capped in code at 3 levels and 40 concepts.
    map_extend_max_depth: int = Field(default=2, ge=1, le=3)
    map_extend_max_nodes: int = Field(default=12, ge=2, le=40)
    # One deadline for a whole LLM call, retries included. Kept under the 900 s a budget
    # reservation lives, so a call that times out has released its hold before the sweeper does.
    llm_call_deadline_seconds: int = Field(default=300, ge=10, le=840)
    # Where the baked-in embedding model files live (set in the image); unset: fastembed default.
    embedding_cache_dir: str | None = None
    redis_url: SecretStr
    # Telemetry. Log lines carry `user_ref` (an HMAC of the user id with this secret), never the id.
    user_ref_secret: SecretStr
    release: str = "dev"
    log_level: LogLevel = "INFO"
    otel_exporter_otlp_endpoint: str | None = None
    sentry_dsn: SecretStr | None = None
    # Feature flags. Unset, each follows INSTANCE_MODE: all on when hosted, all off on self-host.
    # `feature_email` comes before the flags that need it, so their validator can read it.
    feature_budgets: bool | None = None
    feature_demo: bool | None = None
    feature_byo_keys: bool | None = None
    feature_email: bool | None = None
    feature_require_email_confirmation: bool | None = None
    feature_reminders: bool | None = None
    feature_push: bool | None = None
    feature_billing: bool | None = None
    # The agent layer (ask box, runs). Unlike the others it is on for both modes unless turned off.
    feature_agents: bool | None = None
    # Outgoing email. Needed when the `email` flag is on; then startup names any that are missing.
    # Declared after the flags so the check can read them; checked even when unset.
    web_base_url: str | None = Field(default=None, validate_default=True)
    resend_api_key: SecretStr | None = Field(default=None, validate_default=True)
    email_from: str | None = Field(default=None, validate_default=True)
    # Signs the one-click unsubscribe link in reminder emails. Needed when reminders are on.
    reminder_link_secret: SecretStr | None = Field(default=None, validate_default=True)
    # Session cookies. Unset domain: host-only cookies. Secure off only for plain-HTTP local use.
    cookie_domain: str | None = None
    cookie_secure: bool = True
    # Rate limits. How many proxies in front of the API append to `X-Forwarded-For` (0: none, the
    # socket peer is the client), and an optional replacement for `config/limits.yaml`.
    trusted_proxy_hops: int = Field(default=0, ge=0)
    limits_file: str | None = None
    # Optional replacement for `config/budgets.yaml` (monthly limits, reservation sizing).
    budgets_file: str | None = None
    # Name of the header a trusted proxy sets to the client's country code (Cloudflare:
    # CF-IPCountry, Vercel: X-Vercel-IP-Country). Read only when `trusted_proxy_hops` > 0.
    country_header: str | None = None
    # OAuth sign-in. A provider is on when both its client id and secret are set. Declared before
    # `api_base_url`, whose check (needed when any provider is on) reads them.
    github_client_id: str | None = None
    github_client_secret: SecretStr | None = Field(default=None, validate_default=True)
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = Field(default=None, validate_default=True)
    # Public address of this API, used for the OAuth redirect URI the provider calls back.
    api_base_url: str | None = Field(default=None, validate_default=True)
    # LLM gateway. The provider key is read only by the Anthropic adapter. Langfuse records every
    # call when both its keys are set (host empty: Langfuse Cloud). `llm_trace_content` decides
    # whether prompt and response text go to Langfuse: unset, only on the hosted instance.
    anthropic_api_key: SecretStr | None = None
    # `fixture` answers every LLM role from the recorded replies in config/llm-fixtures: no key and
    # no network. Blank: the providers in config/llm.yaml. Refused on the hosted instance.
    llm_provider: Literal["fixture"] | None = None
    # Each fixture reply waits this many milliseconds first (0 to 10000), so a load test sees model
    # latency. Read only with LLM_PROVIDER=fixture.
    llm_fixture_latency_ms: int = Field(default=0, ge=0, le=10000)
    # Encrypts learners' own provider keys (AES-256-GCM). 32 random bytes, base64 encoded. Needed
    # only where `byo_keys` is on; the key-saving routes answer 503 without it.
    key_encryption_key: SecretStr | None = None
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = Field(default=None, validate_default=True)
    langfuse_host: str | None = None
    llm_trace_content: bool | None = None
    # Every trace this instance writes is tagged with this name; the nightly purge lists only traces
    # carrying it, so instances that share a Langfuse project never delete each other's traces.
    langfuse_environment: str = Field(
        default="default", min_length=1, max_length=40, pattern=r"^[a-z0-9_-]+$"
    )
    # Debug-text purge (ADR 0009). Set true when the Langfuse plan already keeps traces 30 days: the
    # nightly job then only checks. `langfuse_purge_calls_per_minute` is the plan's call rate.
    langfuse_retains_30_days: bool = False
    langfuse_purge_calls_per_minute: int = Field(default=30, ge=1, le=600)
    # Memory exports. `local` keeps archives in a folder (self-host); `s3` stores them in an
    # S3-compatible bucket (Amazon S3, or another endpoint through S3_ENDPOINT_URL). The link secret
    # signs the local download links; it is needed only with `local`.
    export_store: Literal["local", "s3"] = "local"
    export_local_dir: str = "exports"
    export_link_secret: SecretStr | None = Field(default=None, validate_default=True)
    s3_endpoint_url: str | None = None
    s3_region: str = "us-east-1"
    s3_bucket: str | None = Field(default=None, validate_default=True)
    s3_access_key_id: str | None = Field(default=None, validate_default=True)
    s3_secret_access_key: SecretStr | None = Field(default=None, validate_default=True)

    @field_validator("*", mode="before")
    @classmethod
    def _blank_is_missing(cls, value: Any, info: ValidationInfo) -> Any:
        if isinstance(value, str) and not value.strip():
            field = cls.model_fields[info.field_name] if info.field_name else None
            if field is not None and not field.is_required():
                return field.get_default(call_default_factory=True)
            raise PydanticCustomError("missing", "Field required")
        return value

    @field_validator(
        "database_url",
        "migrate_database_url",
        "admin_database_url",
        "content_database_url",
        "sched_database_url",
        "maint_database_url",
    )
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

    @field_validator("feature_require_email_confirmation", "feature_reminders")
    @classmethod
    def _needs_email(cls, value: bool | None, info: ValidationInfo) -> bool | None:
        mode = info.data.get("instance_mode")
        # An invalid mode or FEATURE_EMAIL is reported on its own; checking here would mislead.
        if mode is None or "feature_email" not in info.data:
            return value
        if value and not _resolve(mode, info.data["feature_email"]):
            raise PydanticCustomError("needs_email", "Needs FEATURE_EMAIL on")
        return value

    @field_validator("github_client_secret", "google_client_secret")
    @classmethod
    def _oauth_pair(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        client_id = info.data.get(str(info.field_name).replace("secret", "id"))
        if (client_id is None) != (value is None):
            raise PydanticCustomError("oauth_pair", "Set together with its client id")
        return value

    @field_validator("export_link_secret")
    @classmethod
    def _export_link_secret(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        if info.data.get("export_store") != "local":
            return value
        if value is None:
            raise PydanticCustomError("needed_for_export", "Needed when EXPORT_STORE is local")
        if len(value.get_secret_value()) < USER_REF_SECRET_MIN_LENGTH:
            raise PydanticCustomError(
                "secret_too_short",
                "Must be at least {length} characters",
                {"length": USER_REF_SECRET_MIN_LENGTH},
            )
        return value

    @field_validator("s3_bucket", "s3_access_key_id", "s3_secret_access_key")
    @classmethod
    def _needed_for_s3(cls, value: Any, info: ValidationInfo) -> Any:
        if value is None and info.data.get("export_store") == "s3":
            raise PydanticCustomError("needed_for_export", "Needed when EXPORT_STORE is s3")
        return value

    @field_validator("langfuse_secret_key")
    @classmethod
    def _langfuse_pair(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        if (info.data.get("langfuse_public_key") is None) != (value is None):
            raise PydanticCustomError("langfuse_pair", "Set together with its public key")
        return value

    @field_validator("api_base_url")
    @classmethod
    def _needed_for_oauth(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None and any(
            info.data.get(f"{name}_client_secret") is not None for name in _OAUTH_PROVIDERS
        ):
            raise PydanticCustomError("needed_for_oauth", "Needed when an OAuth provider is on")
        return value

    @field_validator("web_base_url", "api_base_url", "langfuse_host")
    @classmethod
    def _is_web_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        try:
            parts = urlsplit(value)
            _ = parts.port  # raises ValueError on a bad port
            valid = (
                parts.scheme in WEB_SCHEMES
                and bool(parts.hostname)
                and parts.username is None
                and parts.password is None
                and not parts.query
                and not parts.fragment
            )
        except ValueError:
            valid = False
        if not valid:
            raise PydanticCustomError("url_scheme", "Must start with http:// or https://")
        return value.rstrip("/")

    @field_validator("email_from")
    @classmethod
    def _has_address(cls, value: str | None) -> str | None:
        if value is not None and "@" not in value:
            raise PydanticCustomError("email_from", "Must hold an email address")
        return value

    @field_validator("key_encryption_key")
    @classmethod
    def _key_is_32_bytes(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        try:
            raw = base64.b64decode(value.get_secret_value(), validate=True)
        except ValueError:
            raw = b""
        if len(raw) != 32:
            raise PydanticCustomError(
                "invalid_key",
                "KEY_ENCRYPTION_KEY must be 32 random bytes, base64 encoded",
            )
        return value

    @field_validator("web_base_url", "resend_api_key", "email_from")
    @classmethod
    def _needed_for_email(cls, value: Any, info: ValidationInfo) -> Any:
        mode = info.data.get("instance_mode")
        # An invalid mode or FEATURE_EMAIL is reported on its own; checking here would mislead.
        if value is not None or mode is None or "feature_email" not in info.data:
            return value
        if _resolve(mode, info.data["feature_email"]):
            raise PydanticCustomError("needed_for_email", "Needed when FEATURE_EMAIL is on")
        return value

    @field_validator("llm_provider")
    @classmethod
    def _fixture_llm_only_off_hosted(cls, value: Any, info: ValidationInfo) -> Any:
        if value is not None and info.data.get("instance_mode") == "hosted":
            raise PydanticCustomError(
                "fixture_llm_hosted", "LLM_PROVIDER=fixture is refused on the hosted instance"
            )
        return value

    @field_validator("reminder_link_secret")
    @classmethod
    def _reminder_link_secret(
        cls, value: SecretStr | None, info: ValidationInfo
    ) -> SecretStr | None:
        mode = info.data.get("instance_mode")
        if mode is None or "feature_email" not in info.data or "feature_reminders" not in info.data:
            return value  # an invalid value is reported on its own
        email = _resolve(mode, info.data["feature_email"])
        override: bool | None = info.data["feature_reminders"]
        if not (email if override is None else override):
            return value
        if value is None:
            raise PydanticCustomError("needed_for_reminders", "Needed when reminders are on")
        if len(value.get_secret_value()) < USER_REF_SECRET_MIN_LENGTH:
            raise PydanticCustomError(
                "secret_too_short",
                "Must be at least {length} characters",
                {"length": USER_REF_SECRET_MIN_LENGTH},
            )
        return value

    @field_validator("cookie_domain")
    @classmethod
    def _is_domain(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().lower()
        if not _COOKIE_DOMAIN.fullmatch(value):
            raise PydanticCustomError("cookie_domain", "Must be a bare domain name")
        return value

    def flags(self) -> InstanceFlags:
        """The instance flags: mode defaults, then explicit `FEATURE_*` overrides."""
        email = _resolve(self.instance_mode, self.feature_email)
        values = {
            name: _resolve(self.instance_mode, getattr(self, f"feature_{name}"))
            for name in InstanceFlags.model_fields
            if name != "agents"
        }
        values["agents"] = True if self.feature_agents is None else self.feature_agents
        for name in _NEEDS_EMAIL:
            override: bool | None = getattr(self, f"feature_{name}")
            values[name] = email if override is None else override
        return InstanceFlags(**values)

    def oauth_providers(self) -> list[OAuthProviderName]:
        """The providers with credentials set, in a fixed order."""
        return [
            name for name in _OAUTH_PROVIDERS if getattr(self, f"{name}_client_secret") is not None
        ]

    def llm_text_traced(self) -> bool:
        """Whether prompt and response text may go to Langfuse (see `llm_trace_content`)."""
        if self.llm_trace_content is None:
            return self.instance_mode == "hosted"
        return self.llm_trace_content

    def require(self, name: OptionalUrl) -> str:
        """Return an optional setting that this command needs, or fail naming it."""
        value: SecretStr | None = getattr(self, name)
        if value is None:
            raise SettingsError(f"Missing setting {name.upper()}. See .env.example.")
        return value.get_secret_value()


def _resolve(mode: InstanceMode, override: bool | None) -> bool:
    return mode == "hosted" if override is None else override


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
        elif item["type"] == "needs_email":
            name += " (needs FEATURE_EMAIL on)"
        elif item["type"] == "needed_for_email":
            name += " (needed when FEATURE_EMAIL is on)"
        elif item["type"] == "oauth_pair":
            name += " (set together with the client id)"
        elif item["type"] == "needed_for_reminders":
            name += " (needed when reminders are on)"
        elif item["type"] == "needed_for_oauth":
            name += " (needed when an OAuth provider is on)"
        elif item["type"] == "langfuse_pair":
            name += " (set together with LANGFUSE_PUBLIC_KEY)"
        is_missing = item["type"] in (
            "missing",
            "needed_for_email",
            "needed_for_oauth",
            "needed_for_export",
            "needed_for_reminders",
        )
        (missing if is_missing else invalid).append(name)
    parts = []
    if missing:
        parts.append(f"missing required settings: {', '.join(missing)}")
    if invalid:
        parts.append(f"invalid settings: {', '.join(invalid)}")
    return "Cannot start: " + "; ".join(parts) + ". See .env.example."
