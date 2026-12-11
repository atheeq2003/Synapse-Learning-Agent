"""SQL for `evidence_events`, `knowledge_states`, `misconception_flags` and the rescore job rows.
Everything runs under the caller's `user_tx` or `maint_tx` (row-level security) and also filters by
user. The app role can insert events, never change one."""

import json
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import BigInteger, Row, Text, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.learning.core import misconceptions
from synapse.learning.core.knowledge import Book, KnowledgeState
from synapse.learning.core.scheduling import Card

# One lock per user, shared by every writer of that user's knowledge. It is taken by key
# text, not by user id bits, so it cannot clash with the graph-write lock.
_LOCK_USER: Final = text(
    "SELECT pg_advisory_xact_lock(hashtextextended('learning:' || :user_id, 0))"
)
# The key's event is written once. A clash on (user_id, idempotency_key) writes nothing.
_INSERT_EVENT: Final = text(
    """
    INSERT INTO evidence_events
        (id, user_id, seq, concept_id, kind, passed, difficulty, idempotency_key, config_version,
         graph_version, occurred_at, created_at, question_id, level, sure, key_point_ids)
    SELECT :id, :user_id,
           (SELECT coalesce(max(seq), 0) + 1 FROM evidence_events WHERE user_id = :user_id),
           :concept_id, :kind, :passed, :difficulty, :key, :config_version, :graph_version,
           :occurred_at, :now, :question_id, :level, :sure, :key_point_ids
    ON CONFLICT (user_id, idempotency_key) DO NOTHING RETURNING seq
    """
).bindparams(bindparam("key_point_ids", type_=ARRAY(Text)))
_EVENT_BY_KEY: Final = text(
    "SELECT seq FROM evidence_events WHERE user_id = :user_id AND idempotency_key = :key"
)
# Events from before mastery scores (config "0") name no question and no level. The stored
# answer names the question, so both are read from there. `withdrawn` marks an early answer whose
# question was rejected since: it was retracted before a retraction could find it.
_EVENTS: Final = text(
    """
    SELECT e.seq, e.concept_id, e.kind, e.passed, e.difficulty, e.graph_version,
           coalesce(e.question_id, a.question_id) AS question_id,
           coalesce(e.level, q.level) AS level, e.sure, e.key_point_ids, e.config_version,
           coalesce(q.status = 'rejected', false) AS withdrawn, e.created_at
    FROM evidence_events e
    LEFT JOIN check_answers a
        ON e.config_version = '0' AND a.user_id = e.user_id AND a.evidence_seq = e.seq
    LEFT JOIN questions q ON q.id = a.question_id
    WHERE e.user_id = :user_id ORDER BY e.seq
    """
)
# When each event happened, the key it was written under, and for an answer the question it was.
_ORIGINS: Final = text(
    """
    SELECT e.seq, e.occurred_at, e.idempotency_key, q.stem, a.passed AS answered_correctly
    FROM evidence_events e
    LEFT JOIN check_answers a ON a.user_id = e.user_id AND a.evidence_seq = e.seq
    LEFT JOIN questions q ON q.id = a.question_id
    WHERE e.user_id = :user_id AND e.seq = ANY(:seqs)
    """
).bindparams(bindparam("seqs", type_=ARRAY(BigInteger)))
_STANDINGS: Final = text(
    "SELECT concept_id, mastery, cleared, applied, once_learned, updated_seq, stability_days,"
    " fsrs_difficulty, due_at, last_review, card_started_at FROM knowledge_states"
    " WHERE user_id = :user_id AND concept_id = ANY(:ids)"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_UPSERT_STANDING: Final = text(
    """
    INSERT INTO knowledge_states
        (user_id, concept_id, mastery, cleared, applied, once_learned, config_version,
         updated_seq, updated_at, stability_days, fsrs_difficulty, due_at, last_review,
         card_started_at)
    VALUES
        (:user_id, :concept_id, :mastery, :cleared, :applied, :once_learned, :config_version,
         :seq, :now, :stability_days, :difficulty, :due_at, :last_review, :card_started_at)
    ON CONFLICT (user_id, concept_id) DO UPDATE
        SET mastery = EXCLUDED.mastery, cleared = EXCLUDED.cleared,
            applied = EXCLUDED.applied, once_learned = EXCLUDED.once_learned,
            config_version = EXCLUDED.config_version, updated_seq = EXCLUDED.updated_seq,
            updated_at = EXCLUDED.updated_at, stability_days = EXCLUDED.stability_days,
            fsrs_difficulty = EXCLUDED.fsrs_difficulty, due_at = EXCLUDED.due_at,
            last_review = EXCLUDED.last_review, card_started_at = EXCLUDED.card_started_at
    """
)
_FLAGS: Final = text(
    "SELECT concept_id, key_point_id, status, question_id, updated_seq FROM misconception_flags"
    " WHERE user_id = :user_id AND concept_id = ANY(:ids)"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_UPSERT_FLAG: Final = text(
    """
    INSERT INTO misconception_flags
        (user_id, concept_id, key_point_id, status, question_id, updated_seq, updated_at)
    VALUES (:user_id, :concept_id, :key_point_id, :status, :question_id, :seq, :now)
    ON CONFLICT (user_id, concept_id, key_point_id) DO UPDATE
        SET status = EXCLUDED.status, question_id = EXCLUDED.question_id,
            updated_seq = EXCLUDED.updated_seq, updated_at = EXCLUDED.updated_at
    """
)
_OPEN_KEYS: Final = text(
    "SELECT concept_id, key_point_id FROM misconception_flags"
    " WHERE user_id = :user_id AND status = 'open' AND concept_id = ANY(:ids)"
    " ORDER BY key_point_id"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_DELETE_STANDINGS: Final = text("DELETE FROM knowledge_states WHERE user_id = :user_id")
_DELETE_FLAGS: Final = text("DELETE FROM misconception_flags WHERE user_id = :user_id")
_CARDS: Final = text(
    "SELECT concept_id, stability_days, fsrs_difficulty, due_at, last_review, card_started_at"
    " FROM knowledge_states WHERE user_id = :user_id AND due_at IS NOT NULL"
)
_QUESTION_USERS: Final = text(
    "SELECT user_id FROM question_evidence_index WHERE question_id = :question_id ORDER BY user_id"
)


@dataclass(frozen=True, slots=True)
class EventRow:
    seq: int
    concept_id: UUID
    kind: str
    passed: bool
    difficulty: str = "medium"
    graph_version: int = 1
    question_id: UUID | None = None
    level: str | None = None
    sure: bool = False
    key_point_ids: tuple[str, ...] = ()
    config_version: str = ""
    withdrawn: bool = False
    recorded_at: datetime | None = None


async def lock_user(session: AsyncSession, user_id: UUID) -> None:
    await session.execute(_LOCK_USER, {"user_id": str(user_id)})


async def insert_event(
    session: AsyncSession,
    *,
    event_id: UUID,
    user_id: UUID,
    concept_id: UUID,
    kind: str,
    passed: bool,
    difficulty: str,
    key: str,
    config_version: str,
    graph_version: int,
    occurred_at: datetime,
    now: datetime,
    question_id: UUID | None = None,
    level: str | None = None,
    sure: bool = False,
    key_point_ids: Collection[str] | None = None,
) -> int | None:
    """The new event's `seq`, or None when the key was already used."""
    seq = await session.scalar(
        _INSERT_EVENT,
        {
            "id": event_id,
            "user_id": user_id,
            "concept_id": concept_id,
            "kind": kind,
            "passed": passed,
            "difficulty": difficulty,
            "key": key,
            "config_version": config_version,
            "graph_version": graph_version,
            "occurred_at": occurred_at,
            "now": now,
            "question_id": question_id,
            "level": level,
            "sure": sure,
            "key_point_ids": sorted(key_point_ids) if key_point_ids else None,
        },
    )
    return None if seq is None else int(seq)


async def seq_for_key(session: AsyncSession, user_id: UUID, key: str) -> int | None:
    seq = await session.scalar(_EVENT_BY_KEY, {"user_id": user_id, "key": key})
    return None if seq is None else int(seq)


async def events(session: AsyncSession, user_id: UUID) -> list[EventRow]:
    result = await session.execute(_EVENTS, {"user_id": user_id})
    return [
        EventRow(
            r.seq,
            r.concept_id,
            r.kind,
            r.passed,
            r.difficulty,
            r.graph_version,
            r.question_id,
            r.level,
            r.sure,
            tuple(r.key_point_ids or ()),
            r.config_version,
            r.withdrawn,
            r.created_at,
        )
        for r in result
    ]


@dataclass(frozen=True, slots=True)
class Origin:
    """Where an event came from. `question` and `answered_correctly` are set for an answer."""

    occurred_at: datetime
    key: str
    question: str | None
    answered_correctly: bool | None


async def origins(session: AsyncSession, user_id: UUID, seqs: Collection[int]) -> dict[int, Origin]:
    if not seqs:
        return {}
    result = await session.execute(_ORIGINS, {"user_id": user_id, "seqs": list(seqs)})
    return {
        r.seq: Origin(r.occurred_at, r.idempotency_key, r.stem, r.answered_correctly)
        for r in result
    }


async def stored_standings(
    session: AsyncSession, user_id: UUID, concept_ids: Collection[UUID]
) -> dict[UUID, tuple[KnowledgeState, int]]:
    """Each stored standing with the seq of its last write; a concept with no row is left out."""
    if not concept_ids:
        return {}
    result = await session.execute(_STANDINGS, {"user_id": user_id, "ids": list(concept_ids)})
    return {
        r.concept_id: (
            KnowledgeState(
                mastery=r.mastery,
                cleared=r.cleared,
                applied=r.applied,
                once_learned=r.once_learned,
                card=_card_of(r),
            ),
            r.updated_seq,
        )
        for r in result
    }


def _card_of(row: Row[Any]) -> Card | None:
    """The review card of a stored row, or None: the five card columns are set together or not."""
    if row.due_at is None:
        return None
    return Card(
        row.stability_days, row.fsrs_difficulty, row.due_at, row.last_review, row.card_started_at
    )


def _standing_params(
    user_id: UUID,
    concept_id: UUID,
    ks: KnowledgeState,
    *,
    config_version: str,
    seq: int,
    now: datetime,
) -> dict[str, Any]:
    card = ks.card
    return {
        "user_id": user_id,
        "concept_id": concept_id,
        "mastery": ks.mastery,
        "cleared": ks.cleared,
        "applied": ks.applied,
        "once_learned": ks.once_learned,
        "config_version": config_version,
        "seq": seq,
        "now": now,
        "stability_days": None if card is None else card.stability_days,
        "difficulty": None if card is None else card.difficulty,
        "due_at": None if card is None else card.due_at,
        "last_review": None if card is None else card.last_review,
        "card_started_at": None if card is None else card.started_at,
    }


async def load_book(session: AsyncSession, user_id: UUID, concept_ids: Collection[UUID]) -> Book:
    """The stored standing and flags of the concepts given: what `knowledge.advance` needs."""
    if not concept_ids:
        return Book()
    ids = list(concept_ids)
    standings = await stored_standings(session, user_id, ids)
    concepts = {concept: ks for concept, (ks, _) in standings.items()}
    flags = await session.execute(_FLAGS, {"user_id": user_id, "ids": ids})
    book_flags = {
        (r.concept_id, r.key_point_id): misconceptions.FlagRow(
            open=r.status == "open", seq=r.updated_seq, question_id=r.question_id
        )
        for r in flags
    }
    return Book(concepts, book_flags)


async def write_book(
    session: AsyncSession,
    user_id: UUID,
    before: Book,
    after: Book,
    concept_ids: Collection[UUID],
    *,
    config_version: str,
    seq: int,
    now: datetime,
) -> None:
    """Store the standing of the concepts given and the flags that changed from `before` to
    `after`. Rows that did not change are not written."""
    standings = [
        _standing_params(user_id, concept_id, ks, config_version=config_version, seq=seq, now=now)
        for concept_id in concept_ids
        for ks in [after.concepts.get(concept_id, KnowledgeState())]
        # An event that moved nothing writes nothing: no row appears for a concept with no state.
        if after.concepts.get(concept_id, KnowledgeState())
        != before.concepts.get(concept_id, KnowledgeState())
    ]
    if standings:
        await session.execute(_UPSERT_STANDING, standings)
    changed = [
        _flag_params(user_id, key, row, seq, now)
        for key, row in after.flags.items()
        if before.flags.get(key) != row
    ]
    if changed:
        await session.execute(_UPSERT_FLAG, changed)


async def replace_book(
    session: AsyncSession,
    user_id: UUID,
    book: Book,
    *,
    config_version: str,
    seq: int,
    now: datetime,
) -> None:
    """Replace the user's standing and flags with `book` (a replay's result)."""
    await session.execute(_DELETE_STANDINGS, {"user_id": user_id})
    await session.execute(_DELETE_FLAGS, {"user_id": user_id})
    if book.concepts:
        await session.execute(
            _UPSERT_STANDING,
            [
                _standing_params(
                    user_id, concept_id, ks, config_version=config_version, seq=seq, now=now
                )
                for concept_id, ks in book.concepts.items()
            ],
        )
    if book.flags:
        await session.execute(
            _UPSERT_FLAG,
            [_flag_params(user_id, key, row, seq, now) for key, row in book.flags.items()],
        )


_LAST_REVIEW_QUESTION: Final = text(
    "SELECT question_id FROM evidence_events WHERE user_id = :user_id AND concept_id = :concept"
    " AND kind = 'review' AND question_id IS NOT NULL ORDER BY seq DESC LIMIT 1"
)


async def last_review_question(
    session: AsyncSession, user_id: UUID, concept_id: UUID
) -> UUID | None:
    """The question of the learner's latest review of the concept, if it had one."""
    result = await session.scalar(
        _LAST_REVIEW_QUESTION, {"user_id": user_id, "concept": concept_id}
    )
    return None if result is None else UUID(str(result))


_LAST_REVIEW_QUESTIONS: Final = text(
    "SELECT DISTINCT ON (concept_id) concept_id, question_id FROM evidence_events"
    " WHERE user_id = :user_id AND concept_id = ANY(:concepts) AND kind = 'review'"
    " AND question_id IS NOT NULL ORDER BY concept_id, seq DESC"
).bindparams(bindparam("concepts", type_=ARRAY(PG_UUID(as_uuid=True))))


async def last_review_questions(
    session: AsyncSession, user_id: UUID, concept_ids: Collection[UUID]
) -> dict[UUID, UUID]:
    """The question of the learner's latest review of each concept that had one, in one read."""
    if not concept_ids:
        return {}
    result = await session.execute(
        _LAST_REVIEW_QUESTIONS, {"user_id": user_id, "concepts": list(concept_ids)}
    )
    return {r.concept_id: r.question_id for r in result}


async def cards(session: AsyncSession, user_id: UUID) -> dict[UUID, Card]:
    """The learner's review cards, by concept (the rows that hold one)."""
    result = await session.execute(_CARDS, {"user_id": user_id})
    return {r.concept_id: card for r in result if (card := _card_of(r)) is not None}


def _flag_params(
    user_id: UUID, key: tuple[UUID, str], row: misconceptions.FlagRow, seq: int, now: datetime
) -> dict[str, Any]:
    concept_id, key_point_id = key
    return {
        "user_id": user_id,
        "concept_id": concept_id,
        "key_point_id": key_point_id,
        "status": "open" if row.open else "closed",
        "question_id": row.question_id,
        "seq": seq,
        "now": now,
    }


async def open_keys(
    session: AsyncSession, user_id: UUID, concept_ids: Collection[UUID]
) -> dict[UUID, tuple[str, ...]]:
    """The open misconception key points of each concept given, sorted; a concept with none is
    left out."""
    if not concept_ids:
        return {}
    result = await session.execute(_OPEN_KEYS, {"user_id": user_id, "ids": list(concept_ids)})
    found: dict[UUID, list[str]] = {}
    for r in result:
        found.setdefault(r.concept_id, []).append(r.key_point_id)
    return {concept: tuple(keys) for concept, keys in found.items()}


async def question_users(session: AsyncSession, question_id: UUID) -> list[UUID]:
    """Learners with evidence on a question, from the id-only index."""
    result = await session.execute(_QUESTION_USERS, {"question_id": question_id})
    return [r.user_id for r in result]


_ACTIVITY: Final = text(
    """
    SELECT concept_id, max(created_at) AS last_at FROM evidence_events
    WHERE user_id = :user_id GROUP BY concept_id
    """
)


# The concepts (of :ids) on which the user has a passed answer of their own: a check, a review or
# an explanation. Probe answers, inferred passes and self-reports are not in :kinds.
_PROVEN: Final = text(
    """
    SELECT DISTINCT concept_id FROM evidence_events
    WHERE user_id = :user_id AND passed AND kind = ANY(:kinds) AND concept_id = ANY(:ids)
    """
).bindparams(
    bindparam("kinds", type_=ARRAY(Text)),
    bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))),
)
OWN_PASS_KINDS: Final = ("check_answer", "review", "explain_back")


