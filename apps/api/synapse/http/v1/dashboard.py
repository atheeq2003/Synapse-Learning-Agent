"""`GET /v1/dashboard`: what the home page shows. The API decides every card, cluster and state; the
web only draws them. Reads only: nothing is written and no model is called."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel

from synapse.graph import dashboard as home
from synapse.graph.core.dashboard import MAX_CARDS
from synapse.http.client import SIGNED_IN_LIMIT
from synapse.http.effects import effects
from synapse.http.session import CurrentSession
from synapse.http.v1.topics import TopicListItem
from synapse.platform.settings import Settings

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])

State = Literal["unknown", "learning", "fading", "learned"]


class NextStepOut(BaseModel):
    """`review`: open the review session (`count` reviews are due). `start` and `continue` open
    the concept's thread on its topic (`topic_id`, `concept_id`)."""

    kind: Literal["learn", "review"]
    action: Literal["review", "start", "continue"]
    topic_id: UUID | None
    concept_id: UUID | None
    concept_name: str | None
    state: State | None
    count: int


class GraphNodeOut(BaseModel):
    concept_id: UUID
    name: str
    state: State
    score: float | None = None


class GraphClusterOut(BaseModel):
    """One topic's concepts, drawn together. A concept sits in the first cluster that holds it."""

    topic_id: UUID
    name: str
    concepts: list[GraphNodeOut]


class PendingGradeOut(BaseModel):
    """An answer waiting for its grade. Nothing counts for it until it is graded."""

    id: UUID
    concept_id: UUID
    concept_name: str
    topic_id: UUID | None
    created_at: datetime


class GuidedStepOut(BaseModel):
    """A guided card of the demo account. `refresh` opens a concept whose weak prerequisite is
    offered for a short review; `relate` opens a concept whose explanation links back to an earlier
    thread."""

    kind: Literal["refresh", "relate"]
    topic_id: UUID
    concept_id: UUID
    concept_name: str


class DashboardOut(BaseModel):
    due_reviews: int
    next_review_at: datetime | None
    next_steps: list[NextStepOut]
    topics: list[TopicListItem]
    graph: list[GraphClusterOut]
    pending_grades: list[PendingGradeOut]
    # Only the demo account has guided cards; every other learner gets an empty list.
    guided: list[GuidedStepOut]


@router.get("/dashboard", openapi_extra=effects("read"))
async def get_dashboard(request: Request, principal: CurrentSession) -> DashboardOut:
    """The signed-in learner's home page: at most 10 next steps (the review card first when
    reviews are due, then the next concept on each active topic, newest topic first), the topics
    with their state counts, the graph of every concept they hold, and the answers still waiting
    for a grade. States and scores are computed by the server from the learner's evidence."""
    settings: Settings = request.app.state.settings
    found = await home.dashboard(
        principal.uow, now=datetime.now(UTC), max_depth=settings.map_max_depth
    )
    names = {n.concept_id: n.name for c in found.clusters for n in c.concepts}
    names.update({t.concept_id: t.name for t in found.topics})
    return DashboardOut(
        due_reviews=found.due.due,
        next_review_at=found.due.next_due_at,
        next_steps=[
            NextStepOut(
                kind=card.kind,
                action=card.action,
                topic_id=card.topic_id,
                concept_id=card.concept_id,
                concept_name=names.get(card.concept_id) if card.concept_id else None,
                state=card.state,
                count=card.count,
            )
            for card in found.cards[:MAX_CARDS]
        ],
        topics=[
            TopicListItem(
                topic_id=t.topic_id,
                concept_id=t.concept_id,
                name=t.name,
                created_at=t.created_at,
                map_ready=t.map_ready,
                counts={
                    "learned": t.counts.learned,
                    "fading": t.counts.fading,
                    "learning": t.counts.learning,
                    "unknown": t.counts.unknown,
                    "total": t.counts.total,
                },
            )
            for t in found.topics
        ],
        graph=[
            GraphClusterOut(
                topic_id=c.topic_id,
                name=c.name,
                concepts=[
                    GraphNodeOut(concept_id=n.concept_id, name=n.name, state=n.state, score=n.score)
                    for n in c.concepts
                ],
            )
            for c in found.clusters
        ],
        pending_grades=[
            PendingGradeOut(
                id=g.id,
                concept_id=g.concept_id,
                concept_name=g.concept_name,
                topic_id=g.topic_id,
                created_at=g.created_at,
            )
            for g in found.grades
        ],
        guided=[
            GuidedStepOut(
                kind="refresh" if g.kind == "refresh" else "relate",
                topic_id=g.topic_id,
                concept_id=g.concept_id,
                concept_name=g.concept_name,
            )
            for g in found.guided
        ],
    )
