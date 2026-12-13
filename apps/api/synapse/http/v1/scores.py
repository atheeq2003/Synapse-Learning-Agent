"""`GET /v1/concepts/{id}/score`: why the learner's score on a concept is what it is.

The score and each effect are computed by the server from a replay of the learner's own evidence;
the web only shows them.
"""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel

from synapse.graph import service as graph
from synapse.http.client import SIGNED_IN_LIMIT
from synapse.http.effects import effects
from synapse.http.session import CurrentSession
from synapse.learning import service as learning
from synapse.memory import service as memory

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])


class MessageSource(BaseModel):
    """The tutor message a chat signal was read from, in the concept's thread on a topic map."""

    kind: Literal["message"] = "message"
    topic_id: UUID
    message_id: UUID


class CheckSource(BaseModel):
    """The check question the learner answered."""

    kind: Literal["check"] = "check"
    question: str
    answered_correctly: bool


class ScoreEvent(BaseModel):
    """One event that changed the score. `effect` is signed; `raised` gives the direction when it
    rounds to 0. `source` is null when the event has none (a self-report, an inferred pass)."""

    occurred_at: datetime
    signal: Literal[
        "self_report",
        "check_answer",
        "probe_answer",
        "inferred_pass",
        "chat_signal",
        "downstream_mistake",
        "review",
        "quick_check",
        "explain_back",
    ]
    passed: bool
    effect: float
    raised: bool
    source: MessageSource | CheckSource | None


class ScoreExplanation(BaseModel):
    """`score` is 0 to 1. `events` are newest first and their effects add up to `score`.
    `misconception`: a flag is open on this concept."""

    concept_id: UUID
    state: Literal["unknown", "learning", "fading", "learned"]
    score: float
    config_version: str
    misconception: bool
    events: list[ScoreEvent]


@router.get("/concepts/{concept_id}/score", openapi_extra=effects("read"))
async def get_concept_score(concept_id: UUID, principal: CurrentSession) -> ScoreExplanation:
    """Why the signed-in learner's score on a concept is what it is: every piece of their
    evidence that changed it. 404 when they have no score on it."""
    uow = principal.uow
    found = await learning.explain_score(uow, concept_id, now=datetime.now(UTC))
    messages = await memory.signal_messages(
        uow, [e.key for e in found.events if e.kind == "chat_signal"]
    )
    # A message is only reachable through a topic map that holds the concept below its root: the
    # root has no tutor panel.
    holding = (
        (await graph.topics_holding(uow, [found.concept_id]))[found.concept_id] if messages else []
    )
    topic = next((t for t in holding if t.concept_id != found.concept_id), None)

    def source(event: learning.ScoreEvent) -> MessageSource | CheckSource | None:
        if event.question is not None and event.answered_correctly is not None:
            return CheckSource(question=event.question, answered_correctly=event.answered_correctly)
        message_id = messages.get(event.key)
        if message_id is not None and topic is not None:
            return MessageSource(topic_id=topic.topic_id, message_id=message_id)
        return None

    return ScoreExplanation(
        concept_id=found.concept_id,
        state=found.state,
        score=found.score,
        config_version=found.config_version,
        misconception=found.misconception,
        events=[
            ScoreEvent(
                occurred_at=e.occurred_at,
                signal=e.kind,
                passed=e.passed,
                effect=e.effect,
                raised=e.raised,
                source=source(e),
            )
            for e in found.events
        ],
    )
