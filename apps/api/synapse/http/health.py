"""Liveness and readiness probes, served at the root (not under /v1).

The readiness body names each check and says `ok` or `fail`; error text never leaves the server.
It also carries the running `release` (the RELEASE setting), so a deploy can tell the new release
from the one it replaces.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal, Protocol

import structlog
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from synapse.http.client import rate_limited
from synapse.http.effects import effects
from synapse.platform.embedder import EMBEDDING_DIM, EMBEDDING_MODEL

CHECK_TIMEOUT_SECONDS = 2.0

Status = Literal["ok", "fail"]

router = APIRouter(dependencies=[Depends(rate_limited("health"))])
log = structlog.get_logger("synapse.health")


class _Database(Protocol):
    async def ping(self) -> bool: ...
    async def schema_revision(self) -> str | None: ...
    async def embedding_config(self) -> tuple[str, int] | None: ...


class _Redis(Protocol):
    def ping(self) -> Awaitable[bool] | bool: ...


async def readiness(
    database: _Database,
    redis: _Redis,
    schema_head: str | None,
    embedding: tuple[str, int] = (EMBEDDING_MODEL, EMBEDDING_DIM),
) -> dict[str, Status]:
    async def redis_ok() -> bool:
        return bool(await redis.ping())  # type: ignore[misc]

    async def schema_ok() -> bool:
        return schema_head is not None and await database.schema_revision() == schema_head

    async def embedding_ok() -> bool:
        # Vectors from two models must never share a column (AD-9).
        return await database.embedding_config() == embedding

    probes = {
        "postgres": database.ping,
        "redis": redis_ok,
        "schema": schema_ok,
        "embedding": embedding_ok,
    }
    results = await asyncio.gather(*(_check(name, probe) for name, probe in probes.items()))
    return dict(zip(probes, results, strict=True))


async def _check(name: str, probe: Callable[[], Awaitable[bool]]) -> Status:
    error: str | None = None
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
            if await probe():
                return "ok"
    except Exception as exc:
        # Only the class name: error text can hold hosts, statements or credentials.
        error = type(exc).__name__
    log.warning("readiness_check_failed", check=name, error=error)
    return "fail"


@router.get("/livez", include_in_schema=False, openapi_extra=effects("read"))
async def livez() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz", include_in_schema=False, openapi_extra=effects("read"))
async def readyz(request: Request) -> JSONResponse:
    state = request.app.state
    checks = await readiness(state.database, state.redis, state.schema_head)
    ready = all(result == "ok" for result in checks.values())
    return JSONResponse(
        {
            "status": "ok" if ready else "fail",
            "release": state.settings.release,
            "checks": checks,
        },
        status_code=200 if ready else 503,
    )
