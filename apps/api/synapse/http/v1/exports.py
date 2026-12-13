"""Export everything: `POST /v1/exports` asks for an archive of the signed-in learner's memory,
`GET /v1/exports/{id}` reports its status, and `GET /v1/exports/{id}/download` audits the download
and redirects to a five-minute signed link. The archive's own file route (`/v1/exports/files/...`)
serves the local store and is not in the public document: its signature is its access check.
"""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

import structlog
from celery import Celery
from fastapi import APIRouter, BackgroundTasks, Depends, Path, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field

from synapse.errors import NotFoundError
from synapse.http.client import ClientIpHash, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from synapse.memory import export as exports
from synapse.memory import export_rows as rows
from synapse.memory.storage import LocalStore, ObjectStore, build_store, is_storage_key
from synapse.platform.jobs import DEFAULT_QUEUE, EXPORT_TASK, send_async, trace_headers
from synapse.platform.settings import Settings
from synapse.platform.telemetry.errors import report_exception

log = structlog.get_logger("synapse.http")
router = APIRouter()

ExportId = Annotated[UUID, Path()]


class ExportStatus(BaseModel):
    """One archive request. `expires_at` is set once it is ready (24 hours after)."""

    id: UUID
    status: Literal["queued", "ready", "failed", "expired"]
    created_at: datetime
    ready_at: datetime | None = None
    expires_at: datetime | None = Field(default=None)


def _body(row: rows.ExportRow) -> ExportStatus:
    return ExportStatus(
        id=row.id,
        status=row.status,
        created_at=row.created_at,
        ready_at=row.ready_at,
        expires_at=row.expires_at,
    )


def _store(request: Request) -> ObjectStore | LocalStore:
    """The archive store, made on first use (its settings are read only when an export runs)."""
    store = getattr(request.app.state, "export_store", None)
    if store is None:
        settings: Settings = request.app.state.settings
        store = build_store(settings)
        request.app.state.export_store = store
    return store


async def _dispatch(app: Celery, export_id: UUID, headers: dict[str, str]) -> None:
    """Send the archive job's message. A failure is logged and reported: the sweep sends it again
    once the row is overdue."""
    try:
        await send_async(
            app,
            EXPORT_TASK,
            export_id,
            queue=DEFAULT_QUEUE,
            traceparent=headers.get("traceparent"),
            request_id=headers.get("request_id"),
        )
    except Exception as error:
        log.warning("export_dispatch_failed", error_type=type(error).__name__)
        report_exception(error)


@router.post("/exports", status_code=202, openapi_extra=effects("write") | csrf_header())
async def request_export(
    request: Request,
    background: BackgroundTasks,
    _limit: Annotated[Limit, Depends(rate_limited("export", per_user=True))],
    principal: CurrentSession,
    ip: ClientIpHash,
) -> ExportStatus:
    """Start an archive of everything the learner's memory holds: knowledge states, notes, the
    evidence log, tutor threads and misconception flags. If one is already being prepared, that
    one is returned. Poll `GET /v1/exports/{id}` until it is `ready`, then open its download.
    Needs the `X-Synapse-CSRF` header."""
    headers = trace_headers()
    row, created = await exports.request(
        principal.uow,
        now=datetime.now(UTC),
        traceparent=headers.get("traceparent"),
        request_id=headers.get("request_id"),
        ip_hash=ip,
    )
    if created:
        background.add_task(_dispatch, request.app.state.celery, row.id, headers)
    return _body(row)


@router.get("/exports/{export_id}", openapi_extra=effects("read"))
async def get_export(
    export_id: ExportId,
    _limit: Annotated[Limit, Depends(rate_limited("read", per_user=True))],
    principal: CurrentSession,
) -> ExportStatus:
    """The status of one of the learner's archives. 404 when it is not theirs."""
    return _body(await exports.status(principal.uow, export_id))


@router.get(
    "/exports/{export_id}/download",
    status_code=302,
    response_class=RedirectResponse,
    responses={302: {"description": "Redirect to the archive, valid for five minutes"}},
    openapi_extra=effects("write"),
)
async def download_export(
    export_id: ExportId,
    request: Request,
    _limit: Annotated[Limit, Depends(rate_limited("read", per_user=True))],
    principal: CurrentSession,
    ip: ClientIpHash,
) -> Response:
    """Audit the download and redirect to a link to the JSON archive, valid for five minutes.
    409 `export_not_ready` while it is being prepared or has failed; 410 `export_expired` after
    24 hours. 404 when it is not the learner's."""
    now = datetime.now(UTC)
    row = await exports.download(principal.uow, export_id, now=now, ip_hash=ip)
    if row.storage_key is None:  # pragma: no cover - download() checked the status
        raise NotFoundError
    url = _store(request).download_url(row.storage_key, now=now)
    return RedirectResponse(url, status_code=302)


@router.get("/exports/files/{key}", include_in_schema=False, openapi_extra=effects("read"))
async def get_export_file(
    key: str,
    request: Request,
    expires: int,
    sig: str,
    _limit: Annotated[Limit, Depends(rate_limited("read"))],
) -> FileResponse:
    """The archive behind a signed link (local store only). Without a valid signature and time,
    the answer is 404, the same as a missing file."""
    store = _store(request)
    if not isinstance(store, LocalStore) or not is_storage_key(key):
        raise NotFoundError
    path = store.file_for_link(key, expires, sig, now=datetime.now(UTC))
    if path is None:
        raise NotFoundError
    return FileResponse(
        path,
        media_type="application/json",
        filename="synapse-memory-export.json",
        headers={"Cache-Control": "private, no-store"},
    )
