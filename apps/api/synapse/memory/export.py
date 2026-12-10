"""Export everything: ask for an archive of the learner's memory, read its status, download it,
build it in the background and delete it after 24 hours.

The row (`exports`) is the truth. A request makes one queued row (a second request while
one is queued returns that row) and the caller sends the job's message after the commit. The job
claims the row with a lease, reads the learner's rows under their own transaction, stores the
archive, and marks the row ready. A transient failure hands the row back with a growing delay;
when the delays run out the row is `failed`. The sweep deletes archives past their 24 hours and
sends again the messages of queued rows that are overdue.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import UUID

import httpx
import structlog
from opentelemetry import trace
from sqlalchemy.exc import OperationalError

from synapse.audit import service as audit
from synapse.audit.service import Actor, EventType, Result
from synapse.errors import NotFoundError
from synapse.memory import export_archive as archive
from synapse.memory import export_rows as rows
from synapse.memory.core import exports as rules
from synapse.memory.errors import ExportExpiredError, ExportNotReadyError
from synapse.memory.storage import ObjectStore
from synapse.platform.db import Database, SchedDatabase, UnitOfWork
from synapse.platform.ids import new_id
from synapse.platform.telemetry import bind_user
from synapse.platform.telemetry.errors import report_exception
from synapse.platform.telemetry.logs import user_ref

log = structlog.get_logger("synapse.memory")
tracer = trace.get_tracer("synapse.memory")

# The first message may take this long before the sweep sends the row again.
FIRST_MESSAGE_GRACE: Final = timedelta(seconds=60)
SWEEP_BATCH: Final = 50
# Failures that may pass: a store or database that is down or slow. Anything else is a bug and
# fails the row at once.
TRANSIENT: Final[tuple[type[Exception], ...]] = (OSError, httpx.HTTPError, OperationalError)
FAILED_CODE: Final = "export_failed"

Outcome = Literal["done", "skipped", "retry", "failed"]
type Dispatch = Callable[[UUID, str | None, str | None], Awaitable[None]]
type Claim = Callable[[UUID], Awaitable[bool]]


@dataclass(frozen=True, slots=True)
class Attempt:
    outcome: Outcome
    countdown: int | None = None  # seconds before the retry, for "retry" only


# The request and the reads of its status (the routes call these).


async def request(
    uow: UnitOfWork,
    *,
    now: datetime,
    traceparent: str | None,
    request_id: str | None,
    ip_hash: str | None = None,
) -> tuple[rows.ExportRow, bool]:
    """Queue an archive for the signed-in learner. Returns the row and whether this call created
    it: a second request while one is queued gives that row back and writes nothing."""
    with tracer.start_as_current_span("memory.export_request"):
        session, user_id = uow.session, uow.scope.user_id
        created = await rows.insert_queued(
            session,
            export_id=new_id(),
            user_id=user_id,
            now=now,
            next_attempt_at=now + FIRST_MESSAGE_GRACE,
            traceparent=traceparent,
            request_id=request_id,
        )
        if created is None:
            existing = await rows.queued_of(session, user_id)
            if existing is None:  # pragma: no cover - the conflict means one is queued
                raise NotFoundError
            found = await rows.get(session, user_id, existing)
            if found is None:  # pragma: no cover - the row is the learner's, just read
                raise NotFoundError
            return found, False
        await audit.record(
            uow, EventType.EXPORT_REQUESTED, Actor.user(user_id), Result.SUCCESS, ip_hash, now=now
        )
        found = await rows.get(session, user_id, created)
        if found is None:  # pragma: no cover - the row was just written
            raise NotFoundError
    bind_user(user_id)
    log.info("export_requested", user_ref=user_ref(user_id))
    return found, True


async def status(uow: UnitOfWork, export_id: UUID) -> rows.ExportRow:
    """The export's row. `NotFoundError` when it is not the learner's."""
    found = await rows.get(uow.session, uow.scope.user_id, export_id)
    if found is None:
        raise NotFoundError
    return found


async def download(
    uow: UnitOfWork, export_id: UUID, *, now: datetime, ip_hash: str | None = None
) -> rows.ExportRow:
    """Check that the archive can be downloaded and audit the download. The caller redirects to
    the signed link. `ExportNotReadyError` while it is queued or failed, `ExportExpiredError`
    once it is past its 24 hours."""
    with tracer.start_as_current_span("memory.export_download"):
        found = await status(uow, export_id)
        if found.status == "expired" or (
            found.status == "ready"
            and found.expires_at is not None
            and rules.is_expired(found.expires_at, now)
        ):
            raise ExportExpiredError
        if found.status != "ready" or found.storage_key is None:
            raise ExportNotReadyError
        await audit.record(
            uow,
            EventType.EXPORT_DOWNLOADED,
            Actor.user(uow.scope.user_id),
            Result.SUCCESS,
            ip_hash,
            now=now,
        )
    log.info("export_downloaded")
    return found


# The job.


async def run(
    *,
    sched_db: SchedDatabase,
    database: Database,
    store: ObjectStore,
    export_id: UUID,
    now: datetime,
) -> Attempt:
    """Build the archive of one queued row. Safe to run again: a row that is not queued, or is
    held by another run, is skipped. No transaction is open while the archive is read or stored."""
    with tracer.start_as_current_span("memory.export_run"):
        async with sched_db.system_tx() as system:
            owner = await rows.owner_of(system.session, export_id)
        if owner is None:
            return Attempt("skipped")
        async with database.user_tx(owner) as uow:
            attempt = await rows.claim(
                uow.session,
                export_id=export_id,
                user_id=owner,
                now=now,
                lease_until=now + rules.LEASE,
            )
        if attempt is None:
            return Attempt("skipped")
        if attempt > rules.MAX_ATTEMPTS:
            # The run ended without a verdict each time (the worker died mid-build): stop here.
            async with database.user_tx(owner) as uow:
                await rows.mark_failed(
                    uow.session, export_id=export_id, user_id=owner, error_code=FAILED_CODE, now=now
                )
            log.error("export_failed", attempts=attempt, error_type="attempts_exhausted")
            return Attempt("failed")
        try:
            async with database.user_tx(owner) as uow:
                sections = await archive.collect(uow, now=now)
            body = rules.build_archive(sections, now)
            key = rules.storage_key(export_id)
            await store.put(key, body, now=now)
        except Exception as error:
            return await _give_up_or_wait(database, owner, export_id, attempt, now, error)
        async with database.user_tx(owner) as uow:
            marked = await rows.mark_ready(
                uow.session,
                export_id=export_id,
                user_id=owner,
                storage_key=key,
                size_bytes=len(body),
                now=now,
                expires_at=rules.expires_at(now),
            )
        if not marked:
            # Every run of this row writes the same key. If the row is ready, the archive at the
            # key is the one another run just stored: keep it. If the row is gone (the account
            # was deleted) or ended some other way, nothing will point at this archive: remove it.
            async with database.user_tx(owner) as uow:
                current = await rows.get(uow.session, owner, export_id)
            if current is None or current.status != "ready":
                await store.delete(key, now=now)
            return Attempt("skipped")
    log.info("export_ready", size_bytes=len(body), sections=len(sections))
    return Attempt("done")


async def _give_up_or_wait(
    database: Database,
    owner: UUID,
    export_id: UUID,
    attempt: int,
    now: datetime,
    error: Exception,
) -> Attempt:
    """Hand the row back for a later attempt, or fail it when the attempts are used up."""
    countdown = rules.retry_countdown(attempt) if isinstance(error, TRANSIENT) else None
    async with database.user_tx(owner) as uow:
        if countdown is None:
            await rows.mark_failed(
                uow.session, export_id=export_id, user_id=owner, error_code=FAILED_CODE, now=now
            )
        else:
            await rows.release(
                uow.session,
                export_id=export_id,
                user_id=owner,
                next_attempt_at=now + timedelta(seconds=countdown) + FIRST_MESSAGE_GRACE,
            )
    if countdown is None:
        report_exception(error)
        log.error("export_failed", attempts=attempt, error_type=type(error).__name__)
        return Attempt("failed")
    log.warning("export_retry", attempts=attempt, error_type=type(error).__name__)
    return Attempt("retry", countdown)


# The sweep: expire old archives, and send again the messages of queued rows that are overdue.


async def sweep(
    *,
    sched_db: SchedDatabase,
    database: Database,
    store: ObjectStore,
    claim: Claim,
    dispatch: Dispatch,
    now: datetime,
    limit: int = SWEEP_BATCH,
) -> int:
    """Delete archives past their 24 hours (their rows become `expired`), then send again the
    messages of overdue queued rows. One failing row never stops the others. Returns how many
    rows were expired or sent."""
    with tracer.start_as_current_span("memory.export_sweep"):
        expired = await _expire(
            sched_db=sched_db, database=database, store=store, now=now, limit=limit
        )
        async with sched_db.system_tx() as system:
            overdue = await rows.due(system.session, now=now, limit=limit)
        sent = 0
        for row in overdue:
            if not await claim(row.id):
                continue
            try:
                await dispatch(row.id, None, None)
            except Exception as error:
                report_exception(error)
                log.warning("export_dispatch_failed", error_type=type(error).__name__)
                continue
            sent += 1
    if sent:
        log.info("export_resent", count=sent)
    return expired + sent


async def _expire(
    *,
    sched_db: SchedDatabase,
    database: Database,
    store: ObjectStore,
    now: datetime,
    limit: int,
) -> int:
    async with sched_db.system_tx() as system:
        due = await rows.expiring(system.session, now=now, limit=limit)
    expired = 0
    for row in due:
        try:
            if row.storage_key is not None:
                await store.delete(row.storage_key, now=now)
            async with database.user_tx(row.user_id) as uow:
                if await rows.mark_expired(
                    uow.session, export_id=row.id, user_id=row.user_id, now=now
                ):
                    expired += 1
        except Exception as error:
            # The row stays `ready` and the next sweep tries again (a deleted object is done).
            report_exception(error)
            log.warning("export_expire_failed", error_type=type(error).__name__)
    if expired:
        log.info("export_expired", count=expired)
    return expired
