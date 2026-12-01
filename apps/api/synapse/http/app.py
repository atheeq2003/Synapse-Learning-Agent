"""FastAPI application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from redis.asyncio import Redis

from synapse.http import health
from synapse.http.middleware import RequestContextMiddleware
from synapse.platform.db import Database, migrations_head
from synapse.platform.settings import Settings, load_settings
from synapse.platform.telemetry import configure_telemetry, instrument_app, instrument_engine


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    # Read first: if it fails, no client has been opened yet.
    app.state.schema_head = migrations_head()
    database = Database(settings.database_url.get_secret_value())
    instrument_engine(database.engine.sync_engine)
    redis = Redis.from_url(
        settings.redis_url.get_secret_value(),
        socket_connect_timeout=health.CHECK_TIMEOUT_SECONDS,
        socket_timeout=health.CHECK_TIMEOUT_SECONDS,
    )
    app.state.database = database
    app.state.redis = redis
    try:
        yield
    finally:
        await redis.aclose()
        await database.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    configure_telemetry(settings)
    app = FastAPI(title="Synapse API", lifespan=lifespan)
    app.state.settings = settings
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health.router)
    instrument_app(app)
    return app
