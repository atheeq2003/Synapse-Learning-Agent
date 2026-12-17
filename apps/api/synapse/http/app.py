"""FastAPI application factories.

`build_app()` is the API surface (routes, error handlers, OpenAPI) and needs no settings, so the
OpenAPI document can be exported anywhere. `create_app(settings)` adds what a running server needs.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Final
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from synapse.agents.config import load_agents_config
from synapse.agents.core.events import EVENT_MODELS as AGENT_EVENT_MODELS
from synapse.agents.stream import AgentStreamer
from synapse.budget.config import load_budget_config
from synapse.budget.service import Budgeter
from synapse.byo_keys.cipher import cipher_from_settings
from synapse.byo_keys.port import learner_keys_for
from synapse.graph.core.events import EVENT_MODELS
from synapse.graph.extendstream import ExtensionStreamer
from synapse.graph.mapstream import READ_TIMEOUT_SECONDS, MapStreamer
from synapse.graph.service import ConceptWriter
from synapse.http import health, v1
from synapse.http.middleware import (
    NoStoreMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from synapse.http.problems import PROBLEM_MEDIA_TYPE, install_problem_handlers
from synapse.http.v1 import agent_runs, map_stream, threads
from synapse.platform.db import ContentDatabase, Database, migrations_head
from synapse.platform.email import Mailer, ResendMailer
from synapse.platform.embedder import FastEmbedder
from synapse.platform.jobs import build_celery
from synapse.platform.llm.gateway import build_gateway
from synapse.platform.oauth import OAuthClient
from synapse.platform.ratelimit import RateLimiter, load_limits
from synapse.platform.settings import Settings, load_settings
from synapse.platform.telemetry import configure_telemetry, instrument_app, instrument_engine
from synapse.tutor.core.events import EVENT_MODELS as TUTOR_EVENT_MODELS


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    # Read first: if it fails, no client has been opened yet.
    app.state.schema_head = migrations_head()
    limits = load_limits(settings.limits_file)
    agents_config = load_agents_config()
    database = Database(settings.database_url.get_secret_value())
    instrument_engine(database.engine.sync_engine)
    redis = Redis.from_url(
        settings.redis_url.get_secret_value(),
        socket_connect_timeout=health.CHECK_TIMEOUT_SECONDS,
        socket_timeout=health.CHECK_TIMEOUT_SECONDS,
    )
    # Map streams block on Redis for up to a ping interval, so they get a client of their own.
    stream_redis = Redis.from_url(
        settings.redis_url.get_secret_value(),
        socket_connect_timeout=health.CHECK_TIMEOUT_SECONDS,
        socket_timeout=READ_TIMEOUT_SECONDS,
    )
    mailer = _mailer(settings)
    budget_config = load_budget_config(settings.budgets_file)
    app.state.database = database
    app.state.agents_config = agents_config
    app.state.budget_config = budget_config
    # Present only where budgets run; the gateway is built with it, so self-host writes no rows.
    app.state.budget = (
        Budgeter(database, budget_config, lambda: datetime.now(UTC))
        if settings.flags().budgets
        else None
    )
    # Topic resolution writes shared concepts, so it needs the content role's URL. Without it
    # the topic routes answer 503 `topic_unavailable` instead of the API refusing to start.
    content_db = (
        ContentDatabase(settings.content_database_url.get_secret_value())
        if settings.content_database_url is not None
        else None
    )
    app.state.content_database = content_db
    # A learner's own key: the cipher (None until KEY_ENCRYPTION_KEY is set) and the gateway's port.
    app.state.byo_cipher = cipher_from_settings(settings)
    app.state.gateway = build_gateway(
        settings,
        budget=app.state.budget,
        keys=learner_keys_for(settings, database, app.state.byo_cipher, lambda: datetime.now(UTC)),
    )
    app.state.concepts = (
        ConceptWriter(
            content_db,
            FastEmbedder(settings.embedding_cache_dir),
            app.state.gateway,
            lambda: datetime.now(UTC),
        )
        if content_db is not None
        else None
    )
    app.state.redis = redis
    app.state.map_streamer = MapStreamer(database, stream_redis, max_depth=settings.map_max_depth)
    app.state.extension_streamer = ExtensionStreamer(database, stream_redis)
    app.state.agent_streamer = AgentStreamer(database, stream_redis)
    app.state.agents_config = agents_config
    app.state.celery = build_celery(settings)  # sends the map-build message (AD-14)
    app.state.mailer = mailer  # tests put a FakeMailer here
    app.state.limiter = RateLimiter(redis, limits)
    app.state.oauth = OAuthClient(settings, redis)  # tests give it a fake provider transport
    try:
        yield
    finally:
        await app.state.gateway.flush()
        if mailer is not None:
            await mailer.aclose()
        await redis.aclose()
        await stream_redis.aclose()
        app.state.celery.close()
        if content_db is not None:
            await content_db.dispose()
        await database.dispose()


def _mailer(settings: Settings) -> Mailer | None:
    """Resend when the instance sends email, otherwise none (nothing is sent)."""
    if not settings.flags().email or settings.resend_api_key is None or not settings.email_from:
        return None
    return ResendMailer(settings.resend_api_key.get_secret_value(), settings.email_from)


CORS_ALLOWED_HEADERS: Final = [
    "Content-Type",
    "traceparent",
    "baggage",
    "sentry-trace",
    "X-Request-ID",
    "X-Synapse-CSRF",
    # The map stream's `EventSource` resumes with it; from another origin it needs a preflight.
    "Last-Event-ID",
]
TITLE: Final = "Synapse API"
API_VERSION: Final = "1"


def build_app(
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
) -> FastAPI:
    app = FastAPI(
        title=TITLE,
        version=API_VERSION,
        openapi_url="/v1/openapi.json",
        docs_url="/v1/docs",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        generate_unique_id_function=lambda route: route.name,  # operation ids: function names
        lifespan=lifespan,
    )
    app.include_router(health.router)
    app.include_router(v1.router)
    install_problem_handlers(app)

    generate = app.openapi  # caches its result on the app; the rewrite below is idempotent

    def openapi() -> dict[str, Any]:
        return _with_stream_events(_problems_as_problem_json(generate()))

    app.openapi = openapi  # type: ignore[method-assign]
    return app


def _with_stream_events(schema: dict[str, Any]) -> dict[str, Any]:
    """Put the map stream's event models in the components, so the generated client has them."""
    components = schema.setdefault("components", {}).setdefault("schemas", {})
    template = "#/components/schemas/{model}"
    for model in EVENT_MODELS:
        body = model.model_json_schema(ref_template=template)
        components.update(body.pop("$defs", {}))
        components[model.__name__] = body
    components[map_stream.EVENT_SCHEMA] = {
        "title": "MapStreamEvent",
        "description": "The JSON of one `data:` line of the map stream; `type` says which.",
        "oneOf": [{"$ref": template.format(model=m.__name__)} for m in EVENT_MODELS],
        "discriminator": {
            "propertyName": "type",
            "mapping": {
                m.model_fields["type"].default: template.format(model=m.__name__)
                for m in EVENT_MODELS
            },
        },
    }
    for tutor_model in TUTOR_EVENT_MODELS:
        body = tutor_model.model_json_schema(ref_template=template)
        components.update(body.pop("$defs", {}))
        components[tutor_model.__name__] = body
    agent_template = "#/components/schemas/{model}"
    for agent_model in AGENT_EVENT_MODELS:
        body = agent_model.model_json_schema(ref_template=agent_template)
        components.update(body.pop("$defs", {}))
        components[agent_model.__name__] = body
    components[agent_runs.EVENT_SCHEMA] = {
        "title": "AgentEvent",
        "description": "The JSON of one `data:` line of an agent run stream; `type` says which.",
        "oneOf": [{"$ref": agent_template.format(model=m.__name__)} for m in AGENT_EVENT_MODELS],
        "discriminator": {
            "propertyName": "type",
            "mapping": {
                m.model_fields["type"].default: agent_template.format(model=m.__name__)
                for m in AGENT_EVENT_MODELS
            },
        },
    }
    components[threads.EVENT_SCHEMA] = {
        "title": "TutorStreamEvent",
        "description": "The JSON of one `data:` line of a tutor reply stream; `type` says which.",
        "oneOf": [{"$ref": template.format(model=m.__name__)} for m in TUTOR_EVENT_MODELS],
        "discriminator": {
            "propertyName": "type",
            "mapping": {
                m.model_fields["type"].default: template.format(model=m.__name__)
                for m in TUTOR_EVENT_MODELS
            },
        },
    }
    return schema


def _problems_as_problem_json(schema: dict[str, Any]) -> dict[str, Any]:
    # FastAPI documents every response model as application/json; problems are not.
    for operations in schema.get("paths", {}).values():
        for operation in operations.values():
            for status, response in operation.get("responses", {}).items():
                content = response.get("content", {})
                if (status == "default" or status[0] in "45") and "application/json" in content:
                    content[PROBLEM_MEDIA_TYPE] = content.pop("application/json")
    return schema


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    configure_telemetry(settings)
    app = build_app(lifespan)
    app.state.settings = settings
    app.add_middleware(NoStoreMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RequestContextMiddleware)
    origin = web_origin(settings)
    if origin is not None:
        # Added after the request-context layer, so a preflight is answered before it runs.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[origin],
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=CORS_ALLOWED_HEADERS,
            expose_headers=["Retry-After", "X-Request-ID"],
            max_age=600,
        )
    instrument_app(app)
    return app


def web_origin(settings: Settings) -> str | None:
    """The web app's origin (scheme, host, port) from `WEB_BASE_URL`; none when it is unset."""
    if settings.web_base_url is None:
        return None
    parts = urlsplit(settings.web_base_url)
    return f"{parts.scheme}://{parts.netloc}"
