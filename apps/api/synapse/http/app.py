"""FastAPI application factory."""

from fastapi import FastAPI

from synapse.platform.settings import Settings, load_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    app = FastAPI(title="Synapse API")
    app.state.settings = settings or load_settings()
    return app
