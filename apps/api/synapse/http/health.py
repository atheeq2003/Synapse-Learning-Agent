"""Liveness and readiness probes, served at the root (not under /v1).

The readiness body names each check and says `ok` or `fail`; error text never leaves the server.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal, Protocol

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

CHECK_TIMEOUT_SECONDS = 2.0

Status = Literal["ok", "fail"]

router = APIRouter()


class _Database(Protocol):
    async def ping(self) -> bool: ...
    async def schema_revision(self) -> str | None: ...


class _Redis(Protocol):
    def ping(self) -> Awaitable[bool] | bool: ...


async def readiness(
    database: _Database, redis: _Redis, schema_head: str | None
) -> dict[str, Status]:
    async def redis_ok() -> bool:
        return bool(await redis.ping())  # type: ignore[misc]

    async def schema_ok() -> bool:
        return schema_head is not None and await database.schema_revision() == schema_head

    results = await asyncio.gather(_check(database.ping), _check(redis_ok), _check(schema_ok))
    return dict(zip(("postgres", "redis", "schema"), results, strict=True))


async def _check(probe: Callable[[], Awaitable[bool]]) -> Status:
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
            return "ok" if await probe() else "fail"
    except Exception:
        return "fail"


@router.get("/livez", include_in_schema=False)
async def livez() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz", include_in_schema=False)
async def readyz(request: Request) -> JSONResponse:
    state = request.app.state
    checks = await readiness(state.database, state.redis, state.schema_head)
    ready = all(result == "ok" for result in checks.values())
    return JSONResponse(
        {"status": "ok" if ready else "fail", "checks": checks},
        status_code=200 if ready else 503,
    )