async def proven_ids(
    session: AsyncSession, user_id: UUID, concept_ids: Collection[UUID]
) -> set[UUID]:
    """The stored concept ids among `concept_ids` with a passed own-answer event of the user."""
    if not concept_ids:
        return set()
    result = await session.execute(
        _PROVEN,
        {"user_id": user_id, "kinds": list(OWN_PASS_KINDS), "ids": list(concept_ids)},
    )
    return {row.concept_id for row in result}


async def activity(session: AsyncSession, user_id: UUID) -> dict[UUID, datetime]:
    """When each concept the user has evidence on last got an event (stored ids, not resolved)."""
    result = await session.execute(_ACTIVITY, {"user_id": user_id})
    return {r.concept_id: r.last_at for r in result}


# The local days (in :zone) on which the user completed an answer, up to :now. One row per day.
_PRACTICE_DAYS: Final = text(
    """
    SELECT DISTINCT CAST(e.created_at AT TIME ZONE CAST(:zone AS text) AS date) AS day
    FROM evidence_events e
    WHERE e.user_id = :user_id AND e.kind = ANY(:kinds) AND e.created_at <= :now
    """
).bindparams(bindparam("kinds", type_=ARRAY(Text)))


async def practice_days(
    session: AsyncSession, user_id: UUID, *, kinds: Collection[str], zone: str, now: datetime
) -> set[date]:
    """The local days of the user's completed answers (of `kinds`) up to `now`, in `zone`."""
    result = await session.execute(
        _PRACTICE_DAYS,
        {"user_id": user_id, "kinds": sorted(kinds), "zone": zone, "now": now},
    )
    return {row.day for row in result}


