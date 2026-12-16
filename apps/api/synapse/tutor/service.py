"""The tutor: one thread per user per concept, and the messages in it.

A send is two steps with the model call between them. `begin_reply` runs in one short
transaction: it stores the learner's message and an assistant message with status `streaming`.
The stream then runs with no transaction open, and `finish_reply` (a second short transaction)
stores `complete` or `failed` with the text so far. A retry restarts the same assistant message
id. The model writes only the words of a reply; nothing here records what the learner knows.

Every function takes the caller's `uow` and never commits.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.errors import NotFoundError
from synapse.graph import service as graph
from synapse.identity import service as identity
from synapse.learning import service as learning
from synapse.memory import service as memory
from synapse.platform.db import Database, SchedDatabase, UnitOfWork
from synapse.platform.ids import new_id
from synapse.platform.jobs import REQUEST_ID, TRACEPARENT, trace_headers
from synapse.tutor import repository
from synapse.tutor.core import analogy as analogy_core
from synapse.tutor.core import history as core
from synapse.tutor.core import level as level_core
from synapse.tutor.core import notes as notes_core
from synapse.tutor.core import relate as relate_core
from synapse.tutor.errors import (
    MessageNotFinishedError,
    QuestionNotCheckedError,
    RetryNotPossibleError,
    StreamInProgressError,
    UnknownBlockError,
)
from synapse.tutor.relate import finder as relate_finder
from synapse.tutor.relate import planner as relate_planner

log = structlog.get_logger("synapse.tutor")
tracer = trace.get_tracer("synapse.tutor")

PROMPT_ID: Final = "tutor_reply@v5"
SWEEP_BATCH: Final = 50
_STALE: Final = timedelta(seconds=core.STALE_AFTER_SECONDS)


@dataclass(frozen=True, slots=True)
class RelateView:
    """A reply's relate callout: the familiar concept, the message it was learned in, and the
    topic that holds that concept (None when no topic of the learner's holds it)."""

    concept_id: UUID
    concept_name: str
    message_id: UUID
    topic_id: UUID | None
    topic_name: str | None


@dataclass(frozen=True, slots=True)
class MessageView:
    id: UUID
    role: Literal["user", "assistant"]
    content: str
    status: Literal["complete", "streaming", "failed"]
    error_code: str | None
    reply_to_id: UUID | None
    created_at: datetime
    relate: RelateView | None = None
    # The checked question an agent reply asks: the stem and options, never the key.
    question: learning.ServedQuestion | None = None


@dataclass(frozen=True, slots=True)
class ThreadView:
    id: UUID
    concept_id: UUID
    messages: list[MessageView]


@dataclass(frozen=True, slots=True)
class RelateRef:
    """What the stream announces with `msg.relate`: the familiar concept and the learner's message
    it was learned in."""

    concept_id: UUID
    message_id: UUID


@dataclass(frozen=True, slots=True)
class Reply:
    """What the stream needs once the short transaction is over."""

    thread_id: UUID
    message_id: UUID  # the assistant message
    learner_message_id: UUID
    variables: dict[str, str]  # the prompt's variables
    lease: datetime  # the row's `updated_at` as this stream wrote it; see `heartbeat`
    relate: RelateRef | None = None  # the callout this reply makes, if it builds on a concept


async def _views(
    uow: UnitOfWork, concept_id: UUID, rows: list[repository.MessageRow]
) -> list[MessageView]:
    """The messages with their callouts. A callout the learner called not helpful is left out, and
    names are read in one pass for the callouts that remain."""
    dismissed = await memory.dismissed_anchors(uow, concept_id)
    shown = {
        r.relate_concept_id
        for r in rows
        if r.relate_concept_id is not None and r.relate_concept_id not in dismissed
    }
    names = await graph.concept_names(uow.session, sorted(shown))
    topics = await graph.topics_holding(uow, sorted(names))
    cards = await learning.checked_mcq_cards(
        uow, [r.question_id for r in rows if r.question_id is not None], concept_id=concept_id
    )
    views = []
    for r in rows:
        relate = None
        anchor = r.relate_concept_id
        if anchor is not None and anchor in names and r.relate_message_id is not None:
            held = topics.get(anchor, [])
            relate = RelateView(
                anchor,
                names[anchor],
                r.relate_message_id,
                held[0].topic_id if held else None,
                held[0].name if held else None,
            )
        views.append(
            MessageView(
                r.id,
                r.role,
                r.content,
                r.status,
                r.error_code,
                r.reply_to_id,
                r.created_at,
                relate,
                None if r.question_id is None else cards.get(r.question_id),
            )
        )
    return views


async def _view(uow: UnitOfWork, thread_id: UUID, concept_id: UUID) -> ThreadView:
    rows = await repository.messages(uow.session, uow.scope.user_id, thread_id)
    return ThreadView(thread_id, concept_id, await _views(uow, concept_id, rows))


async def open_thread(uow: UnitOfWork, concept_id: UUID, *, now: datetime) -> ThreadView:
    """The caller's thread on a concept: the same one when it exists, else a new one. 404 for a
    concept that does not exist."""
    with tracer.start_as_current_span("tutor.open_thread"):
        await identity.require_active(uow)
        resolved = await graph.resolve_concept(uow.session, concept_id)
        if await graph.concept_words(uow.session, resolved) is None:
            raise NotFoundError
        user_id = uow.scope.user_id
        found = await repository.find_thread(uow.session, user_id, resolved)
        if found is None:
            await repository.insert_thread(
                uow.session, thread_id=new_id(), user_id=user_id, concept_id=resolved, now=now
            )
            found = await repository.find_thread(uow.session, user_id, resolved)
        if found is None:  # the row was there a moment ago
            raise NotFoundError
        return await _view(uow, found[0], resolved)


@dataclass(frozen=True, slots=True)
class AgentContext:
    """What the tutor agent is told about a concept, as quoted data: the concept, the learner's
    level and their memory notes. The same data a tutor reply is given."""

    concept: str
    description: str
    level: str
    memory: str


async def agent_context(uow: UnitOfWork, concept_id: UUID, *, now: datetime) -> AgentContext | None:
    """The concept's context for the caller, or None when the concept does not exist. Read only."""
    with tracer.start_as_current_span("tutor.agent_context"):
        words = await graph.concept_words(uow.session, concept_id)
        if words is None:
            return None
        level = await _level(uow, concept_id, words[0], now=now)
        notes = notes_core.build_notes(
            [notes_core.Note(n.kind, n.text) for n in await memory.notes_for(uow, concept_id)]
        )
        return AgentContext(words[0], words[1], level, notes)


async def store_agent_exchange(
    uow: UnitOfWork,
    concept_id: UUID,
    *,
    question: str,
    reply: str,
    question_id: UUID | None,
    prompt_id: str,
    model: str,
    now: datetime,
    relate: tuple[UUID, UUID] | None = None,
) -> UUID:
    """Store the learner's request and the agent's reply as two normal messages in the concept's
    thread (the thread is opened if it does not exist). The reply may ask one checked question of
    this concept; any other question is refused and nothing is stored. Returns the reply's id.
    Raises `StreamInProgressError` while a reply in the thread still streams (a stream that died is
    failed first, as a send does). Only messages are written: no evidence, no state.

    `relate` is the reply's relate callout: the familiar concept and the earlier reply it points to.
    Only the demo seed passes it, with pre-written replies; a model reply sets its callout from the
    relate planner."""
    with tracer.start_as_current_span("tutor.store_agent_exchange"):
        await identity.require_active(uow)
        if (
            question_id is not None
            and (await learning.checked_mcq_card(uow, question_id, concept_id=concept_id)) is None
        ):
            raise QuestionNotCheckedError
        thread = await open_thread(uow, concept_id, now=now)
        session, user_id = uow.session, uow.scope.user_id
        await repository.lock_thread(session, user_id, thread.id)
        for message_id, updated_at in await repository.streaming(session, user_id, thread.id):
            if updated_at < now - _STALE:
                await repository.fail_stale(
                    session, user_id, message_id, cutoff=now - _STALE, now=now
                )
            else:
                raise StreamInProgressError
        learner_id, reply_id = new_id(), new_id()
        await repository.insert_message(
            session,
            message_id=learner_id,
            thread_id=thread.id,
            user_id=user_id,
            role="user",
            content=question,
            status="complete",
            reply_to_id=None,
            now=now,
        )
        await repository.insert_agent_reply(
            session,
            message_id=reply_id,
            thread_id=thread.id,
            user_id=user_id,
            content=reply,
            reply_to_id=learner_id,
            question_id=question_id,
            prompt_id=prompt_id,
            model=model,
            now=now,
        )
        if relate is not None:
            await repository.set_relate(
                session,
                user_id,
                reply_id,
                concept_id=relate[0],
                source_message_id=relate[1],
            )
        headers = trace_headers()
        await repository.touch_thread(
            session,
            thread.id,
            now,
            traceparent=headers.get(TRACEPARENT),
            request_id=headers.get(REQUEST_ID),
        )
        log.info("agent_reply_stored", has_question=question_id is not None)
        return reply_id


async def relate_candidates(
    uow: UnitOfWork, concept_id: UUID, *, now: datetime
) -> list[relate_core.Candidate]:
    """The familiar concepts the learner can build an explanation of `concept_id` on, best first.
    Read only: the relate finder's offer, with no choice made and nothing stored."""
    return await relate_finder.offered(uow, concept_id, now=now)


async def request_relate_plan(
    uow: UnitOfWork,
    concept_id: UUID,
    *,
    now: datetime,
    traceparent: str | None,
    request_id: str | None,
) -> UUID | None:
    """Queue the relate plan for a concept the caller is opening. Returns the new plan's id, to be
    sent after the commit, or None when no job is needed (see `relate.planner.request`)."""
    return await relate_planner.request(
        uow, concept_id, now=now, traceparent=traceparent, request_id=request_id
    )


async def rate_relate(uow: UnitOfWork, message_id: UUID, *, key: str, now: datetime) -> None:
    """Call a reply's relate callout not helpful. The familiar concept is not used again for this
    concept. Stored like the other ratings, as the newest row for its key. 404 for a message that
    is not the caller's tutor reply or has no callout; 409 while it is not finished."""
    with tracer.start_as_current_span("tutor.rate_relate"):
        await identity.require_active(uow)
        found = await repository.ratable(uow.session, uow.scope.user_id, message_id)
        if found is None or found.role != "assistant" or found.relate_concept_id is None:
            raise NotFoundError
        if found.status != "complete":
            raise MessageNotFinishedError
        await memory.record_rating(
            uow,
            concept_id=found.concept_id,
            thread_id=found.thread_id,
            message_id=message_id,
            helpful=False,
            block_id=None,
            key=key,
            now=now,
            anchor_concept_id=found.relate_concept_id,
        )
        log.info("relate_rated_not_helpful")


async def existing_thread(uow: UnitOfWork, concept_id: UUID) -> ThreadView:
    """The caller's thread on a concept if there is one, without creating it. 404 otherwise, so a
    visitor who opens a concept with no thread sees an empty panel and no row is written."""
    with tracer.start_as_current_span("tutor.existing_thread"):
        resolved = await graph.resolve_concept(uow.session, concept_id)
        found = await repository.find_thread(uow.session, uow.scope.user_id, resolved)
        if found is None:
            raise NotFoundError
        return await _view(uow, found[0], resolved)


async def read_thread(uow: UnitOfWork, thread_id: UUID) -> ThreadView:
    """The caller's thread with its messages. 404 for an id that is not theirs."""
    concept_id = await repository.thread_concept(uow.session, uow.scope.user_id, thread_id)
    if concept_id is None:
        raise NotFoundError
    return await _view(uow, thread_id, concept_id)


async def rate_message(
    uow: UnitOfWork,
    message_id: UUID,
    *,
    helpful: bool,
    block_id: str | None,
    key: str,
    now: datetime,
) -> memory.RatingRow:
    """Rate a finished tutor reply of the caller's, or one analogy block in it (`block_id`).
    404 for a message that is not theirs or not a tutor reply; 409 while it is not finished;
    422 for a block the message does not hold."""
    with tracer.start_as_current_span("tutor.rate_message"):
        await identity.require_active(uow)
        found = await repository.ratable(uow.session, uow.scope.user_id, message_id)
        if found is None or found.role != "assistant":
            raise NotFoundError
        if found.status != "complete":
            raise MessageNotFinishedError
        if block_id is not None and block_id not in {
            block.id for block in analogy_core.find_blocks(found.content)
        }:
            raise UnknownBlockError
        stored = await memory.record_rating(
            uow,
            concept_id=found.concept_id,
            thread_id=found.thread_id,
            message_id=message_id,
            helpful=helpful,
            block_id=block_id,
            key=key,
            now=now,
        )
        log.info("message_rated", helpful=helpful, analogy=block_id is not None)
        return stored


async def _level(uow: UnitOfWork, concept_id: UUID, name: str, *, now: datetime) -> str:
    """The level block for one concept: the caller's calibration, the state of each direct
    prerequisite (only through `learning.states_for`) and the open misconceptions on them. Runs
    in `begin_reply`'s short transaction and reads only the caller's own rows."""
    with tracer.start_as_current_span("tutor.build_level"):
        # The stored id may be one that was merged into another concept since: work on the
        # surviving one. The edges may name merged ids too, so resolve and de-duplicate them
        # before anything is read; the names come in one read, not one per prerequisite.
        concept_id = await graph.resolve_concept(uow.session, concept_id)
        edges = await graph.prerequisites_of(uow.session, concept_id)
        resolved = await graph.resolve_many(uow.session, sorted(edges.get(concept_id, ())))
        direct = sorted({survivor for survivor in resolved.values() if survivor != concept_id})
        names = await graph.concept_names(uow.session, direct)
        direct = [prerequisite_id for prerequisite_id in direct if prerequisite_id in names]
        states = await learning.states_for(uow, direct, now=now) if direct else {}
        flags = await learning.open_misconceptions(uow, direct)
        prerequisites = [
            level_core.Prerequisite(
                names[prerequisite_id],
                "known" if states[prerequisite_id] in ("learned", "fading") else "unknown",
                flags.get(prerequisite_id, ()),
            )
            for prerequisite_id in direct
        ]
        calibration = await graph.calibration_for(uow, concept_id)
        return level_core.build_level(name, calibration, prerequisites)


async def begin_reply(
    uow: UnitOfWork,
    thread_id: UUID,
    *,
    content: str | None,
    retry_message_id: UUID | None,
    now: datetime,
) -> Reply:
    """The one short transaction of a send: store the learner message and an assistant message
    with status `streaming` (or, for a retry, put the failed reply back to `streaming` under its
    own id). Raises `StreamInProgressError` while the thread's reply is still streaming."""
    with tracer.start_as_current_span("tutor.begin_reply"):
        await identity.require_active(uow)
        session, user_id = uow.session, uow.scope.user_id
        concept_id = await repository.lock_thread(session, user_id, thread_id)
        if concept_id is None:
            raise NotFoundError
        for message_id, updated_at in await repository.streaming(session, user_id, thread_id):
            if updated_at < now - _STALE:  # its stream died; the sweeper just has not run yet
                await repository.fail_stale(
                    session, user_id, message_id, cutoff=now - _STALE, now=now
                )
            else:
                raise StreamInProgressError
        words = await graph.concept_words(session, concept_id)
        if words is None:
            raise NotFoundError
        if retry_message_id is not None:
            last = await repository.last_assistant(session, user_id, thread_id)
            if (
                last is None
                or last.id != retry_message_id
                or last.status != "failed"
                or last.reply_to_id is None
            ):
                raise RetryNotPossibleError
            learner_id, assistant_id, before = last.reply_to_id, last.id, last.seq
            if not await repository.restart(session, user_id, assistant_id, now):
                raise RetryNotPossibleError
        else:
            assert content is not None  # noqa: S101 - the request model checks it
            learner_id, assistant_id = new_id(), new_id()
            for message_id, role, text, status, reply_to in (
                (learner_id, "user", content, "complete", None),
                (assistant_id, "assistant", "", "streaming", learner_id),
            ):
                await repository.insert_message(
                    session,
                    message_id=message_id,
                    thread_id=thread_id,
                    user_id=user_id,
                    role=role,  # type: ignore[arg-type]
                    content=text,
                    status=status,  # type: ignore[arg-type]
                    reply_to_id=reply_to,
                    now=now,
                )
            before = await repository.seq_of(session, user_id, assistant_id)
        headers = trace_headers()
        await repository.touch_thread(
            session,
            thread_id,
            now,
            traceparent=headers.get(TRACEPARENT),
            request_id=headers.get(REQUEST_ID),
        )
        turns = await repository.history(
            session, user_id, thread_id, before_seq=before, limit=core.MAX_HISTORY_MESSAGES
        )
        # What the learner called not helpful stays out of what the tutor sees next. Only the
        # caller's own ratings of this thread are read, in this same short transaction.
        hidden = core.unhelpful_blocks(
            [
                core.Rating(r.message_id, r.block_id, r.helpful, r.created_at)
                for r in await memory.ratings_of_thread(uow, thread_id)
            ]
        )
        shown = core.without_unhelpful(
            [core.Turn(role, text, message_id) for message_id, role, text in turns],  # type: ignore[arg-type]
            hidden,
        )
        conversation = core.render_history(shown)
        level = await _level(uow, concept_id, words[0], now=now)
        # The learner's own notes on this concept; notes they deleted are never read.
        notes = notes_core.build_notes(
            [notes_core.Note(n.kind, n.text) for n in await memory.notes_for(uow, concept_id)]
        )
        link = await _link(uow, concept_id)
        await repository.set_relate(
            session,
            user_id,
            assistant_id,
            concept_id=None if link is None else link.concept_id,
            source_message_id=None if link is None else link.message_id,
        )
        return Reply(
            thread_id,
            assistant_id,
            learner_id,
            {
                "concept": words[0],
                "description": words[1],
                "level": level,
                "memory": notes,
                "conversation": conversation,
                "relate": "" if link is None else relate_core.prompt_block(*link.names),
            },
            now,
            None if link is None else RelateRef(link.concept_id, link.message_id),
        )


@dataclass(frozen=True, slots=True)
class _Linked:
    concept_id: UUID
    message_id: UUID
    names: tuple[str, str]  # the familiar concept's name, then the plan's bridge text


async def _link(uow: UnitOfWork, concept_id: UUID) -> _Linked | None:
    """The relate plan's link for this concept, unless the learner called its callout not helpful
    or the plan has no usable anchor. Only the caller's own plan and ratings are read."""
    plan = await relate_planner.latest(uow, concept_id)
    if plan is None:
        return None
    dismissed = await memory.dismissed_anchors(uow, concept_id)
    link = relate_core.link_of(
        kind=plan.kind,
        anchor_concept_id=plan.anchor_concept_id,
        source_message_id=plan.source_message_id,
        bridge_text=plan.bridge_text,
        dismissed=dismissed,
    )
    if link is None:
        return None
    names = await graph.concept_names(uow.session, [link.concept_id])
    if link.concept_id not in names:
        return None
    return _Linked(link.concept_id, link.message_id, (names[link.concept_id], link.bridge))


async def finish_reply(
    uow: UnitOfWork,
    message_id: UUID,
    *,
    content: str,
    error_code: str | None,
    prompt_id: str | None,
    model: str | None,
    lease: datetime,
    now: datetime,
) -> bool:
    """Store the end of a stream: `complete`, or `failed` (with an `error_code`) keeping the
    partial text. False (and nothing stored) when the stream no longer owns the row: the sweeper
    failed it, or a retry started it again."""
    with tracer.start_as_current_span("tutor.finish_reply"):
        stored = await repository.finish(
            uow.session,
            uow.scope.user_id,
            message_id,
            content=content,
            status="complete" if error_code is None else "failed",
            error_code=error_code,
            prompt_id=prompt_id,
            model=model,
            lease=lease,
            now=now,
        )
        if not stored:
            log.info("reply_finish_skipped")
        return stored


async def heartbeat(uow: UnitOfWork, message_id: UUID, *, lease: datetime, now: datetime) -> bool:
    """Keep a long reply from being swept as stale. False when the stream lost the row."""
    return await repository.beat(uow.session, uow.scope.user_id, message_id, lease=lease, now=now)


async def sweep_stale(
    *,
    sched_db: SchedDatabase,
    database: Database,
    now: datetime,
    limit: int = SWEEP_BATCH,
) -> int:
    """Mark replies still `streaming` after 5 minutes as `failed` (a partial text stays).
    Returns how many were marked."""
    cutoff = now - _STALE
    async with sched_db.system_tx() as system:
        due = await repository.stale_ids(system.session, cutoff, limit)
    marked = 0
    for message_id, user_id in due:
        try:
            async with database.user_tx(user_id) as uow:
                if await repository.fail_stale(
                    uow.session, user_id, message_id, cutoff=cutoff, now=now
                ):
                    marked += 1
        except Exception as error:
            log.warning("tutor_sweep_failed", error=type(error).__name__)
    if marked:
        log.info("tutor_stale_failed", count=marked)
    return marked


@dataclass(frozen=True, slots=True)
class ThreadSnapshot:
    """What a background job needs to know about a thread at one of its messages."""

    concept_id: UUID
    traceparent: str | None  # of the request that last wrote to the thread
    request_id: str | None
    message_seq: int  # the position of the message asked about


async def thread_snapshot(
    uow: UnitOfWork, thread_id: UUID, message_id: UUID
) -> ThreadSnapshot | None:
    """The caller's thread and where one of its messages sits; None when either is not theirs."""
    found = await repository.thread_for_extraction(
        uow.session, uow.scope.user_id, thread_id, message_id
    )
    if found is None:
        return None
    return ThreadSnapshot(found.concept_id, found.traceparent, found.request_id, found.message_seq)


async def finished_turns(
    uow: UnitOfWork, thread_id: UUID, *, after_seq: int, upto_seq: int
) -> list[tuple[Literal["user", "assistant"], str]]:
    """The caller's finished messages with `after_seq < seq <= upto_seq`, oldest first."""
    rows = await repository.turns_between(
        uow.session, uow.scope.user_id, thread_id, after_seq=after_seq, upto_seq=upto_seq
    )
    return [("user" if role == "user" else "assistant", content) for role, content in rows]
