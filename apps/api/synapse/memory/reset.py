"""Memory reset: wipe a learner's learning memory and keep the account.

The row (`memory_resets`) is the truth. A request makes one queued row per idempotency key (the
same key again returns that row and writes nothing; a request while one is queued returns the
queued one) and the caller sends the job's message after the commit.

The job runs under `maint_tx` for that one learner, in three transactions:

1. Cancel the learner's pending job rows (`memory.registry.RESET_CANCELS`: extractions and
   grades end as `skipped`) and commit, so they stay cancelled while the job retries. A job that
   holds such a row settles only a pending row, so it writes nothing afterwards; one that is
   finishing holds the row, and the cancel waits for it.
2. Remove the learner's archive files (they are outside the database, so they go first, as in
   account deletion). A build that stores its file later finds its row gone and removes the file
   itself.
3. Cancel again (rows made since), take the learner's knowledge-writer lock, check that no tutor
   reply is streaming and that no archive appeared since step 2, delete every table the registry
   marks `reset_clears` in delete order, count those tables again (a write that slipped in fails
   the attempt, and the rollback keeps everything), mark the row done and write one
   `memory_reset` audit event. All or nothing.
4. Read the counts once more after the commit and log any rows found (a writer that skipped the
   checks above). Nothing is deleted there: a row written after the commit is new activity.

It is the only path that deletes evidence. Any failure hands the row back with a growing delay;
when the delays run out the row is `failed` and the page offers a new attempt.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.audit import service as audit
from synapse.audit.service import Actor, EventType, Result
from synapse.errors import NotFoundError
from synapse.learning import service as learning
from synapse.memory import repository
from synapse.memory import reset_rows as rows
from synapse.memory.core import deletion
from synapse.memory.core import resets as rules
from synapse.memory.core.registry import RESET_CANCELS, reset_sequence
from synapse.memory.errors import DeletionNotConfirmedError, ResetWaitError, ResetWrittenError
from synapse.memory.storage import ObjectStore, new_archives, remove_archives
from synapse.platform.db import MaintDatabase, SchedDatabase, UnitOfWork
from synapse.platform.ids import new_id
from synapse.platform.telemetry import bind_user
from synapse.platform.telemetry.errors import report_exception
from synapse.platform.telemetry.logs import user_ref

log = structlog.get_logger("synapse.memory")
tracer = trace.get_tracer("synapse.memory")

SWEEP_BATCH: Final = 50

Outcome = Literal["done", "skipped", "retry", "failed"]
type Dispatch = Callable[[UUID, str | None, str | None], Awaitable[None]]
type Claim = Callable[[UUID], Awaitable[bool]]

ResetRow = rows.ResetRow


@dataclass(frozen=True, slots=True)
class Attempt:
    outcome: Outcome
    countdown: int | None = None  # seconds before the retry, for "retry" only


async def request(
    uow: UnitOfWork,
    *,
    confirm: str,
    key: str,
    now: datetime,
    traceparent: str | None,
    request_id: str | None,
) -> tuple[ResetRow, bool]:
    """Queue a reset of the signed-in learner's memory. Returns the row and whether this call
    created it. `DeletionNotConfirmedError` unless `confirm` is the word `delete`."""
    if not deletion.is_confirmed(confirm):
        raise DeletionNotConfirmedError
    with tracer.start_as_current_span("memory.reset_request"):
        session, user_id = uow.session, uow.scope.user_id
        created = await rows.insert_queued(
            session,
            reset_id=new_id(),
            user_id=user_id,
            key=key,
            now=now,
            next_attempt_at=now + rules.FIRST_MESSAGE_GRACE,
            traceparent=traceparent,
            request_id=request_id,
        )
        existing = (
            created
            or await rows.by_key(session, user_id, key)
            or await rows.queued_of(session, user_id)
        )
        if existing is None:  # pragma: no cover - the conflict names a key or a queued row
            raise NotFoundError
        found = await rows.get(session, user_id, existing)
        if found is None:  # pragma: no cover - the row is the learner's, just read
            raise NotFoundError
    bind_user(user_id)
    log.info("memory_reset_requested", user_ref=user_ref(user_id), new=created is not None)
    return found, created is not None


async def status(uow: UnitOfWork, reset_id: UUID) -> ResetRow:
    """The reset's row. `NotFoundError` when it is not the learner's."""
    found = await rows.get(uow.session, uow.scope.user_id, reset_id)
    if found is None:
        raise NotFoundError
    return found


# The job.


async def run(
    *,
    sched_db: SchedDatabase,
    maint: MaintDatabase,
    store: ObjectStore,
    reset_id: UUID,
    now: datetime,
) -> Attempt:
    """Reset the memory of one queued row's learner. Safe to run again: a row that is not queued,
    or is held by another run, is skipped; the deletes find nothing the second time."""
    with tracer.start_as_current_span("memory.reset_run"):
        async with sched_db.system_tx() as system:
            owner = await rows.owner_of(system.session, reset_id)
        if owner is None:
            return Attempt("skipped")
        bind_user(owner)
        async with maint.maint_tx(owner) as uow:
            attempt = await rows.claim(
                uow.session,
                reset_id=reset_id,
                user_id=owner,
                now=now,
                lease_until=now + rules.LEASE,
            )
        if attempt is None:
            return Attempt("skipped")
        if attempt > rules.MAX_ATTEMPTS:
            # Each run ended without a verdict (the worker died mid-run): stop here.
            async with maint.maint_tx(owner) as uow:
                await rows.mark_failed(
                    uow.session,
                    reset_id=reset_id,
                    user_id=owner,
                    error_code=rules.FAILED_CODE,
                    now=now,
                )
            log.error("memory_reset_failed", attempts=attempt, error_type="attempts_exhausted")
            return Attempt("failed")
        try:
            deleted = await _reset(maint, store, owner, reset_id, now)
        except Exception as error:
            return await _give_up_or_wait(maint, owner, reset_id, attempt, now, error)
        if deleted is None:
            return Attempt("skipped")
        async with maint.maint_tx(owner) as uow:
            left = await _remaining(uow.session, owner)
        if left:
            log.warning("memory_reset_rows_after", rows=left)
    log.info("memory_reset_done", rows=deleted, attempts=attempt)
    return Attempt("done")


async def _cancel(session: AsyncSession, user_id: UUID, now: datetime) -> int:
    return sum(
        [await repository.cancel_pending(session, t, user_id, now) for t in RESET_CANCELS]
    ) + (await repository.cancel_agent_runs(session, user_id, now))


async def _remaining(session: AsyncSession, user_id: UUID) -> int:
    return sum([await repository.count_rows(session, e, user_id) for e in reset_sequence()])


async def _remove_archives(
    maint: MaintDatabase, store: ObjectStore, owner: UUID, now: datetime
) -> list[str]:
    """Delete the learner's archive files and return their keys. The rows that name them are
    deleted in the reset's transaction; an archive stored after this is caught there."""
    async with maint.maint_tx(owner) as uow:
        keys = await repository.archive_keys(uow.session, owner)
    return await remove_archives(store, keys, now=now)