_SNAPSHOT: Final = text("SELECT edges FROM graph_snapshots WHERE graph_version = :version")
_SNAPSHOTS: Final = text(
    "SELECT graph_version, edges FROM graph_snapshots WHERE graph_version = ANY(:versions)"
).bindparams(bindparam("versions", type_=ARRAY(BigInteger)))
_STORE_SNAPSHOT: Final = text(
    """
    INSERT INTO graph_snapshots (graph_version, edges, created_at)
    VALUES (:version, CAST(:edges AS jsonb), :now)
    ON CONFLICT (graph_version) DO NOTHING
    """
)


async def snapshot(session: AsyncSession, graph_version: int) -> list[tuple[UUID, UUID]] | None:
    """The prerequisite edges stored for `graph_version`, or None when none were stored."""
    edges = await session.scalar(_SNAPSHOT, {"version": graph_version})
    if edges is None:
        return None
    return [(UUID(src), UUID(dst)) for src, dst in edges]


async def snapshots(
    session: AsyncSession, graph_versions: Collection[int]
) -> dict[int, list[tuple[UUID, UUID]]]:
    """The stored edges of each of `graph_versions`, in one read. A version with none stored is
    left out."""
    if not graph_versions:
        return {}
    result = await session.execute(_SNAPSHOTS, {"versions": list(graph_versions)})
    return {r.graph_version: [(UUID(src), UUID(dst)) for src, dst in r.edges] for r in result}


