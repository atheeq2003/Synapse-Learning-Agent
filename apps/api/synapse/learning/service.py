"""Service functions of the learning module. The caller owns the transaction.

`record_evidence` is the only writer of evidence and knowledge state, and the only place
misconception flags change; `states_for` and `open_misconceptions` are the readers of state and
flags. All run inside the caller's `user_tx` (or the maintenance transaction of one learner).
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import structlog
from opentelemetry import trace
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.graph import service as graph
from synapse.learning import config as mastery_config
from synapse.learning import fills, repository
from synapse.learning.core import book as replay
from synapse.learning.core import knowledge, legacy, questions, scheduling
from synapse.learning.core import mastery as scoring
from synapse.learning.core.knowledge import EffectiveState as EffectiveState
from synapse.learning.core.knowledge import KnowledgeState
from synapse.learning.core.mastery import Prerequisites, Rules
from synapse.learning.core.questions import History, Kind, Level
from synapse.platform.db import MaintUnitOfWork, UnitOfWork
from synapse.platform.ids import new_id

log = structlog.get_logger("synapse.learning")
tracer = trace.get_tracer("synapse.learning")

# The graph version of an event is the fingerprint of the prerequisite edges it was scored
# against (`scoring.graph_fingerprint`): it changes exactly when the shared graph does. Its edges
# are kept in `graph_snapshots`, so a replay uses the graph each event saw.

Difficulty = Literal["easy", "medium", "hard"]


class SnapshotMissingError(RuntimeError):
    """An event names a graph version that has no stored snapshot. The replay never guesses."""


@dataclass(frozen=True, slots=True)
class CheckAnswer:
    """A verification answer to a checked question on one concept. `sure` is the learner's
    confidence tag; `key_point_ids` are the key points the answer bears on (see
    `learning.core.grading.touched_key_points`)."""

    concept_id: UUID
    passed: bool
    idempotency_key: str
    occurred_at: datetime
    kind: Literal["check_answer"] = "check_answer"
    difficulty: Difficulty = "medium"
    question_id: UUID | None = None
    level: str | None = None
    sure: bool = False
    key_point_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProbeAnswer:
    """An answer to a probe question on one concept."""

    concept_id: UUID
    passed: bool
    idempotency_key: str
    occurred_at: datetime
    kind: Literal["probe_answer"] = "probe_answer"
    difficulty: Difficulty = "medium"
    question_id: UUID | None = None
    level: str | None = None
    sure: bool = False
    key_point_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class InferredPass:
    """A prerequisite the learner must know because they passed a probe question on a concept
    that depends on it. One explicit event row per prerequisite (never implied by the answer)."""

    concept_id: UUID
    idempotency_key: str
    occurred_at: datetime
    passed: Literal[True] = True
    kind: Literal["inferred_pass"] = "inferred_pass"
    difficulty: Difficulty = "medium"


@dataclass(frozen=True, slots=True)
class SelfReport:
    """ "I know this" (`passed=True`, a weak prior: no state change) or "I don't know this"
    (`passed=False`: the concept is Unknown again)."""

    concept_id: UUID
    passed: bool
    idempotency_key: str
    occurred_at: datetime
    kind: Literal["self_report"] = "self_report"
    difficulty: Difficulty = "medium"


@dataclass(frozen=True, slots=True)
class ChatSignal:
    """A hint from a finished tutor thread that the learner seemed to follow it (`passed=True`) or
    to be lost (`passed=False`). The weakest evidence there is: it is logged and never changes a
    state."""

    concept_id: UUID
    passed: bool
    idempotency_key: str
    occurred_at: datetime
    kind: Literal["chat_signal"] = "chat_signal"
    difficulty: Difficulty = "medium"


@dataclass(frozen=True, slots=True)
class MemoryEdit:
    """The learner deleted one of their memory notes on this concept. It keeps the evidence log
    complete and never changes a state (`passed` is always False and means nothing here)."""

    concept_id: UUID
    idempotency_key: str
    occurred_at: datetime
    passed: Literal[False] = False
    kind: Literal["memory_edit"] = "memory_edit"
    difficulty: Difficulty = "medium"


@dataclass(frozen=True, slots=True)
class DownstreamMistake:
    """A mistake on a concept that depends on its prerequisites: the prerequisites lose mastery
    through the graph. It is never a pass and changes no state."""

    concept_id: UUID
    idempotency_key: str
    occurred_at: datetime
    passed: Literal[False] = False
    kind: Literal["downstream_mistake"] = "downstream_mistake"
    difficulty: Difficulty = "medium"


@dataclass(frozen=True, slots=True)
class QuestionRetracted:
    """A checked question was found to be wrong after use (`synapse questions retract`). Its
    answers no longer count: a replay leaves them out, and the learner's standings are rebuilt
    from the rest of the log. Written by the operator's maintenance transaction, for each learner
    with evidence on the question."""

    concept_id: UUID
    question_id: UUID
    idempotency_key: str
    occurred_at: datetime
    passed: Literal[False] = False
    kind: Literal["question_retracted"] = "question_retracted"
    difficulty: Difficulty = "medium"


# The other kinds of evidence (explain_back, ...) join this union with the stories that make them.
EvidenceInput = (
    CheckAnswer
    | ProbeAnswer
    | SelfReport
    | InferredPass
    | ChatSignal
    | MemoryEdit
    | DownstreamMistake
    | QuestionRetracted
)


@dataclass(frozen=True, slots=True)
class Recorded:
    seq: int
    duplicate: bool  # the key was used before: nothing was written


def _question_fields(evidence: EvidenceInput) -> dict[str, Any]:
    """The question an answer or a retraction names, and the answer's tags (`knowledge.Evidence`
    takes the same names)."""
    if isinstance(evidence, CheckAnswer | ProbeAnswer):
        return {
            "question_id": evidence.question_id,
            "level": evidence.level,
            "sure": evidence.sure,
            "key_point_ids": evidence.key_point_ids,
        }
    if isinstance(evidence, QuestionRetracted):
        return {"question_id": evidence.question_id}
    return {}


async def record_evidence(
    uow: UnitOfWork | MaintUnitOfWork,
    evidence: EvidenceInput,
    *,
    now: datetime,
    rules: Rules | None = None,
) -> Recorded:
    """Add one event to the user's log and update their scores, states and misconception flags,
    in the caller's transaction. `rules` defaults to `config/mastery.yaml`.

    A repeated `idempotency_key` adds nothing and returns the first event's `seq`. A retraction
    rebuilds the learner's standings and flags from their whole log (see `rebuild_user`).
    """
    rules = rules or mastery_config.current()
    user_id = uow.scope.user_id
    session = uow.session
    with tracer.start_as_current_span("learning.record_evidence"):
        await repository.lock_user(session, user_id)
        if isinstance(evidence, QuestionRetracted):
            # A retraction scores nothing, so it needs no graph: its concept is the question's.
            # Graph version 1 is a placeholder that the replay never looks up.
            seq = await repository.insert_event(
                session,
                event_id=new_id(),
                user_id=user_id,
                concept_id=evidence.concept_id,
                kind=evidence.kind,
                passed=False,
                difficulty=evidence.difficulty,
                key=evidence.idempotency_key,
                config_version=rules.version,
                graph_version=1,
                occurred_at=evidence.occurred_at,
                now=now,
                **_question_fields(evidence),
            )
            if seq is None:
                first = await repository.seq_for_key(session, user_id, evidence.idempotency_key)
                if first is None:  # the clash row vanished: the log is append-only, so never
                    raise RuntimeError("evidence key clash without an event")
                return Recorded(first, True)
            await rebuild_user(session, user_id, rules=rules, now=now)
            log.info("question_retracted_recorded")
            return Recorded(seq, False)

        concept_id = await graph.resolve_concept(session, evidence.concept_id)
        graph_version, graph_map = await _graph_now(session, now=now)
        seq = await repository.insert_event(
            session,
            event_id=new_id(),
            user_id=user_id,
            concept_id=concept_id,
            kind=evidence.kind,
            passed=evidence.passed,
            difficulty=evidence.difficulty,
            key=evidence.idempotency_key,
            config_version=rules.version,
            graph_version=graph_version,
            occurred_at=evidence.occurred_at,
            now=now,
            **_question_fields(evidence),
        )
        if seq is None:
            first = await repository.seq_for_key(session, user_id, evidence.idempotency_key)
            if first is None:  # the clash row vanished: the log is append-only, so never
                raise RuntimeError("evidence key clash without an event")
            return Recorded(first, True)
        event = knowledge.Evidence(
            seq=seq,
            concept_id=concept_id,
            kind=evidence.kind,
            passed=evidence.passed,
            difficulty=evidence.difficulty,
            graph_version=graph_version,
            **_question_fields(evidence),
        )
        touched = {concept_id, *knowledge.prerequisite_closure(concept_id, graph_map)}
        before = await repository.load_book(session, user_id, touched)
        scores = {concept: ks.mastery for concept, ks in before.concepts.items() if ks.mastery}
        moved = scoring.step(
            scores,
            scoring.MasteryEvent(
                seq=seq,
                concept_id=concept_id,
                kind=evidence.kind,
                passed=evidence.passed,
                difficulty=evidence.difficulty,
                graph_version=graph_version,
            ),
            rules,
            graph_map,
        )
        after = knowledge.advance(before, event, graph_map, moved)
        await repository.write_book(
            session,
            user_id,
            before,
            after,
            touched,
            config_version=rules.version,
            seq=seq,
            now=now,
        )
        log.info("evidence_recorded", kind=evidence.kind)
        return Recorded(seq, False)


async def rebuild_user(
    session: AsyncSession,
    user_id: UUID,
    *,
    rules: Rules,
    now: datetime,
    start_cards: bool = False,
) -> int:
    """Replace the learner's standings and misconception flags with the replay of their whole log
    under `rules`. The caller holds the learner's lock. Evidence rows are never changed. A learner
    with no evidence keeps no rows.

    A review card stays on a concept that was Learned in the replay, with its dates. With
    `start_cards`, each concept that is Learned and has no card gets one starting at `now`, not at
    the time of the old evidence, so no review is overdue on the day of the rescore.

    Returns how many concepts the learner's early events made Known under the old rule that are
    not Learned now.
    """
    rows = await repository.events(session, user_id)
    if not rows:
        return 0
    early = {row.seq for row in rows if row.config_version == legacy.CONFIG_VERSION}
    versions = {row.graph_version for row in rows if row.kind != knowledge.RETRACTED}
    snapshots: dict[int, Prerequisites] = {}
    for version in versions:
        edges = await repository.snapshot(session, version)
        if edges is None and version == legacy.GRAPH_VERSION and early:
            # The edges of that time were not kept. The live ones are stored under the
            # placeholder version once, so every later replay agrees with this one.
            live = await graph.prerequisite_edges(session)
            await repository.store_snapshot(session, version, live, now=now)
            log.info("early_graph_snapshot_stored", edges=len(live))
            edges = await repository.snapshot(session, version)
        if edges is None:
            raise SnapshotMissingError(f"no graph snapshot for version {version}")
        snapshots[version] = scoring.prerequisite_map(edges)
    events = [
        knowledge.Evidence(
            seq=row.seq,
            concept_id=row.concept_id,
            kind=row.kind,
            passed=row.passed,
            difficulty=row.difficulty,
            graph_version=row.graph_version,
            question_id=row.question_id,
            level=row.level,
            sure=row.sure,
            key_point_ids=row.key_point_ids,
        )
        for row in rows
    ]
    withdrawn = {row.seq for row in rows if row.withdrawn}
    book, _ = replay.rebuild((e for e in events if e.seq not in withdrawn), rules, snapshots)
    held = await repository.cards(session, user_id)
    await repository.replace_book(
        session,
        user_id,
        book,
        config_version=rules.version,
        seq=max(row.seq for row in rows),
        now=now,
    )
    cards = {
        concept: card
        for concept, card in held.items()
        if concept in book.concepts and book.concepts[concept].once_learned
    }

    def learned(concept_id: UUID) -> bool:
        ks = book.concepts.get(concept_id, KnowledgeState())
        return knowledge.effective_state(ks, now) == knowledge.LEARNED

    if start_cards:
        for concept_id in book.concepts:
            if concept_id not in cards and learned(concept_id):
                cards[concept_id] = scheduling.first_card(now)
    await repository.set_cards(session, user_id, cards)
    was_known = legacy.known((e for e in events if e.seq in early), snapshots)
    if not was_known:
        return 0
    # Counted as `states_for` reads them: ids merged since are one concept, and the surviving
    # id's own standing wins over the older ones.
    survivors = await graph.resolve_many(session, [*was_known, *book.concepts])
    learned_by_an_older_id = {survivors[c] for c in book.concepts if learned(c)}
    return sum(
        1
        for survivor in {survivors[c] for c in was_known}
        if not (
            learned(survivor) if survivor in book.concepts else survivor in learned_by_an_older_id
        )
    )


async def _graph_now(session: AsyncSession, *, now: datetime) -> tuple[int, Prerequisites]:
    """The live prerequisite map and its graph version. The first event under a version stores
    the edges; a replay reads them back, so it sees what the live scores saw."""
    edges = await graph.prerequisite_edges(session)
    version = scoring.graph_fingerprint(edges)
    if await repository.snapshot(session, version) is None:
        await repository.store_snapshot(session, version, edges, now=now)
    return version, scoring.prerequisite_map(edges)


async def hold_writer_lock(uow: UnitOfWork | MaintUnitOfWork) -> None:
    """Take, until the transaction ends, the per-user lock every writer of the user's knowledge
    takes (`record_evidence`). A memory reset holds it while it deletes, so an evidence write
    either finished before the reset or starts after it."""
    await repository.lock_user(uow.session, uow.scope.user_id)


async def _read(
    uow: UnitOfWork, concept_ids: Collection[UUID]
) -> dict[UUID, tuple[KnowledgeState, tuple[str, ...]]]:
    """For each concept: its state inputs (with the open flag count) and its open misconception
    key points. A concept has one knowledge wherever it appears: an id merged into another is read
    as the surviving concept, and rows stored under an older merged id still count. The surviving
    id's own row wins; otherwise the newest older row does."""
    if not concept_ids:
        return {}
    same = await graph.same_concepts(uow.session, list(concept_ids))
    wanted: set[UUID] = set()
    for survivor, older in same.values():
        wanted.add(survivor)
        wanted.update(older)
    user_id = uow.scope.user_id
    standings = await repository.stored_standings(uow.session, user_id, wanted)
    keys = await repository.open_keys(uow.session, user_id, wanted)
    result: dict[UUID, tuple[KnowledgeState, tuple[str, ...]]] = {}
    for concept_id in concept_ids:
        survivor, older = same[concept_id]
        stored = knowledge.merged_stored(
            standings.get(survivor), [standings[o] for o in older if o in standings]
        )
        open_keys = tuple(sorted({key for c in (survivor, *older) for key in keys.get(c, ())}))
        state = stored if stored is not None else KnowledgeState()
        result[concept_id] = (replace(state, open_misconceptions=len(open_keys)), open_keys)
    return result


