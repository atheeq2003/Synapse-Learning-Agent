"""The home page rules: which cards come first and how the graph draws each concept once. Pure."""

from uuid import UUID

from hypothesis import given
from hypothesis import strategies as st

from synapse.graph.core.dashboard import (
    MAX_CARDS,
    TopicConcepts,
    TopicPath,
    clusters,
    next_steps,
)

T1 = UUID("00000000-0000-4000-8000-000000000001")
T2 = UUID("00000000-0000-4000-8000-000000000002")
A = UUID("00000000-0000-4000-8000-00000000000a")
B = UUID("00000000-0000-4000-8000-00000000000b")
C = UUID("00000000-0000-4000-8000-00000000000c")


def test_a_topic_card_names_the_first_concept_on_its_path() -> None:
    cards = next_steps(0, [TopicPath(T1, (A, B))], {})
    assert len(cards) == 1
    card = cards[0]
    assert (card.kind, card.topic_id, card.concept_id) == ("learn", T1, A)
    assert card.action == "start" and card.state == "unknown"


def test_a_concept_already_being_learned_says_continue() -> None:
    cards = next_steps(0, [TopicPath(T1, (A,))], {A: "learning"})
    assert cards[0].action == "continue"
    assert cards[0].state == "learning"


def test_a_topic_with_nothing_left_on_its_path_has_no_card() -> None:
    assert next_steps(0, [TopicPath(T1, ())], {}) == []


def test_the_review_card_leads_when_reviews_are_due() -> None:
    cards = next_steps(3, [TopicPath(T1, (A,)), TopicPath(T2, (B,))], {})
    assert [c.kind for c in cards] == ["review", "learn", "learn"]
    review = cards[0]
    assert review.action == "review" and review.count == 3
    assert review.topic_id is None and review.concept_id is None


def test_no_review_card_when_nothing_is_due() -> None:
    assert [c.kind for c in next_steps(0, [TopicPath(T1, (A,))], {})] == ["learn"]


def test_topics_keep_the_order_they_are_given_in() -> None:
    cards = next_steps(0, [TopicPath(T2, (B,)), TopicPath(T1, (A,))], {})
    assert [c.topic_id for c in cards] == [T2, T1]


def test_the_cards_are_capped() -> None:
    topics = [TopicPath(UUID(int=i + 1), (UUID(int=1000 + i),)) for i in range(MAX_CARDS + 5)]
    assert len(next_steps(2, topics, {})) == MAX_CARDS
    assert len(next_steps(0, topics, {}, cap=2)) == 2
    assert next_steps(5, topics, {}, cap=0) == []


def test_a_concept_on_two_topics_is_drawn_in_the_first_cluster_only() -> None:
    drawn = clusters([TopicConcepts(T1, (A, B)), TopicConcepts(T2, (B, C))])
    assert [(c.topic_id, c.concepts) for c in drawn] == [(T1, (A, B)), (T2, (C,))]


def test_a_topic_with_every_concept_already_drawn_gets_no_cluster() -> None:
    drawn = clusters([TopicConcepts(T1, (A,)), TopicConcepts(T2, (A,))])
    assert [c.topic_id for c in drawn] == [T1]


# Each topic has its own id and lists its concepts once, in map order.
concept_lists = st.lists(
    st.lists(st.integers(min_value=1, max_value=40), max_size=12).map(
        lambda xs: tuple(UUID(int=x) for x in dict.fromkeys(xs))
    ),
    max_size=6,
)
topics_strategy = concept_lists.map(
    lambda lists: [TopicConcepts(UUID(int=500 + i), concepts) for i, concepts in enumerate(lists)]
)


@given(topics_strategy)
def test_every_concept_is_drawn_exactly_once_in_map_order(topics: list[TopicConcepts]) -> None:
    drawn = [c for cluster in clusters(topics) for c in cluster.concepts]
    wanted = {c for topic in topics for c in topic.concepts}
    assert len(drawn) == len(set(drawn))  # no concept twice
    assert set(drawn) == wanted  # none dropped, none invented
    by_topic = {t.topic_id: t.concepts for t in topics}
    for cluster in clusters(topics):
        kept = set(cluster.concepts)
        assert [c for c in by_topic[cluster.topic_id] if c in kept] == list(cluster.concepts)
