"""Service functions of the memory module: deleting an account and everything in it, ratings,
and the Memory page (rows, notes, deleting a note).

Memory is the one module that reaches every user-owned table, through `memory.registry`, and only
under `maint_tx` for one user. `request_deletion` runs under the user's own `user_tx`; the
deletion job (`run_deletion`) opens its own transactions and never one across a Langfuse call.
"""

from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

import structlog
from opentelemetry import trace
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.audit import service as audit
from synapse.audit.service import Actor, EventType, Result
from synapse.errors import NotFoundError
from synapse.graph import service as graph
from synapse.identity import service as identity
from synapse.learning import service as learning
from synapse.memory import extraction_rows, repository
from synapse.memory.core import deletion as rules
from synapse.memory.core import extraction, listing, tombstones
from synapse.memory.core.registry import delete_sequence
from synapse.memory.errors import (
    DeletionNotConfirmedError,
    DeletionWaitError,
    InvalidCursorError,
    KeyInUseError,
    TracesRemainError,
)
from synapse.memory.storage import ObjectStore, new_archives, remove_archives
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


RunForget = Callable[[Sequence[UUID]], Awaitable[None]]


async def run_deletion(
    maint: MaintDatabase,
    eraser: TraceEraser,
    store: ObjectStore,
    user_id: UUID,
    *,
    now: datetime,
    forget_runs: RunForget,
) -> Outcome:
    """Delete the account of `user_id` if it is `deleting`. Safe to run again at any point.

    Order: stop the user's agent runs (a queued one ends, a running one is asked to stop at its
    next step) and confirm no reply and no run has a live worker; erase Langfuse traces and confirm
    none remain; remove the archive files of the account from `store`; then one transaction
    (which checks both again under a lock) forgets the runs' Redis streams through `forget_runs`,
    deletes every registered row in order, anonymises the audit entries and records the tombstone;
    then erase the traces once more, because a model call that was still running may have written
    one after the first pass. The account counts as deleted only after that last confirmation.
    Raises `DeletionWaitError` or `TracesRemainError` to be retried, and lets any other failure
    propagate (the transaction rolled back, nothing is half deleted). A run that finds the account
    already gone (the tombstone exists) still confirms the traces, so a crash after the commit is
    finished by the retry.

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
            await repository.stop_agent_runs(uow.session, user_id, now=now)
            busy = await _in_flight(uow.session, user_id, now)
        # The stop above is committed before the wait, so a running run ends at its next step.
        if busy:
            raise DeletionWaitError

        await _confirm_no_traces(eraser, ref)

        # The archives are files outside the database: remove them first. The rows that name
        # them are deleted with the account, so a retry must still find them here.
        async with maint.maint_tx(user_id) as uow:
            archived = await repository.archive_keys(uow.session, user_id)
        removed = await remove_archives(store, archived, now=now)

        async with maint.maint_tx(user_id) as uow:
            await repository.lock_user(uow.session, user_id)
            state = await repository.user_state(uow.session, user_id)
            if state is None:  # a concurrent run finished while this one waited for the lock
                return "already_deleted"
            if state.status != "deleting":
                return "not_deleting"
            await repository.stop_agent_runs(uow.session, user_id, now=now)
            if await _in_flight(uow.session, user_id, now):  # a reply or a run started since
                raise DeletionWaitError
            # An archive that became ready after its file was removed: finish again on retry.
            if new_archives(await repository.archive_keys(uow.session, user_id), removed):
                raise DeletionWaitError
            # Before the rows go: a Redis failure here rolls the deletion back, so a retry runs it.
            await forget_runs(await repository.agent_run_ids(uow.session, user_id))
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


async def _in_flight(session: AsyncSession, user_id: UUID, now: datetime) -> bool:
    """True while a tutor reply or an agent run of the user still has a live worker."""
    streaming = await repository.newest_streaming_update(session, user_id)
    running = await repository.newest_agent_lease(session, user_id)
    return not rules.leases_ended(streaming, now) or not rules.agent_runs_ended(running, now)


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


async def plan_reapply_deletions(
    session: AsyncSession, *, listed: Collection[str]
) -> dict[UUID, str]:
    """The restored accounts (id to `user_ref`) to delete again: those whose reference is in
    `listed` (the list an operator gives) or in the tombstones the restored database holds.

    `session` runs as the migrate role, which sees every account. Only the restore command calls
    this, and it sets the user-reference key first.
    """
    with tracer.start_as_current_span("memory.plan_reapply_deletions"):
        user_ids = await identity.all_account_ids(session)
        references = {user_id: user_ref(user_id) for user_id in user_ids}
        recorded = await repository.recorded_tombstones(session)
        return tombstones.due(references, set(listed) | recorded)


async def reapply_deletions(maint: MaintDatabase, *, due: Mapping[UUID, str], now: datetime) -> int:
    """Delete again each account in `due` (id to `user_ref`), as the deletion job does: its rows
    in registry order, its audit entries anonymised and its tombstone. Each account is one
    `maint_tx`, and an account already gone is skipped. Returns how many were deleted.

    The audit row names the operator, not a user. Nothing is erased from Langfuse here: a restore
    brings back no traces, and none are written for an account that cannot sign in.
    """
    deleted = 0
    for user_id, ref in due.items():
        async with maint.maint_tx(user_id) as uow:
            if await repository.user_state(uow.session, user_id) is None:
                continue
            with tracer.start_as_current_span("memory.reapply_deletion"):
                await _delete_everything(uow.session, user_id, ref, None, now)
                await audit.record(
                    uow, EventType.ACCOUNT_DELETED, Actor.operator(), Result.SUCCESS, None, now=now
                )
        deleted += 1
        log.info("account_deletion_reapplied", user_ref=ref)
    return deleted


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
    anchor_concept_id: UUID | None = None,
) -> RatingRow:
    """Append the caller's rating of a tutor message (or one analogy block of it, or of its relate
    callout when `anchor_concept_id` names the familiar concept). The caller has already checked
    that the message is the caller's own. A repeated `key` with the same rating writes nothing and
    returns the first one; the same key for anything else is refused. A changed mind is a new key
    and so a newer row."""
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
            anchor_concept_id=anchor_concept_id,
            key=key,
            now=now,
        )
        stored = await repository.rating_by_key(session, user_id, key)
        if (
            stored is None
            or stored.message_id != message_id
            or stored.helpful != helpful
            or stored.block_id != block_id
            or stored.anchor_concept_id != anchor_concept_id
        ):
            # The key was used for something else by this learner: refuse to answer with it.
            raise KeyInUseError
        return stored


async def dismissed_anchors(uow: UnitOfWork, concept_id: UUID) -> frozenset[UUID]:
    """The familiar concepts the caller called not helpful on this concept's relate callouts.
    Only the caller's own ratings are read."""
    found = await repository.dismissed_anchors(uow.session, uow.scope.user_id, concept_id)
    return frozenset(found)