async def states_for(
    uow: UnitOfWork, concept_ids: Collection[UUID], *, now: datetime
) -> dict[UUID, EffectiveState]:
    """The effective state of each concept for the signed-in user at `now`. Every id is in
    the result; a concept with no evidence is Unknown."""
    read = await _read(uow, concept_ids)
    return {concept_id: knowledge.effective_state(ks, now) for concept_id, (ks, _) in read.items()}


async def open_misconceptions(
    uow: UnitOfWork, concept_ids: Collection[UUID]
) -> dict[UUID, tuple[str, ...]]:
    """The key points with an open misconception flag on each concept, sorted. A concept with
    none is left out. Key point ids only: no answer text leaves this function."""
    read = await _read(uow, concept_ids)
    return {concept_id: keys for concept_id, (_, keys) in read.items() if keys}


async def activity(uow: UnitOfWork) -> dict[UUID, datetime]:
    """When the signed-in user last had evidence on each concept, keyed by the surviving concept
    id (an event stored under an id merged later counts for the concept it was merged into)."""
    stored = await repository.activity(uow.session, uow.scope.user_id)
    if not stored:
        return {}
    survivors = await graph.resolve_many(uow.session, list(stored))
    result: dict[UUID, datetime] = {}
    for concept_id, last_at in stored.items():
        survivor = survivors[concept_id]
        if survivor not in result or last_at > result[survivor]:
            result[survivor] = last_at
    return result


