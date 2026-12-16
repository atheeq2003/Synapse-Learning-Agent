"""The home page read: next-step cards, the topics, the graph clusters and the grade queue.

It composes what the owning services already give: topic progress (`topiclist`), each stored
map and its learning path (`graph.service`), states and scores (`learning.service`), due reviews
and pending grades (`learning`). The rules (which card comes first, which concept each cluster
draws once) are pure code in `graph.core.dashboard`. Nothing here asks a model or writes.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.graph import service as graph
from synapse.graph import topiclist
from synapse.graph.core import dashboard as rules
from synapse.graph.core.dashboard import DEMO_TOUR
from synapse.graph.service import TopicMap
from synapse.identity import service as identity
from synapse.learning import service as learning
from synapse.learning.service import EffectiveState, ReviewDue
from synapse.platform.db import UnitOfWork

MAX_GRADES: Final = 50

tracer = trace.get_tracer("synapse.graph")
log = structlog.get_logger("synapse.graph")


@dataclass(frozen=True, slots=True)
class Node:
    concept_id: UUID
    name: str
    state: EffectiveState
    score: float | None


@dataclass(frozen=True, slots=True)
class ClusterView:
    topic_id: UUID
    name: str
    concepts: list[Node]


@dataclass(frozen=True, slots=True)
class GradeView:
    id: UUID
    concept_id: UUID
    concept_name: str
    topic_id: UUID | None  # the topic that draws the concept, when one does
    created_at: datetime


@dataclass(frozen=True, slots=True)
class GuidedView:
    """One guided card of the demo account: the kind, the topic whose map holds the concept, and the
    concept it opens."""

    kind: str
    topic_id: UUID
    concept_id: UUID
    concept_name: str


@dataclass(frozen=True, slots=True)
class Dashboard:
    due: ReviewDue
    cards: list[rules.Card]
    topics: list[topiclist.TopicProgress]
    clusters: list[ClusterView]
    grades: list[GradeView]
    guided: list[GuidedView]


async def dashboard(uow: UnitOfWork, *, now: datetime, max_depth: int) -> Dashboard:
    with tracer.start_as_current_span("graph.dashboard"):
        session = uow.session
        user_id = uow.scope.user_id
        found = await topiclist.topic_progress(uow, now=now)

        maps: dict[UUID, TopicMap] = await graph.topic_maps(
            session, [topic.topic_id for topic in found if topic.map_ready], user_id
        )
        concept_ids = {n.id for m in maps.values() for n in m.nodes}
        states = await learning.states_for(uow, concept_ids, now=now)

        paths = [
            rules.TopicPath(
                topic.topic_id,
                tuple(
                    graph.learning_path(
                        maps[topic.topic_id], states, max_depth=max_depth, now=now
                    ).order
                ),
            )
            for topic in found
            if topic.topic_id in maps
        ]
        due = await learning.review_summary(uow, now=now)
        cards = rules.next_steps(due.due, paths, states)

        ordered = [
            rules.TopicConcepts(topic.topic_id, tuple(n.id for n in maps[topic.topic_id].nodes))
            for topic in found
            if topic.topic_id in maps
        ]
        drawn = rules.clusters(ordered)
        all_drawn = [c for cluster in drawn for c in cluster.concepts]
        names = await graph.concept_names(session, all_drawn)
        scores = await learning.scores_for(uow, all_drawn, now=now)
        topic_names = {topic.topic_id: topic.name for topic in found}
        clusters = [
            ClusterView(
                cluster.topic_id,
                topic_names.get(cluster.topic_id, ""),
                [
                    Node(c, names.get(c, ""), states.get(c, "unknown"), scores.get(c))
                    for c in cluster.concepts
                ],
            )
            for cluster in drawn
        ]

        open_grades = await learning.pending_grades(uow, limit=MAX_GRADES)
        grade_concepts = [g.concept_id for g in open_grades]
        grade_names = await graph.concept_names(session, grade_concepts)
        topic_of: dict[UUID, UUID] = {}
        for cluster in drawn:
            for concept_id in cluster.concepts:
                topic_of.setdefault(concept_id, cluster.topic_id)
        grades = [
            GradeView(
                g.id,
                g.concept_id,
                grade_names.get(g.concept_id, ""),
                topic_of.get(g.concept_id),
                g.created_at,
            )
            for g in open_grades
        ]
    log.info(
        "dashboard_built",
        cards=len(cards),
        topics=len(found),
        clusters=len(clusters),
        grades=len(grades),
    )
    guided = await _guided(uow)
    return Dashboard(
        due=due,
        cards=cards,
        topics=found,
        clusters=clusters,
        grades=grades,
        guided=guided,
    )


async def _guided(uow: UnitOfWork) -> list[GuidedView]:
    """The demo account's guided cards: one per entry of `DEMO_TOUR` whose concept is on one of its
    maps. Nothing for any other learner. Read only."""
    if not await identity.is_demo(uow):
        return []
    cards: list[GuidedView] = []
    for kind, name in DEMO_TOUR:
        concept_id = await graph.concept_named(uow.session, name)
        if concept_id is None:
            continue
        holding = (await graph.topics_holding(uow, [concept_id])).get(concept_id, [])
        if holding:
            cards.append(GuidedView(kind, holding[0].topic_id, concept_id, name))
    return cards