async def ratings_of_thread(uow: UnitOfWork, thread_id: UUID) -> list[RatingRow]:
    """The caller's ratings in one thread, oldest first. Never another user's."""
    return await repository.ratings_of_thread(uow.session, uow.scope.user_id, thread_id)


# The Memory page: the concepts a learner has evidence or notes on, their notes, and deleting a
# note. States come only from `learning.states_for`, topics from `graph.topics_holding`; notes are
# read only here, and every read leaves out a deleted note.

NoteRow = repository.NoteRow


@dataclass(frozen=True, slots=True)
class MemoryRow:
    concept_id: UUID
    name: str
    topics: list[graph.TopicRef]
    state: learning.EffectiveState
    misconception: bool
    score: float | None
    last_activity: datetime
    notes: int


@dataclass(frozen=True, slots=True)
class MemoryPage:
    items: list[MemoryRow]
    next_cursor: str | None


async def _note_activity(uow: UnitOfWork) -> tuple[dict[UUID, datetime], dict[UUID, int]]:
    """Newest live note time and live note count per surviving concept id."""
    session, user_id = uow.session, uow.scope.user_id
    stored = await repository.note_activity(session, user_id)
    if not stored:
        return {}, {}
    survivors = await graph.resolve_many(session, list(stored))
    newest: dict[UUID, datetime] = {}
    counts: dict[UUID, int] = {}
    for concept_id, (at, count) in stored.items():
        survivor = survivors[concept_id]
        if survivor not in newest or at > newest[survivor]:
            newest[survivor] = at
        counts[survivor] = counts.get(survivor, 0) + count
    return newest, counts


async def memory_page(
    uow: UnitOfWork,
    *,
    query: str | None,
    cursor: str | None,
    limit: int,
    now: datetime,
) -> MemoryPage:
    """One page of the signed-in learner's memory rows, newest activity first.
    `InvalidCursorError` when `cursor` was not made by an earlier page."""
    with tracer.start_as_current_span("memory.page"):
        try:
            after = None if cursor is None else listing.decode_cursor(cursor)
        except listing.BadCursorError as error:
            raise InvalidCursorError from error
        session = uow.session
        note_times, counts = await _note_activity(uow)
        rows = listing.merge_activity(await learning.activity(uow), note_times)
        names = await graph.concept_names(session, [r.concept_id for r in rows])
        wanted = listing.clean_query(query)
        rows = [
            r
            for r in rows
            if r.concept_id in names and listing.matches(names[r.concept_id], wanted)
        ]
        chosen, last = listing.page(rows, after=after, limit=limit)
        ids = [r.concept_id for r in chosen]
        states = await learning.states_for(uow, ids, now=now)
        flagged = await learning.open_misconceptions(uow, ids)
        scores = await learning.scores_for(uow, ids, now=now)
        topics = await graph.topics_holding(uow, ids)
        items = [
            MemoryRow(
                concept_id=r.concept_id,
                name=names[r.concept_id],
                topics=topics[r.concept_id],
                state=states[r.concept_id],
                misconception=r.concept_id in flagged,
                score=scores.get(r.concept_id),
                last_activity=r.last_at,
                notes=counts.get(r.concept_id, 0),
            )
            for r in chosen
        ]
    log.info("memory_page_read", rows=len(items), searched=bool(wanted), more=last is not None)
    return MemoryPage(items, None if last is None else listing.encode_cursor(last))


