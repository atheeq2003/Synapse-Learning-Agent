"""Memory extraction: after a thread has been quiet for ten minutes, note what the learner learned.

The database row (`memory_extractions`) is the truth. A sweeper reads the `quiet_threads` id view,
makes one row per thread and newest finished message, and sends a message per due row after the
row's transaction committed. The job claims its row with a lease, calls a `small`-role model with
no transaction open, and then, in one transaction, writes the notes to `episodic_entries`, the
chat signals as weak evidence through `record_evidence`, and marks the row done. A failure to
reach the model (provider error, bad output, spent budget, open breaker) puts the row back with a
growing delay and never touches the chat; the row's age is the `synapse.jobs.age` metric.

The model returns notes and signals only. Nothing here sets a concept state: a `chat_signal`
changes no state, and the notes are text.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.budget.service import BreakerOpenError, BudgetExceededError
from synapse.graph import service as graph
from synapse.learning import service as learning
from synapse.memory import extraction_rows as rows
from synapse.memory.core import extraction as rules
from synapse.memory.core.extraction import Extraction, Turn
from synapse.platform.db import Database, SchedDatabase, UnitOfWork
from synapse.platform.ids import new_id
from synapse.platform.llm.errors import LlmKeyError, LlmOutputInvalid, LlmProviderError
from synapse.platform.llm.gateway import LlmGateway
from synapse.platform.telemetry import metrics
from synapse.tutor import service as tutor

log = structlog.get_logger("synapse.memory")
tracer = trace.get_tracer("synapse.memory")

PROMPT: Final = "memory_extract@v1"
SWEEP_BATCH: Final = 50
# Only these mean "the model cannot be used right now". A broken prompt or config is a bug.
_CANNOT_EXTRACT: Final = (
    LlmProviderError,
    LlmOutputInvalid,
    LlmKeyError,  # a learner's own key that is invalid, out of credit or unreadable
    BudgetExceededError,
    BreakerOpenError,
)

Outcome = Literal["done", "retry", "failed", "skipped"]
type Dispatch = Callable[[UUID, str | None, str | None], Awaitable[None]]
type Claim = Callable[[UUID], Awaitable[bool]]
type Clock = Callable[[], datetime]


def _error_code(error: Exception) -> str:
    code = getattr(error, "code", None)
    return code if isinstance(code, str) else "extraction_failed"


async def sweep(
    *,
    sched_db: SchedDatabase,
    database: Database,
    claim: Claim,
    dispatch: Dispatch,
    now: datetime,
    limit: int = SWEEP_BATCH,
) -> int:
    """Make a row for every thread that went quiet, then send a message for every due row.

    Reads only the id views, under `system_tx`; each row is made under its owner's `user_tx`.
    The view leaves out demo users and users being deleted. `claim` says whether this sweep may
    send for a row (so a queued row is not sent again every minute). Returns how many were sent.
    One failing thread or message never stops the others.
    """
    with tracer.start_as_current_span("memory.extraction_sweep"):
        cutoff = now - timedelta(seconds=rules.QUIET_SECONDS)
        async with sched_db.system_tx() as system:
            quiet = await rows.quiet_threads(system.session, cutoff, limit)
        for thread in quiet:
            try:
                async with database.user_tx(thread.user_id) as uow:
                    await _enqueue(uow, thread, now)
            except Exception as error:
                log.warning("extraction_enqueue_failed", error_type=type(error).__name__)
        async with sched_db.system_tx() as system:
            due = await rows.due(system.session, now, limit)
            oldest = await rows.oldest_pending(system.session)
            depth = await rows.pending_count(system.session)
        metrics.set_jobs_age((now - oldest).total_seconds() if oldest is not None else 0.0)
        metrics.set_jobs_depth(depth)
        sent = 0
        for item in due:
            if not await claim(item.id):
                continue
            try:
                await dispatch(item.id, item.traceparent, item.request_id)
            except Exception as error:  # the row stays due: the next sweep sends it again
                log.warning("extraction_dispatch_failed", error_type=type(error).__name__)
                continue
            sent += 1
        if sent:
            log.info("extraction_sent", count=sent)
        return sent


async def _enqueue(uow: UnitOfWork, thread: rows.QuietThread, now: datetime) -> None:
    session, user_id = uow.session, uow.scope.user_id
    snapshot = await tutor.thread_snapshot(uow, thread.thread_id, thread.last_message_id)
    if snapshot is None:
        return
    from_seq = await rows.last_covered_seq(session, user_id, thread.thread_id)
    if snapshot.message_seq <= from_seq:  # nothing new since the last extraction
        return
    created = await rows.insert(
        session,
        extraction_id=new_id(),
        user_id=user_id,
        thread_id=thread.thread_id,
        last_message_id=thread.last_message_id,
        from_seq=from_seq,
        to_seq=snapshot.message_seq,
        quiet_since=thread.last_message_at,
        traceparent=snapshot.traceparent,
        request_id=snapshot.request_id,
        now=now,
    )
    if created:
        log.info("extraction_queued")


@dataclass(frozen=True, slots=True)
class _Work:
    claimed: rows.Claimed
    concept_id: UUID
    concept: str
    conversation: str


async def run(
    *,
    sched_db: SchedDatabase,
    database: Database,
    gateway: LlmGateway,
    extraction_id: UUID,
    now: datetime,
    clock: Clock,
) -> Outcome:
    """Run one extraction row. Safe to run again at any point: a row that is done, given up, not
    due or held by a live lease is `skipped`. Raises only for infrastructure failures (the
    task's own retry takes those); a model that cannot be used is `retry` or `failed`."""
    with tracer.start_as_current_span("memory.extract"):
        async with sched_db.system_tx() as system:
            user_id = await rows.owner_of(system.session, extraction_id)
        if user_id is None:  # done, given up, or its user is gone, deleting or the demo
            return "skipped"
        async with database.user_tx(user_id) as uow:
            work = await _claim(uow, extraction_id, now)
        if work is None:
            return "skipped"
        value = Extraction(notes=[], signals=[])
        prompt_id: str | None = None
        model: str | None = None
        if work.conversation:  # nothing the learner said means nothing to ask the model
            try:
                result = await gateway.structured(
                    Extraction,
                    PROMPT,
                    {"concept": work.concept, "conversation": work.conversation},
                    user_id=user_id,
                )
            except _CANNOT_EXTRACT as error:
                return await _put_back(database, user_id, extraction_id, work.claimed, error, now)
            value, prompt_id, model = result.value, result.result.prompt_id, result.result.model
        async with database.user_tx(user_id) as uow:
            count = await _write(
                uow, extraction_id, work, value, prompt_id=prompt_id, model=model, now=now
            )
        finished = clock()
        if count is None:
            return "skipped"
        metrics.record_extraction_lag((finished - work.claimed.quiet_since).total_seconds())
        log.info("extraction_done", notes=count, signals=len(value.signals))
        return "done"


async def _claim(uow: UnitOfWork, extraction_id: UUID, now: datetime) -> _Work | None:
    """Take the row with a lease and read what the model will see (one short transaction)."""
    user_id = uow.scope.user_id
    lease = now + timedelta(seconds=rules.LEASE_SECONDS)
    claimed = await rows.claim(uow.session, user_id, extraction_id, now=now, lease_until=lease)
    if claimed is None:
        return None
    turns = await tutor.finished_turns(
        uow, claimed.thread_id, after_seq=claimed.from_seq, upto_seq=claimed.to_seq
    )
    snapshot = await tutor.thread_snapshot(uow, claimed.thread_id, claimed.last_message_id)
    if snapshot is None:
        # The message this row points at is gone: nothing can be extracted, so settle the row
        # instead of leaving it to come back at every lease.
        await rows.settle(
            uow.session,
            user_id,
            extraction_id,
            status="failed",
            error_code="thread_missing",
            notes_count=None,
            prompt_id=None,
            model=None,
            now=now,
        )
        log.warning("extraction_failed", reason="thread_missing", attempts=claimed.attempts)
        return None
    words = await graph.concept_words(uow.session, snapshot.concept_id)
    conversation = rules.transcript([Turn(role, content) for role, content in turns])
    return _Work(claimed, snapshot.concept_id, words[0] if words else "", conversation)


async def _put_back(
    database: Database,
    user_id: UUID,
    extraction_id: UUID,
    claimed: rows.Claimed,
    error: Exception,
    now: datetime,
) -> Outcome:
    """The model could not be used: wait longer and try again, or give up after the last try."""
    code = _error_code(error)
    attempts = claimed.attempts + 1
    async with database.user_tx(user_id) as uow:
        if attempts >= rules.MAX_ATTEMPTS:
            await rows.settle(
                uow.session,
                user_id,
                extraction_id,
                status="failed",
                error_code=code,
                notes_count=None,
                prompt_id=None,
                model=None,
                now=now,
            )
            log.warning("extraction_failed", reason=code, attempts=attempts)
            return "failed"
        delay = timedelta(seconds=rules.retry_delay_seconds(attempts + 1))
        await rows.retry_later(
            uow.session,
            user_id,
            extraction_id,
            attempts=attempts,
            next_attempt_at=now + delay,
            error_code=code,
        )
    log.info("extraction_retry", reason=code, attempts=attempts)
    return "retry"


async def _write(
    uow: UnitOfWork,
    extraction_id: UUID,
    work: _Work,
    extraction: Extraction,
    *,
    prompt_id: str | None,
    model: str | None,
    now: datetime,
) -> int | None:
    """Mark the row done, then write the notes and signals, in one transaction. A row that is
    no longer pending (settled by another run, cancelled by a memory reset, or deleted) makes it
    write nothing: the settle comes first and holds the row until the commit, so a reset that
    cancels or deletes it waits for this transaction or makes it write nothing."""
    session, user_id = uow.session, uow.scope.user_id
    claimed = work.claimed
    notes = [] if not work.conversation else rules.clean_notes(extraction.notes)
    signals = [] if not work.conversation else extraction.signals
    settled = await rows.settle(
        session,
        user_id,
        extraction_id,
        status="done",
        error_code=None,
        notes_count=len(notes),
        prompt_id=prompt_id,
        model=model,
        now=now,
    )
    if not settled:
        return None
    for note in notes:
        await rows.insert_entry(
            session,
            entry_id=new_id(),
            user_id=user_id,
            kind=note.kind,
            concept_id=work.concept_id,
            thread_id=claimed.thread_id,
            message_id=claimed.last_message_id,
            payload={"text": note.text},
            key=rules.note_key(extraction_id, note),
            now=now,
        )
    for index, signal in enumerate(signals):
        await learning.record_evidence(
            uow,
            learning.ChatSignal(
                concept_id=work.concept_id,
                passed=signal.signal == "understood",
                idempotency_key=rules.signal_key(extraction_id, index),
                occurred_at=claimed.quiet_since,
            ),
            now=now,
        )
    return len(notes)
