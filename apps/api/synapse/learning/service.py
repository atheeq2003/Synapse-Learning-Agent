"""Service functions of the learning module. The caller owns the transaction.

`record_evidence` is the only writer of evidence and knowledge state (AD-3); `states_for` is the
only reader of state. Both run inside the caller's `user_tx`.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.graph import service as graph
from synapse.learning import config as mastery_config
from synapse.learning import fills, grades, repository
from synapse.learning.core import knowledge, misconceptions, questions
from synapse.learning.core import mastery as scoring
from synapse.learning.core.knowledge import State as State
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


@dataclass(frozen=True, slots=True)
class CheckAnswer:
    """A verification answer to a checked question on one concept."""

    concept_id: UUID
    passed: bool
    idempotency_key: str
    occurred_at: datetime
    kind: Literal["check_answer"] = "check_answer"
    difficulty: Difficulty = "medium"


@dataclass(frozen=True, slots=True)
class ProbeAnswer:
    """An answer to a probe question on one concept."""

    concept_id: UUID
    passed: bool
    idempotency_key: str
    occurred_at: datetime
    kind: Literal["probe_answer"] = "probe_answer"
    difficulty: Difficulty = "medium"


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
    through the graph. It is never a pass and changes no Known state under config 0."""

    concept_id: UUID
    idempotency_key: str
    occurred_at: datetime
    passed: Literal[False] = False
    kind: Literal["downstream_mistake"] = "downstream_mistake"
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
)


@dataclass(frozen=True, slots=True)
class Recorded:
    seq: int
    duplicate: bool  # the key was used before: nothing was written
    newly_known: frozenset[UUID]
    newly_unknown: frozenset[UUID] = frozenset()


async def record_evidence(
    uow: UnitOfWork,
    evidence: EvidenceInput,
    *,
    now: datetime,
    rules: Rules | None = None,
) -> Recorded:
    """Add one event to the user's log and update their scores and states, in the caller's
    transaction. `rules` defaults to `config/mastery.yaml`.

    A repeated `idempotency_key` adds nothing and returns the first event's `seq`.
    """
    rules = rules or mastery_config.current()
    user_id = uow.scope.user_id
    session = uow.session
    with tracer.start_as_current_span("learning.record_evidence"):
        await repository.lock_user(session, user_id)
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
        )
        if seq is None:
            first = await repository.seq_for_key(session, user_id, evidence.idempotency_key)
            if first is None:  # the clash row vanished: the log is append-only, so never
                raise RuntimeError("evidence key clash without an event")
            return Recorded(first, True, frozenset())
        mastery_event = scoring.MasteryEvent(
            seq=seq,
            concept_id=concept_id,
            kind=evidence.kind,
            passed=evidence.passed,
            difficulty=evidence.difficulty,
            graph_version=graph_version,
        )
        touched = {concept_id, *knowledge.prerequisite_closure(concept_id, graph_map)}
        scores = await repository.stored_mastery(session, user_id, touched)
        moved = scoring.step(scores, mastery_event, rules, graph_map)
        await repository.upsert_mastery(
            session, user_id, moved, config_version=rules.version, seq=seq, now=now
        )
        event = knowledge.Evidence(seq, concept_id, evidence.kind, evidence.passed)
        if knowledge.clears(event):
            cleared = await repository.mark_unknown(
                session,
                user_id,
                [concept_id],
                config_version=rules.version,
                seq=seq,
                now=now,
            )
            log.info("evidence_recorded", kind=evidence.kind, newly_unknown=len(cleared))
            return Recorded(seq, False, frozenset(), frozenset(cleared))
        known = knowledge.step(frozenset(), event, graph_map)
        changed = await repository.mark_known(
            session,
            user_id,
            known,
            config_version=rules.version,
            seq=seq,
            now=now,
        )
        log.info("evidence_recorded", kind=evidence.kind, newly_known=len(changed))
        return Recorded(seq, False, frozenset(changed))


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
    takes (`record_evidence`). A memory reset holds it while it deletes, so an
    evidence write either finished before the reset or starts after it."""
    await repository.lock_user(uow.session, uow.scope.user_id)


async def states_for(
    uow: UnitOfWork, concept_ids: Collection[UUID], *, now: datetime
) -> dict[UUID, State]:
    """The effective state of each concept for the signed-in user at `now`. Every id is in the
    result; a concept with no evidence is Unknown.

    A concept has one state wherever it appears: an id merged into another is read as the
    surviving concept, and a row stored under an older merged id still counts. The surviving
    id's own row wins; otherwise the newest older row does.
    """
    if not concept_ids:
        return {}
    same = await graph.same_concepts(uow.session, list(concept_ids))
    wanted = {survivor for survivor, _ in same.values()}.union(
        *(older for _, older in same.values())
    )
    stored = await repository.stored_states(uow.session, uow.scope.user_id, wanted)
    result: dict[UUID, State] = {}
    for concept_id in concept_ids:
        survivor, older = same[concept_id]
        value = knowledge.merged_stored(
            stored.get(survivor), [stored[o] for o in older if o in stored]
        )
        result[concept_id] = knowledge.effective_state(_as_state(value), now)
    return result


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


GRADED_ANSWER_LIMIT: Final = 200


async def open_misconceptions(
    uow: UnitOfWork, concept_ids: Collection[UUID]
) -> dict[UUID, tuple[str, ...]]:
    """The open misconception ids on each concept, from the signed-in user's own graded
    answers (see `core.misconceptions`). A concept with none is left out. Ids only: no answer
    text leaves this function."""
    if not concept_ids:
        return {}
    rows = await grades.graded_points(
        uow.session, uow.scope.user_id, list(concept_ids), GRADED_ANSWER_LIMIT
    )
    points = [
        misconceptions.GradedPoint(
            concept_id,
            question_id,
            str(point["key_point_id"]),
            str(point["result"]),
            point.get("misconception_id"),
        )
        for concept_id, question_id, grade in rows
        for point in grade
        # A grade is written by validated code; a row that does not look like one is skipped
        # rather than failing the learner's send.
        if isinstance(point, dict) and "key_point_id" in point and "result" in point
    ]
    return misconceptions.open_flags(points)


def _as_state(value: str | None) -> State | None:
    return knowledge.KNOWN if value == knowledge.KNOWN else None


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
