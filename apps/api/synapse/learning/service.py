"""Service functions of the learning module. The caller owns the transaction.

`record_evidence` is the only writer of evidence and knowledge state, and the only place
misconception flags change; `states_for` and `open_misconceptions` are the readers of state and
flags. All run inside the caller's `user_tx` (or the maintenance transaction of one learner).
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID

import structlog
from opentelemetry import trace
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.errors import NotFoundError
from synapse.graph import service as graph
from synapse.learning import config as mastery_config
from synapse.learning import fills, grades, repository
from synapse.learning import reminder_rows as reminder_store
from synapse.learning.core import book as replay
from synapse.learning.core import explain as explaining
from synapse.learning.core import knowledge, legacy, questions
from synapse.learning.core import mastery as scoring
from synapse.learning.core import refresh as weak_rules
from synapse.learning.core import reminders as reminder_rules
from synapse.learning.core import streak as streaks
from synapse.learning.core.knowledge import EffectiveState as EffectiveState
from synapse.learning.core.knowledge import KnowledgeState
from synapse.learning.core.mastery import Prerequisites, Rules
from synapse.learning.core.questions import History, Kind, Level
from synapse.platform.db import MaintUnitOfWork, UnitOfWork
from synapse.platform.ids import new_id


@dataclass(frozen=True, slots=True)
class ReviewDue:
    """How many reviews are due now, and when the next one falls due."""

    due: int
    next_due_at: datetime | None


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


@dataclass(frozen=True, slots=True)
class Review:
    """A scheduled review of a concept: a checked question served again when the card was due.
    A pass on a concept that is Fading makes it Learned again; a fail is a strong negative event and
    an FSRS lapse of the card. The review is timed by when it is recorded."""

    concept_id: UUID
    passed: bool
    idempotency_key: str
    occurred_at: datetime
    kind: Literal["review"] = "review"
    difficulty: Difficulty = "medium"
    question_id: UUID | None = None
    level: str | None = None
    sure: bool = False
    key_point_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExplainBack:
    """A learner's explanation of a concept, graded against its key points. The strongest
    evidence there is; `key_point_ids` are the points the explanation bears on."""

    concept_id: UUID
    passed: bool
    idempotency_key: str
    occurred_at: datetime
    kind: Literal["explain_back"] = "explain_back"
    difficulty: Difficulty = "medium"
    key_point_ids: tuple[str, ...] = ()


EvidenceInput = (
    CheckAnswer
    | ProbeAnswer
    | SelfReport
    | InferredPass
    | ChatSignal
    | MemoryEdit
    | DownstreamMistake
    | QuestionRetracted
    | ExplainBack
    | Review
)


@dataclass(frozen=True, slots=True)
class Recorded:
    seq: int
    duplicate: bool  # the key was used before: nothing was written


def _question_fields(evidence: EvidenceInput) -> dict[str, Any]:
    """The question an answer or a retraction names, and the answer's tags (`knowledge.Evidence`
    takes the same names)."""
    if isinstance(evidence, CheckAnswer | ProbeAnswer | Review):
        return {
            "question_id": evidence.question_id,
            "level": evidence.level,
            "sure": evidence.sure,
            "key_point_ids": evidence.key_point_ids,
        }
    if isinstance(evidence, QuestionRetracted):
        return {"question_id": evidence.question_id}
    if isinstance(evidence, ExplainBack):
        return {"key_point_ids": evidence.key_point_ids}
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
            recorded_at=now,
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
        after = replay.advance_cards(before, after, event, touched, lambda _c, _e: now)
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

    The review cards are folded again from the log: each card keeps the start it was stored with,
    and every review after that start is applied to it (see `learning.core.book.advance_cards`). A
    concept Learned with no stored card, such as one learned before cards existed, starts its card
    at `now` when `start_cards` is set, and at its own Learned event otherwise.

    Returns how many concepts the learner's early events made Known under the old rule that are
    not Learned now.
    """
    rows = await repository.events(session, user_id)
    if not rows:
        return 0
    early = {row.seq for row in rows if row.config_version == legacy.CONFIG_VERSION}
    snapshots = await _snapshots(session, rows, store_early_at=now)
    events = [_evidence(row) for row in rows]
    withdrawn = {row.seq for row in rows if row.withdrawn}
    held = await repository.cards(session, user_id)

    def start_of(concept_id: UUID, event: knowledge.Evidence) -> datetime:
        if concept_id in held:
            return held[concept_id].started_at
        return now if start_cards or event.recorded_at is None else event.recorded_at

    book, _ = replay.rebuild(
        (e for e in events if e.seq not in withdrawn), rules, snapshots, start_of=start_of
    )
    await repository.replace_book(
        session,
        user_id,
        book,
        config_version=rules.version,
        seq=max(row.seq for row in rows),
        now=now,
    )

    def learned(concept_id: UUID) -> bool:
        ks = book.concepts.get(concept_id, KnowledgeState())
        # A faded concept was Learned, so it is not counted as moved off the path.
        return knowledge.effective_state(ks, now) in (knowledge.LEARNED, knowledge.FADING)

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


