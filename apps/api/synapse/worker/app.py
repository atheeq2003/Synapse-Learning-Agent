"""The Celery app for `celery -A synapse.worker.app worker|beat`; settings come from the env.

The app is built on first use (module attribute `app`), so importing this package needs no
settings.
"""

from functools import cache
from typing import Any

from celery import Celery

from synapse.platform.jobs import build_celery
from synapse.platform.settings import load_settings


@cache
def get_app() -> Celery:
    from synapse.worker.tasks import register

    app = build_celery(load_settings())
    register(app)
    return app


def __getattr__(name: str) -> Any:
    if name in ("app", "celery_app"):
        return get_app()
    raise AttributeError(name)
