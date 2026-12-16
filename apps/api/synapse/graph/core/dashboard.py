"""What the home page offers: next-step cards and the graph clusters. Pure: the caller passes the
paths and states it read elsewhere, and gets back the order and the grouping.

A topic is active when its map is stored and something is left on its learning path. Its card
names the first concept on that path (prerequisites come first). The review card leads when
reviews are due.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal
from uuid import UUID

State = Literal["unknown", "learning", "fading", "learned"]
Action = Literal["review", "start", "continue"]

MAX_CARDS: Final = 10

# The demo account's guided cards on the home page: the kind of card and the concept it opens, by
# that concept's name in the demo fixture. The first shows a weak prerequisite being refreshed, the
# second a relate explanation and the earlier thread it links back to.
DEMO_TOUR: Final[tuple[tuple[str, str], ...]] = (
    ("refresh", "Transformers"),
    ("relate", "RNN"),
)


@dataclass(frozen=True, slots=True)
class TopicPath:
    topic_id: UUID
    path: tuple[UUID, ...]  # what is left to study on the topic, prerequisites first


@dataclass(frozen=True, slots=True)
class Card:
    kind: Literal["learn", "review"]
    action: Action
    topic_id: UUID | None  # None for the review card
    concept_id: UUID | None  # None for the review card
    state: State | None  # None for the review card
    count: int  # reviews due (review card); 0 otherwise


def action_for(state: State) -> Literal["start", "continue"]:
    """A learning card says Continue when the learner has started the concept, Start otherwise."""
    return "continue" if state == "learning" else "start"


def next_steps(
    due: int,
    topics: Sequence[TopicPath],
    states: Mapping[UUID, State],
    *,
    cap: int = MAX_CARDS,
) -> list[Card]:
    """The cards in order: the review card first when reviews are due, then one card per active
    topic, in the order given (newest topic first). At most `cap` cards."""
    cards: list[Card] = []
    if due > 0:
        cards.append(Card("review", "review", None, None, None, due))
    for topic in topics:
        if not topic.path:
            continue
        head = topic.path[0]
        state = states.get(head, "unknown")
        cards.append(Card("learn", action_for(state), topic.topic_id, head, state, 0))
    return cards[: max(cap, 0)]


@dataclass(frozen=True, slots=True)
class TopicConcepts:
    topic_id: UUID
    concepts: tuple[UUID, ...]  # every concept on the topic's stored map, in map order


@dataclass(frozen=True, slots=True)
class Cluster:
    topic_id: UUID
    concepts: tuple[UUID, ...]


def clusters(topics: Sequence[TopicConcepts]) -> list[Cluster]:
    """The graph's clusters, one per topic, in the order given. A concept on several topics sits
    in the first cluster that holds it, so every concept is drawn once. A topic whose concepts are
    all drawn already gets no cluster."""
    drawn: set[UUID] = set()
    result: list[Cluster] = []
    for topic in topics:
        own: list[UUID] = []
        for concept_id in topic.concepts:
            if concept_id not in drawn:
                drawn.add(concept_id)
                own.append(concept_id)
        if own:
            result.append(Cluster(topic.topic_id, tuple(own)))
    return result
