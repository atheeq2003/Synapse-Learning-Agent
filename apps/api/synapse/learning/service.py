"""Service functions of the learning module. The caller owns the transaction.

`record_evidence` is the only writer of evidence and knowledge state (AD-3); `states_for` is the
only reader of state. Both run inside the caller's `user_tx`.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.graph import service as graph
from synapse.learning import repository
from synapse.learning.core import knowledge
from synapse.learning.core.knowledge import State
from synapse.platform.db import UnitOfWork
from synapse.platform.ids import new_id

log = structlog.get_logger("synapse.learning")
tracer = trace.get_tracer("synapse.learning")

# Bumped when a change to the shared graph means old events need a look. Stored on every event.
GRAPH_VERSION: Final = 1


@dataclass(frozen=True, slots=True)
class CheckAnswer:
    """A verification answer to a checked question on one concept."""

    concept_id: UUID
    passed: bool
    idempotency_key: str
    occurred_at: datetime
    kind: Literal["check_answer"] = "check_answer"


@dataclass(frozen=True, slots=True)
class ProbeAnswer:
    """An answer to a probe question on one concept."""

    concept_id: UUID
    passed: bool
    idempotency_key: str
    occurred_at: datetime
    kind: Literal["probe_answer"] = "probe_answer"


# The other kinds of AD-3 (self_report, inferred_pass, explain_back, ...) join this union with
# the stories that make them.
EvidenceInput = CheckAnswer | ProbeAnswer


@dataclass(frozen=True, slots=True)
class Recorded:
    seq: int
    duplicate: bool  # the key was used before: nothing was written
    newly_known: frozenset[UUID]


async def record_evidence(uow: UnitOfWork, evidence: EvidenceInput, *, now: datetime) -> Recorded:
    """Add one event to the user's log and update their states, in the caller's transaction.

    A repeated `idempotency_key` adds nothing and returns the first event's `seq`.
    """
    user_id = uow.scope.user_id
    session = uow.session
    with tracer.start_as_current_span("learning.record_evidence"):
        await repository.lock_user(session, user_id)
        concept_id = await graph.resolve_concept(session, evidence.concept_id)
        seq = await repository.insert_event(
            session,
            event_id=new_id(),
            user_id=user_id,
            concept_id=concept_id,
            kind=evidence.kind,
            passed=evidence.passed,
            key=evidence.idempotency_key,
            config_version=knowledge.CONFIG_VERSION,
            graph_version=GRAPH_VERSION,
            occurred_at=evidence.occurred_at,
            now=now,
        )
        if seq is None:
            first = await repository.seq_for_key(session, user_id, evidence.idempotency_key)
            if first is None:  # the clash row vanished: the log is append-only, so never
                raise RuntimeError("evidence key clash without an event")
            return Recorded(first, True, frozenset())
        prerequisites = await graph.prerequisites_of(session, concept_id)
        event = knowledge.Evidence(seq, concept_id, evidence.kind, evidence.passed)
        known = knowledge.step(frozenset(), event, prerequisites)
        changed = await repository.mark_known(
            session,
            user_id,
            known,
            config_version=knowledge.CONFIG_VERSION,
            seq=seq,
            now=now,
        )
        log.info("evidence_recorded", kind=evidence.kind, newly_known=len(changed))
        return Recorded(seq, False, frozenset(changed))


async def states_for(
    uow: UnitOfWork, concept_ids: Collection[UUID], *, now: datetime
) -> dict[UUID, State]:
    """The effective state of each concept for the signed-in user at `now`. Every id is in the
    result; a concept with no evidence is Unknown."""
    stored = await repository.stored_states(uow.session, uow.scope.user_id, concept_ids)
    return {
        concept_id: knowledge.effective_state(_as_state(stored.get(concept_id)), now)
        for concept_id in concept_ids
    }


def _as_state(value: str | None) -> State | None:
    return knowledge.KNOWN if value == knowledge.KNOWN else None
