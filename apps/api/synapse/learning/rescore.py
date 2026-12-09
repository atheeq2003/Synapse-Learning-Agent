"""Rescore: replay learners under a new mastery config.

A change to `config/mastery.yaml` ships as a new `config_version`. `request` queues one
`rescores` row for that version and scope (every learner, or the learners with evidence on some
concepts and on the concepts that depend on them). `run` is the job: for each learner in scope it
takes the learner's writer lock, replays the learner's events from empty with the new rules and
the graph snapshot of each event's `graph_version`, and stores the scores. Each learner is one
`maint_tx`, so a failure keeps every learner already done and the rerun repeats the rest.

Evidence rows are never changed; only the mastery columns of `knowledge_states` are.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

import structlog
from opentelemetry import trace
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.graph import service as graph
from synapse.learning import repository
from synapse.learning.core import mastery as scoring
from synapse.learning.core.knowledge import prerequisite_closure
from synapse.learning.core.mastery import Rules
from synapse.platform.db import MaintDatabase, SystemUnitOfWork
from synapse.platform.ids import new_id
from synapse.platform.telemetry.errors import report_exception

log = structlog.get_logger("synapse.learning")
tracer = trace.get_tracer("synapse.learning")

Status = Literal["done", "failed", "skipped"]


class SnapshotMissingError(RuntimeError):
    """An event names a graph version that has no stored snapshot. The replay never guesses."""


@dataclass(frozen=True, slots=True)
class Outcome:
    status: Status
    users_done: int = 0
    error_code: str | None = None


def scope_key(concept_ids: Collection[UUID] | None) -> str:
    if concept_ids is None:
        return "all"
    return "concepts:" + ",".join(sorted(str(concept) for concept in concept_ids))


async def request(
    uow: SystemUnitOfWork,
    *,
    rules: Rules,
    concept_ids: Collection[UUID] | None,
    now: datetime,
) -> tuple[UUID, bool]:
    """Queue a rescore of `rules.version` for the scope. Returns the row's id and whether this
    call created it; the same version and scope again gives the existing row."""
    if concept_ids is not None and not concept_ids:
        raise ValueError("a rescore of some concepts needs at least one concept")
    key = scope_key(concept_ids)
    created = await repository.insert_rescore(
        uow.session,
        rescore_id=new_id(),
        config_version=rules.version,
        scope_key=key,
        concept_ids=concept_ids,
        now=now,
    )
    row = await repository.rescore_by_key(uow.session, rules.version, key)
    if row is None:  # pragma: no cover - the conflict names an existing row
        raise RuntimeError("rescore row missing after insert")
    log.info("rescore_requested", config_version=rules.version, new=created)
    return row.id, created


async def _affected_users(
    session: AsyncSession, concept_ids: tuple[UUID, ...] | None
) -> list[UUID]:
    """Every learner, or the learners with evidence on the scope or on a concept that depends on
    it in the live graph."""
    if concept_ids is None:
        return await repository.evidence_users(session, None)
    graph_map = scoring.prerequisite_map(await graph.prerequisite_edges(session))
    wanted = set(concept_ids)
    dependents = {c for c in graph_map if prerequisite_closure(c, graph_map) & wanted}
    return await repository.evidence_users(session, wanted | dependents)


async def _replay_user(maint: MaintDatabase, user_id: UUID, rules: Rules, now: datetime) -> None:
    async with maint.maint_tx(user_id) as uow:
        session = uow.session
        await repository.lock_user(session, user_id)
        events = await repository.events(session, user_id)
        if not events:
            return
        snapshots: dict[int, scoring.Prerequisites] = {}
        for version in {event.graph_version for event in events}:
            edges = await repository.snapshot(session, version)
            if edges is None:
                raise SnapshotMissingError(f"no graph snapshot for version {version}")
            snapshots[version] = scoring.prerequisite_map(edges)
        replayed = scoring.replay(
            (
                scoring.MasteryEvent(
                    seq=e.seq,
                    concept_id=e.concept_id,
                    kind=e.kind,
                    passed=e.passed,
                    difficulty=e.difficulty,
                    graph_version=e.graph_version,
                )
                for e in events
            ),
            rules,
            snapshots,
        )
        stored = await repository.stored_mastery(session, user_id)
        scores = {concept: replayed.get(concept, 0) for concept in {*stored, *replayed}}
        await repository.upsert_mastery(
            session,
            user_id,
            scores,
            config_version=rules.version,
            seq=max(e.seq for e in events),
            now=now,
        )


async def run(
    maint: MaintDatabase,
    *,
    rescore_id: UUID,
    rules: Rules,
    now: datetime,
) -> Outcome:
    """Replay every learner in the row's scope under `rules`. Safe to run again."""
    with tracer.start_as_current_span("learning.rescore"):
        async with maint.system_tx() as system:
            row = await repository.rescore_by_id(system.session, rescore_id)
            # A failed row runs again: its learners already done keep the same scores on a rerun.
            if row is None or row.status == "done":
                return Outcome("skipped")
            if row.config_version != rules.version:
                raise ValueError("the rescore row is for another config_version")
            await repository.set_rescore(
                system.session,
                rescore_id,
                status="running",
                users_done=0,
                error_code=None,
                ended_at=None,
            )
            users = await _affected_users(system.session, row.concept_ids)

        done = 0
        try:
            for user_id in users:
                await _replay_user(maint, user_id, rules, now)
                done += 1
        except SnapshotMissingError:
            return await _finish(maint, rescore_id, done, "graph_snapshot_missing", now)
        except Exception as error:
            # Only the class name goes to the log: database error text can quote statements.
            report_exception(error)
            log.warning(
                "rescore_failed", config_version=rules.version, error_class=type(error).__name__
            )
            return await _finish(maint, rescore_id, done, "replay_failed", now)
        return await _finish(maint, rescore_id, done, None, now)


async def _finish(
    maint: MaintDatabase, rescore_id: UUID, done: int, error_code: str | None, now: datetime
) -> Outcome:
    status: Literal["done", "failed"] = "failed" if error_code else "done"
    async with maint.system_tx() as system:
        await repository.set_rescore(
            system.session,
            rescore_id,
            status=status,
            users_done=done,
            error_code=error_code,
            ended_at=now,
        )
    log.info("rescore_ended", status=status, users_done=done, error_code=error_code)
    return Outcome(status, done, error_code)


async def request_and_run(
    maint: MaintDatabase,
    *,
    rules: Rules,
    concept_ids: Collection[UUID] | None,
    now: datetime,
) -> Outcome:
    """Queue the rescore and run it now (the operator command's path)."""
    async with maint.system_tx() as system:
        rescore_id, _ = await request(system, rules=rules, concept_ids=concept_ids, now=now)
    return await run(maint, rescore_id=rescore_id, rules=rules, now=now)
