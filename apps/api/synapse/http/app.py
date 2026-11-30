"""FastAPI application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from redis.asyncio import Redis

from synapse.http import health
from synapse.platform.db import Database, migrations_head
from synapse.platform.settings import Settings, load_settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    # Read first: if it fails, no client has been opened yet.
    app.state.schema_head = migrations_head()
    database = Database(settings.database_url.get_secret_value())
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
    app = FastAPI(title="Synapse API", lifespan=lifespan)
    app.state.settings = settings or load_settings()
    app.include_router(health.router)
    return app