async def _notes(uow: UnitOfWork, concept_ids: list[UUID], limit: int) -> list[NoteRow]:
    """Live notes on these concepts, also those stored under an id merged into one of them."""
    if not concept_ids:
        return []
    same = await graph.same_concepts(uow.session, concept_ids)
    stored_ids = {i for survivor, older in same.values() for i in (survivor, *older)}
    found = await repository.notes_of(uow.session, uow.scope.user_id, stored_ids, limit)
    owner = {i: survivor for survivor, older in same.values() for i in (survivor, *older)}
    return [replace(n, concept_id=owner.get(n.concept_id, n.concept_id)) for n in found]


async def notes_for(uow: UnitOfWork, concept_id: UUID) -> list[NoteRow]:
    """The signed-in learner's live notes on one concept, newest first (deleted ones left out).
    A concept they have no notes on gives an empty list."""
    with tracer.start_as_current_span("memory.notes_for"):
        survivor = await graph.resolve_concept(uow.session, concept_id)
        return await _notes(uow, [survivor], listing.MAX_NOTES)


async def _delete(uow: UnitOfWork, entry_id: UUID, *, now: datetime) -> bool:
    session, user_id = uow.session, uow.scope.user_id
    found = await repository.note(session, user_id, entry_id)
    if found is None:
        raise NotFoundError
    if found.deleted:
        return False
    if not await repository.insert_marker(
        session, marker_id=new_id(), user_id=user_id, note=found, now=now
    ):
        # The marker's key was already used by another row of this learner.
        refreshed = await repository.note(session, user_id, entry_id)
        if refreshed is None or not refreshed.deleted:
            raise KeyInUseError
        return False
    await learning.record_evidence(
        uow,
        learning.MemoryEdit(
            concept_id=found.concept_id,
            idempotency_key=f"memory_edit:{entry_id}",
            occurred_at=now,
        ),
        now=now,
    )
    return True


async def delete_note(uow: UnitOfWork, entry_id: UUID, *, now: datetime) -> bool:
    """Delete one of the signed-in learner's notes: it is no longer read anywhere, and a
    `memory_edit` evidence event records the edit. False when it was already deleted (nothing is
    written). `NotFoundError` when it is not their note."""
    with tracer.start_as_current_span("memory.delete_note"):
        deleted = await _delete(uow, entry_id, now=now)
    log.info("memory_note_deleted", entry_id=str(entry_id), new=deleted)
    return deleted


async def delete_notes(
    uow: UnitOfWork, concept_id: UUID, *, now: datetime, ip_hash: str | None = None
) -> int:
    """Delete every live note of the signed-in learner on one concept (one `memory_edit` each)
    and, when any was deleted, write one `memory_bulk_edit` audit event. Returns how many (0, and
    nothing written, when they have no notes on it)."""
    with tracer.start_as_current_span("memory.delete_notes"):
        survivor = await graph.resolve_concept(uow.session, concept_id)
        deleted = 0
        # Read in batches until none is left: a batch is capped, a concept's notes are not. Each
        # note read is live and is deleted (or already was) before the next read, so this ends.
        while batch := await _notes(uow, [survivor], listing.MAX_NOTES):
            for note in batch:
                deleted += await _delete(uow, note.id, now=now)
        if deleted:
            await audit.record(
                uow,
                EventType.MEMORY_BULK_EDIT,
                Actor.user(uow.scope.user_id),
                Result.SUCCESS,
                ip_hash,
                now=now,
            )
    log.info("memory_notes_deleted", count=deleted)
    return deleted


async def signal_messages(uow: UnitOfWork, evidence_keys: Collection[str]) -> dict[str, UUID]:
    """For the evidence keys that name a chat signal: the tutor message it was read from (the
    newest one of the conversation the extraction read). Other keys are left out."""
    named = {key: extraction.extraction_of_signal_key(key) for key in evidence_keys}
    messages = await extraction_rows.last_messages(
        uow.session, uow.scope.user_id, {i for i in named.values() if i is not None}
    )
    return {key: messages[i] for key, i in named.items() if i is not None and i in messages}