async def _reset(
    maint: MaintDatabase, store: ObjectStore, owner: UUID, reset_id: UUID, now: datetime
) -> int | None:
    """Steps 1 to 3 of the job. Returns how many rows were deleted, or None when the row was no
    longer queued (another run finished it; nothing is written)."""
    async with maint.maint_tx(owner) as uow:
        cancelled = await _cancel(uow.session, owner, now)
    if cancelled:
        log.info("memory_reset_jobs_cancelled", count=cancelled)
    removed = await _remove_archives(maint, store, owner, now)
    async with maint.maint_tx(owner) as uow:
        session = uow.session
        # Cancel before taking the lock: a grade being written holds its row and then takes the
        # lock, so the other order could make the two wait for each other.
        await _cancel(session, owner, now)
        await learning.hold_writer_lock(uow)
        newest = await repository.newest_streaming_update(session, owner)
        if not deletion.leases_ended(newest, now):
            raise ResetWaitError
        if new_archives(await repository.archive_keys(session, owner), removed):
            raise ResetWrittenError
        if not await rows.mark_done(session, reset_id=reset_id, user_id=owner, now=now):
            return None
        deleted = 0
        for entry in reset_sequence():
            deleted += await repository.delete_rows(session, entry, owner)
        if await _remaining(session, owner):
            raise ResetWrittenError
        await audit.record(
            uow, EventType.MEMORY_RESET, Actor.user(owner), Result.SUCCESS, None, now=now
        )
    return deleted


async def _give_up_or_wait(
    maint: MaintDatabase,
    owner: UUID,
    reset_id: UUID,
    attempt: int,
    now: datetime,
    error: Exception,
) -> Attempt:
    """Hand the row back for a later attempt, or fail it when the attempts are used up. Every
    failure may pass here (the deletes are all or nothing and safe to repeat)."""
    countdown = rules.retry_countdown(attempt)
    async with maint.maint_tx(owner) as uow:
        if countdown is None:
            await rows.mark_failed(
                uow.session,
                reset_id=reset_id,
                user_id=owner,
                error_code=rules.FAILED_CODE,
                now=now,
            )
        else:
            await rows.release(
                uow.session,
                reset_id=reset_id,
                user_id=owner,
                next_attempt_at=now + timedelta(seconds=countdown) + rules.FIRST_MESSAGE_GRACE,
            )
    if countdown is None:
        report_exception(error)
        log.error("memory_reset_failed", attempts=attempt, error_type=type(error).__name__)
        return Attempt("failed")
    log.warning("memory_reset_retry", attempts=attempt, error_type=type(error).__name__)
    return Attempt("retry", countdown)


async def sweep(
    *,
    sched_db: SchedDatabase,
    claim: Claim,
    dispatch: Dispatch,
    now: datetime,
    limit: int = SWEEP_BATCH,
) -> int:
    """Send again the messages of queued resets that are overdue (the first was lost, or a retry
    is due). `claim` says whether this sweep may send for the row. Returns how many were sent."""
    with tracer.start_as_current_span("memory.reset_sweep"):
        async with sched_db.system_tx() as system:
            overdue = await rows.due(system.session, now=now, limit=limit)
        sent = 0
        for reset_id in overdue:
            if not await claim(reset_id):
                continue
            try:
                await dispatch(reset_id, None, None)
            except Exception as error:
                report_exception(error)
                log.warning("memory_reset_dispatch_failed", error_type=type(error).__name__)
                continue
            sent += 1
    if sent:
        log.info("memory_reset_resent", count=sent)
    return sent
