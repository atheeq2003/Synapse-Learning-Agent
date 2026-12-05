"""The Celery app for `celery -A synapse.worker.app worker|beat`; settings come from the env.

The app is built on first use (module attribute `app`), so importing this package needs no
settings.
"""

from functools import cache
from typing import Any

from celery import Celery
from celery.signals import worker_process_shutdown, worker_shutdown

from synapse.platform.jobs import build_celery
from synapse.platform.settings import load_settings


@cache
def get_app() -> Celery:
    from synapse.worker.runtime import shutdown_runtime
    from synapse.worker.tasks import register

    app = build_celery(load_settings())
    register(app)
    # A prefork child ends with `worker_process_shutdown`; the solo and threads pools with
    # `worker_shutdown`. Ending the runtime twice is harmless.
    worker_process_shutdown.connect(lambda **_: shutdown_runtime(), weak=False)
    worker_shutdown.connect(lambda **_: shutdown_runtime(), weak=False)
    return app


def __getattr__(name: str) -> Any:
    if name in ("app", "celery_app"):
        return get_app()
    raise AttributeError(name)