async def _snapshots(
    session: AsyncSession,
    rows: Collection[repository.EventRow],
    *,
    store_early_at: datetime | None = None,
) -> dict[int, Prerequisites]:
    """The prerequisite map of each graph version the events name. The edges of the time of the
    early events were not kept, so the live ones stand in for their placeholder version; with
    `store_early_at` they are stored under it once, so every later replay agrees."""
    early = any(row.config_version == legacy.CONFIG_VERSION for row in rows)
    versions = {row.graph_version for row in rows if row.kind != knowledge.RETRACTED}
    stored = await repository.snapshots(session, versions)
    snapshots: dict[int, Prerequisites] = {}
    for version in versions:
        edges = stored.get(version)
        if edges is None and version == legacy.GRAPH_VERSION and early:
            edges = await graph.prerequisite_edges(session)
            if store_early_at is not None:
                await repository.store_snapshot(session, version, edges, now=store_early_at)
                log.info("early_graph_snapshot_stored", edges=len(edges))
                edges = await repository.snapshot(session, version)
        if edges is None:
            raise SnapshotMissingError(f"no graph snapshot for version {version}")
        snapshots[version] = scoring.prerequisite_map(edges)
    return snapshots


def _evidence(row: repository.EventRow) -> knowledge.Evidence:
    return knowledge.Evidence(
        recorded_at=row.recorded_at,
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


async def _graph_now(session: AsyncSession, *, now: datetime) -> tuple[int, Prerequisites]:
    """The live prerequisite map and its graph version. The first event under a version stores
    the edges; a replay reads them back, so it sees what the live scores saw."""
    edges = await graph.prerequisite_edges(session)
    version = scoring.graph_fingerprint(edges)
    if await repository.snapshot(session, version) is None:
        await repository.store_snapshot(session, version, edges, now=now)
    return version, scoring.prerequisite_map(edges)


async def current_graph_version(session: AsyncSession) -> int:
    """The graph version the live prerequisite map has now (the one new evidence would carry).
    Reads only; nothing is stored."""
    return scoring.graph_fingerprint(await graph.prerequisite_edges(session))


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


@dataclass(frozen=True, slots=True)
class WeakPrerequisite:
    concept_id: UUID
    state: EffectiveState


async def weak_prerequisites(
    uow: UnitOfWork, concept_id: UUID, *, now: datetime, threshold: int
) -> list[WeakPrerequisite]:
    """The direct prerequisites of a concept that are weak now (see `learning.core.refresh`), the
    earliest on the path first. Read only. 404 when the concept is not there."""
    survivor = await graph.resolve_existing_concept(uow.session, concept_id)
    prerequisites = scoring.prerequisite_map(await graph.prerequisite_edges(uow.session))
    direct = list(prerequisites.get(survivor, ()))
    if not direct:
        return []
    read = await _read(uow, direct)
    states = {c: knowledge.effective_state(read[c][0], now) for c in direct}
    weak = [c for c in direct if weak_rules.is_weak(read[c][0], now, threshold)]
    return [WeakPrerequisite(c, states[c]) for c in weak_rules.earliest_first(weak, prerequisites)]


async def open_misconceptions(
    uow: UnitOfWork, concept_ids: Collection[UUID]
) -> dict[UUID, tuple[str, ...]]:
    """The key points with an open misconception flag on each concept, sorted. A concept with
    none is left out. Key point ids only: no answer text leaves this function."""
    read = await _read(uow, concept_ids)
    return {concept_id: keys for concept_id, (_, keys) in read.items() if keys}


async def proven_concepts(uow: UnitOfWork, concept_ids: Collection[UUID]) -> set[UUID]:
    """The concepts of `concept_ids` on which the signed-in user has a passed answer of their own
    (a check, a review or an explanation). Probe answers, inferred passes and self-reports do not
    count. A concept with evidence under an id merged later counts for the surviving concept.
    This reads evidence presence only; state still comes from `states_for`."""
    if not concept_ids:
        return set()
    same = await graph.same_concepts(uow.session, list(concept_ids))
    wanted: set[UUID] = set()
    for survivor, older in same.values():
        wanted.add(survivor)
        wanted.update(older)
    proven = await repository.proven_ids(uow.session, uow.scope.user_id, wanted)
    return {
        concept_id
        for concept_id in concept_ids
        if same[concept_id][0] in proven or any(o in proven for o in same[concept_id][1])
    }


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


async def review_summary(uow: UnitOfWork, *, now: datetime) -> ReviewDue:
    """How many reviews are due now, and when the next one falls due (read only)."""
    from synapse.learning import reviews  # imported here: `reviews` imports this module

    found = await reviews.summary(uow, now=now)
    return ReviewDue(found.due, found.next_due_at)


async def due_concepts(uow: UnitOfWork, *, now: datetime, limit: int) -> list[UUID]:
    """The concepts with a review due now, most overdue first, at most `limit` (read only)."""
    from synapse.learning import reviews  # imported here: `reviews` imports this module

    return await reviews.due_concepts(uow, now=now, limit=limit)


async def review_due_times(uow: UnitOfWork) -> dict[UUID, datetime]:
    """When each of the learner's review cards falls due (read only)."""
    from synapse.learning import reviews  # imported here: `reviews` imports this module

    return await reviews.due_times(uow)


@dataclass(frozen=True, slots=True)
class CheckedQuestionRef:
    """One checked question, by id and level only: its stem and key stay where they are."""

    question_id: UUID
    level: Level


async def checked_question(
    uow: UnitOfWork, *, concept_id: UUID, seed: int
) -> CheckedQuestionRef | None:
    """One checked multiple-choice question for a concept, chosen by `seed`, or None when the bank
    has none. Read only: unlike `serve_questions` it asks for no fill and writes nothing. The
    concept must exist (NotFoundError otherwise)."""
    concept = await graph.resolve_existing_concept(uow.session, concept_id)
    bank = await fills.bank(uow.session, concept)
    picked = questions.pick_questions(
        bank,
        History(),
        {"recall": 1, "apply": 1, "transfer": 1},
        False,  # mcq only: a tool answer needs no model and no free-text grading
        seed,
        count=1,
    )
    if not picked:
        return None
    return CheckedQuestionRef(picked[0].id, picked[0].level)


async def checked_mcq_cards(
    uow: UnitOfWork, question_ids: Collection[UUID], *, concept_id: UUID
) -> dict[UUID, "ServedQuestion"]:
    """The checked multiple-choice questions of `concept_id` among `question_ids`, each as a
    learner sees it: the stem and the options, never the key or the rubric. A question that is
    not checked, not multiple choice, or belongs to another concept is left out. Read only, in
    a fixed number of reads."""
    found = await grades.questions(uow.session, list(question_ids))
    if not found:
        return {}
    wanted = await graph.resolve_concept(uow.session, concept_id)
    survivors = await graph.resolve_many(
        uow.session, sorted({q.concept_id for q in found.values()})
    )
    return {
        q.id: ServedQuestion(
            id=q.id,
            level=cast(Level, q.level),
            kind="mcq",
            stem=q.stem,
            options=q.options,
            key_point_ids=q.key_point_ids,
        )
        for q in found.values()
        if q.kind == "mcq" and survivors[q.concept_id] == wanted
    }


async def checked_mcq_card(
    uow: UnitOfWork, question_id: UUID, *, concept_id: UUID
) -> "ServedQuestion | None":
    """One checked multiple-choice question as a learner sees it (see `checked_mcq_cards`)."""
    return (await checked_mcq_cards(uow, [question_id], concept_id=concept_id)).get(question_id)


async def practice_streak(uow: UnitOfWork, *, now: datetime, zone: str | None = None) -> int:
    """Consecutive local days, in the learner's time zone, with a completed check or review (ending
    today, or yesterday while today has none yet). `zone` is the browser's zone when the caller
    sends a valid one; otherwise the saved reminder zone, otherwise UTC. Read only; see
    `core/streak.py`."""
    with tracer.start_as_current_span("learning.practice_streak"):
        if zone is None or not reminder_rules.valid_zone(zone):
            found = await reminder_store.prefs(uow.session, uow.scope.user_id)
            zone = found.zone if found is not None else "UTC"
        if not reminder_rules.valid_zone(zone):
            zone = "UTC"
        days = await repository.practice_days(
            uow.session,
            uow.scope.user_id,
            kinds=streaks.PRACTICE_KINDS,
            zone=zone,
            now=now,
        )
        return streaks.count(days, streaks.local_day(now, zone))


async def pending_grades(uow: UnitOfWork, *, limit: int) -> list[grades.OpenGrade]:
    """The signed-in learner's answers still waiting for a grade, newest first. Read only: nothing
    is graded here, and no evidence exists for these answers until they are."""
    return await grades.open_grades(uow.session, uow.scope.user_id, limit=limit)


async def scores_for(
    uow: UnitOfWork, concept_ids: Collection[UUID], *, now: datetime
) -> dict[UUID, float]:
    """The score to show for each concept, 0 to 1 with two decimals. A concept that is Unknown
    with no open misconception shows none and is left out."""
    read = await _read(uow, concept_ids)
    return {
        concept_id: explaining.hundredths(ks.mastery) / 100
        for concept_id, (ks, keys) in read.items()
        if keys or knowledge.effective_state(ks, now) != knowledge.UNKNOWN
    }


@dataclass(frozen=True, slots=True)
class ScoreEvent:
    """One event that changed a score. `effect` is signed, with two decimals; `raised` gives the
    direction when the effect rounds to 0. `question` and `answered_correctly` are set for an
    answer. `key` is the key the event was written under: whoever wrote it can find its source."""

    seq: int
    kind: str
    passed: bool
    occurred_at: datetime
    effect: float
    raised: bool
    question: str | None
    answered_correctly: bool | None
    key: str


@dataclass(frozen=True, slots=True)
class ScoreExplanation:
    concept_id: UUID  # the surviving concept
    state: EffectiveState
    score: float
    config_version: str
    misconception: bool
    events: tuple[ScoreEvent, ...]  # newest first; their effects add up to `score`


async def explain_score(
    uow: UnitOfWork, concept_id: UUID, *, now: datetime, rules: Rules | None = None
) -> ScoreExplanation:
    """Why the signed-in user's score on a concept is what it is, from a replay of their own log
    under `rules`. `NotFoundError` when they have no score on it."""
    rules = rules or mastery_config.current()
    user_id = uow.scope.user_id
    session = uow.session
    with tracer.start_as_current_span("learning.explain_score"):
        survivor, older = (await graph.same_concepts(session, [concept_id]))[concept_id]
        standings = await repository.stored_standings(session, user_id, {survivor, *older})
        if not standings:
            raise NotFoundError
        # The id whose row `states_for` reads: the survivor's own, else the newest older one.
        scored_id = (
            survivor if survivor in standings else max(standings, key=lambda c: standings[c][1])
        )
        rows = await repository.events(session, user_id)
        snapshots = await _snapshots(session, rows)
        explanation = explaining.explain(
            (_evidence(row) for row in rows if not row.withdrawn), rules, snapshots, scored_id
        )
        origins = await repository.origins(session, user_id, [c.seq for c in explanation.changes])
        ks, keys = (await _read(uow, [concept_id]))[concept_id]
    log.info("score_explained", events=len(explanation.changes))
    return ScoreExplanation(
        concept_id=survivor,
        state=knowledge.effective_state(ks, now),
        score=explanation.score / 100,
        config_version=rules.version,
        misconception=bool(keys),
        events=tuple(
            ScoreEvent(
                seq=change.seq,
                kind=change.kind,
                passed=change.passed,
                occurred_at=origins[change.seq].occurred_at,
                effect=change.effect / 100,
                raised=change.raised,
                question=origins[change.seq].question,
                answered_correctly=origins[change.seq].answered_correctly,
                key=origins[change.seq].key,
            )
            for change in explanation.changes
        ),
    )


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