async def store_snapshot(
    session: AsyncSession,
    graph_version: int,
    edges: Collection[tuple[UUID, UUID]],
    *,
    now: datetime,
) -> None:
    """Keep the edges under `graph_version`. A version already stored is left as it is."""
    payload = json.dumps(sorted([str(src), str(dst)] for src, dst in edges))
    await session.execute(_STORE_SNAPSHOT, {"version": graph_version, "edges": payload, "now": now})


@dataclass(frozen=True, slots=True)
class RescoreRow:
    id: UUID
    config_version: str
    concept_ids: tuple[UUID, ...] | None
    status: str
    users_done: int
    known_not_learned: int


_INSERT_RESCORE: Final = text(
    """
    INSERT INTO rescores (id, config_version, scope_key, concept_ids, status, created_at)
    VALUES (:id, :config_version, :scope_key, :concept_ids, 'queued', :now)
    ON CONFLICT (config_version, scope_key) DO NOTHING
    RETURNING id
    """
).bindparams(bindparam("concept_ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_RESCORE_BY_KEY: Final = text(
    "SELECT id, config_version, concept_ids, status, users_done, known_not_learned FROM rescores"
    " WHERE config_version = :config_version AND scope_key = :scope_key"
)
_RESCORE_BY_ID: Final = text(
    "SELECT id, config_version, concept_ids, status, users_done, known_not_learned FROM rescores"
    " WHERE id = :id"
)
_SET_RESCORE: Final = text(
    """
    UPDATE rescores
    SET status = :status, users_done = :users_done, known_not_learned = :known_not_learned,
        error_code = :error_code, ended_at = :ended_at
    WHERE id = :id
    """
)
_EVIDENCE_USERS: Final = text(
    "SELECT DISTINCT user_id FROM learning_evidence_index ORDER BY user_id"
)
_EVIDENCE_USERS_ON: Final = text(
    "SELECT DISTINCT user_id FROM learning_evidence_index WHERE concept_id = ANY(:ids)"
    " ORDER BY user_id"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))