@dataclass(frozen=True, slots=True)
class ServedQuestion:
    """What a learner sees of a question: never the key or the rubric."""

    id: UUID
    level: Level
    kind: Kind
    stem: str
    options: tuple[str, ...]
    key_point_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Served:
    """The picked questions, and the fill job this call created (it needs a message once the
    caller's transaction has committed), if the stock was low and no fill stood in the way."""

    questions: list[ServedQuestion]
    fill_id: UUID | None


async def serve_questions(
    uow: UnitOfWork,
    *,
    concept_id: UUID,
    history: History,
    level_mix: Mapping[Level, int],
    llm_available: bool,
    seed: int,
    count: int,
    now: datetime,
    traceparent: str | None,
    request_id: str | None,
) -> Served:
    """Pick checked questions for a concept (pure `pick_questions`), and ask for another fill
    when the stock of checked questions is low. The ask is idempotent: a running fill, or one
    that began within the cooldown, means no new row."""
    with tracer.start_as_current_span("learning.serve_questions"):
        concept_id = await graph.resolve_concept(uow.session, concept_id)
        bank = await fills.bank(uow.session, concept_id)
        picked = questions.pick_questions(
            bank, history, level_mix, llm_available, seed, count=count
        )
        stems = await fills.stems(uow.session, [q.id for q in picked])
        served = [
            ServedQuestion(
                q.id, q.level, q.kind, stems[q.id].stem, stems[q.id].options, q.key_point_ids
            )
            for q in picked
            if q.id in stems
        ]
        fill_id: UUID | None = None
        if questions.needs_fill(len(bank)):
            candidate = new_id()
            if await fills.insert_fill(
                uow.session,
                fill_id=candidate,
                concept_id=concept_id,
                lease_until=now + timedelta(seconds=questions.FILL_QUEUE_GRACE_SECONDS),
                traceparent=traceparent,
                request_id=request_id,
                now=now,
                every_fill=False,
                cutoff=now - timedelta(seconds=questions.FILL_COOLDOWN_SECONDS),
            ):
                fill_id = candidate
                log.info("question_fill_requested", fill_id=str(candidate), stock=len(bank))
        return Served(served, fill_id)
