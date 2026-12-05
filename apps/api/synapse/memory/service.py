"""Service functions of the memory module: deleting an account and everything in it.

Memory is the one module that reaches every user-owned table, through `memory.registry`, and only
under `maint_tx` for one user. `request_deletion` runs under the user's own `user_tx`; the
deletion job (`run_deletion`) opens its own transactions and never one across a Langfuse call.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

import structlog
from opentelemetry import trace
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.audit import service as audit
from synapse.audit.service import Actor, EventType, Result
from synapse.identity import service as identity
from synapse.memory import repository
from synapse.memory.core import deletion as rules
from synapse.memory.core.registry import delete_sequence
from synapse.memory.errors import (
    DeletionNotConfirmedError,
    DeletionWaitError,
    KeyInUseError,
    TracesRemainError,
)
from synapse.platform.db import MaintDatabase, SchedDatabase, UnitOfWork
from synapse.platform.ids import new_id
from synapse.platform.llm.langfuse import TraceEraser
from synapse.platform.telemetry import bind_user
from synapse.platform.telemetry.logs import user_ref

log = structlog.get_logger("synapse.memory")
tracer = trace.get_tracer("synapse.memory")

Outcome = Literal["deleted", "already_deleted", "not_deleting", "unknown"]


async def request_deletion(
    uow: UnitOfWork, *, confirm: str, now: datetime, ip_hash: str | None = None
) -> None:
    """Start deleting the caller's account: status `deleting`, every session revoked.

    The caller sends the job's message after the transaction commits. `DeletionNotConfirmedError`
    unless `confirm` is the word `delete`.
    """
    if not rules.is_confirmed(confirm):
        raise DeletionNotConfirmedError
    with tracer.start_as_current_span("memory.request_deletion"):
        await identity.begin_deletion(uow, now=now, ip_hash=ip_hash)
        bind_user(uow.scope.user_id)
        log.info("account_deletion_requested")


@dataclass(frozen=True, slots=True)
class DeletionCounts:
    rows: int
    audit_entries: int


async def run_deletion(
    maint: MaintDatabase, eraser: TraceEraser, user_id: UUID, *, now: datetime
) -> Outcome:
    """Delete the account of `user_id` if it is `deleting`. Safe to run again at any point.

    Order: confirm the user's running tutor reply has ended; erase Langfuse traces and confirm
    none remain; then one transaction (which checks both again under a lock) deletes every
    registered row in order, anonymises the audit entries and records the tombstone; then erase
    the traces once more, because a model call that was still running may have written one after
    the first pass. The account counts as deleted only after that last confirmation. Raises
    `DeletionWaitError` or `TracesRemainError` to be retried, and lets any other failure propagate
    (the transaction rolled back, nothing is half deleted). A run that finds the account already
    gone (the tombstone exists) still confirms the traces, so a crash after the commit is finished
    by the retry.

    Jobs that are not the user's own (map builds, question fills) write only shared rows and carry
    no `user_ref`, so they need no wait. A grade in flight holds a row lock on its pending grade,
    which the delete waits for, and the trace it leaves is erased by the last pass.
    """
    ref = user_ref(user_id)
    with tracer.start_as_current_span("memory.run_deletion"):
        async with maint.maint_tx(user_id) as uow:
            state = await repository.user_state(uow.session, user_id)
            if state is None:
                if not await repository.has_tombstone(uow.session, ref):
                    return "unknown"
                await _confirm_no_traces(eraser, ref)
                return "already_deleted"
            if state.status != "deleting":
                log.warning("account_deletion_refused_active")
                return "not_deleting"
            newest = await repository.newest_streaming_update(uow.session, user_id)
            if not rules.leases_ended(newest, now):
                raise DeletionWaitError

        await _confirm_no_traces(eraser, ref)

        async with maint.maint_tx(user_id) as uow:
            await repository.lock_user(uow.session, user_id)
            state = await repository.user_state(uow.session, user_id)
            if state is None:  # a concurrent run finished while this one waited for the lock
                return "already_deleted"
            if state.status != "deleting":
                return "not_deleting"
            newest = await repository.newest_streaming_update(uow.session, user_id)
            if not rules.leases_ended(newest, now):  # a reply started since the first check
                raise DeletionWaitError
            counts = await _delete_everything(uow.session, user_id, ref, state.requested_at, now)
            await audit.record(
                uow, EventType.ACCOUNT_DELETED, Actor.anonymous(), Result.SUCCESS, None, now=now
            )

        await _confirm_no_traces(eraser, ref)
        log.info(
            "account_deleted",
            user_ref=ref,
            rows=counts.rows,
            audit_entries=counts.audit_entries,
        )
        return "deleted"


async def _confirm_no_traces(eraser: TraceEraser, ref: str) -> None:
    with tracer.start_as_current_span("memory.erase_traces"):
        remaining = await eraser.erase(ref)
    if remaining:
        raise TracesRemainError


async def _delete_everything(
    session: AsyncSession,
    user_id: UUID,
    ref: str,
    requested_at: datetime | None,
    now: datetime,
) -> DeletionCounts:
    rows = 0
    for entry in delete_sequence():
        rows += await repository.delete_rows(session, entry, user_id)
    anonymised = await repository.anonymise_audit(session, user_id)
    await repository.insert_tombstone(session, user_ref=ref, requested_at=requested_at, now=now)
    return DeletionCounts(rows=rows, audit_entries=anonymised)


RESEND_AFTER = timedelta(minutes=15)
SWEEP_BATCH = 50


async def sweep_deletions(
    *,
    sched_db: SchedDatabase,
    claim: Callable[[UUID], Awaitable[bool]],
    dispatch: Callable[[UUID], Awaitable[None]],
    now: datetime,
) -> int:
    """Send the message again for accounts still `deleting` 15 minutes after the request (the
    first one was lost, or the job ran out of retries). `claim` says whether this sweep may send
    for the user (so a slow job is not sent to again every 30 seconds). Returns how many were sent.
    """
    async with sched_db.system_tx() as system:
        due = await repository.pending_ids(system.session, now - RESEND_AFTER, SWEEP_BATCH)
    sent = 0
    for user_id in due:
        if not await claim(user_id):
            continue
        try:
            await dispatch(user_id)
        except Exception as error:
            log.warning("account_deletion_dispatch_failed", error=type(error).__name__)
            continue
        sent += 1
    if sent:
        log.info("account_deletion_resent", count=sent)
    return sent


RatingRow = repository.RatingRow


async def record_rating(
    uow: UnitOfWork,
    *,
    concept_id: UUID,
    thread_id: UUID,
    message_id: UUID,
    helpful: bool,
    block_id: str | None,
    key: str,
    now: datetime,
) -> RatingRow:
    """Append the caller's rating of a tutor message (or one analogy block of it). The caller has
    already checked that the message is the caller's own. A repeated `key` with the same rating
    writes nothing and returns the first one; the same key for anything else is refused. A changed
    mind is a new key and so a newer row."""
    with tracer.start_as_current_span("memory.record_rating"):
        session, user_id = uow.session, uow.scope.user_id
        await repository.insert_rating(
            session,
            entry_id=new_id(),
            user_id=user_id,
            concept_id=concept_id,
            thread_id=thread_id,
            message_id=message_id,
            helpful=helpful,
            block_id=block_id,
            key=key,
            now=now,
        )
        stored = await repository.rating_by_key(session, user_id, key)
        if (
            stored is None
            or stored.message_id != message_id
            or stored.helpful != helpful
            or stored.block_id != block_id
        ):
            # The key was used for something else by this learner: refuse to answer with it.
            raise KeyInUseError
        return stored


async def ratings_of_thread(uow: UnitOfWork, thread_id: UUID) -> list[RatingRow]:
    """The caller's ratings in one thread, oldest first. Never another user's."""
    return await repository.ratings_of_thread(uow.session, uow.scope.user_id, thread_id)