def _row(row: Row[Any]) -> RescoreRow:
    concept_ids = row.concept_ids
    return RescoreRow(
        id=row.id,
        config_version=row.config_version,
        concept_ids=None if concept_ids is None else tuple(concept_ids),
        status=row.status,
        users_done=row.users_done,
        known_not_learned=row.known_not_learned,
    )


async def insert_rescore(
    session: AsyncSession,
    *,
    rescore_id: UUID,
    config_version: str,
    scope_key: str,
    concept_ids: Collection[UUID] | None,
    now: datetime,
) -> bool:
    """Queue a rescore. False when the same version and scope already has a row."""
    created = await session.scalar(
        _INSERT_RESCORE,
        {
            "id": rescore_id,
            "config_version": config_version,
            "scope_key": scope_key,
            "concept_ids": None if concept_ids is None else sorted(concept_ids, key=str),
            "now": now,
        },
    )
    return created is not None


async def rescore_by_key(
    session: AsyncSession, config_version: str, scope_key: str
) -> RescoreRow | None:
    result = await session.execute(
        _RESCORE_BY_KEY, {"config_version": config_version, "scope_key": scope_key}
    )
    row = result.first()
    return None if row is None else _row(row)


async def rescore_by_id(session: AsyncSession, rescore_id: UUID) -> RescoreRow | None:
    result = await session.execute(_RESCORE_BY_ID, {"id": rescore_id})
    row = result.first()
    return None if row is None else _row(row)


async def set_rescore(
    session: AsyncSession,
    rescore_id: UUID,
    *,
    status: str,
    users_done: int,
    known_not_learned: int,
    error_code: str | None,
    ended_at: datetime | None,
) -> None:
    await session.execute(
        _SET_RESCORE,
        {
            "id": rescore_id,
            "status": status,
            "users_done": users_done,
            "known_not_learned": known_not_learned,
            "error_code": error_code,
            "ended_at": ended_at,
        },
    )


async def evidence_users(session: AsyncSession, concept_ids: Collection[UUID] | None) -> list[UUID]:
    """Learners with evidence (on any of `concept_ids` when given), from the id-only index."""
    if concept_ids is None:
        result = await session.execute(_EVIDENCE_USERS)
    else:
        if not concept_ids:
            return []
        result = await session.execute(_EVIDENCE_USERS_ON, {"ids": list(concept_ids)})
    return [r.user_id for r in result]
