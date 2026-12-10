"""A concept has one state on every map that holds it, and `GET /v1/topics` counts them."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_map_stream import concept_row, events, new_topic, sse
from tests.integration.topic_fakes import unique

pytestmark = pytest.mark.integration


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def user(api: Api) -> User:
    return Harness(api).user(confirm=True)


def stored_map(api: Api, root: UUID, held: list[UUID]) -> None:
    """A committed base map: the root and the given prerequisites, one edge each."""
    map_id = uuid4()
    api.owner(
        "INSERT INTO base_maps (id, root_concept_id, prompt_id, model, policy_version, created_at)"
        " VALUES (:m, :r, 'map_prerequisites@v1', 'fixture', 'policy-1', now())",
        m=map_id,
        r=root,
    )
    for position, concept in enumerate([root, *held]):
        api.owner(
            "INSERT INTO base_map_nodes (base_map_id, concept_id, depth, position)"
            " VALUES (:m, :c, :d, :p)",
            m=map_id,
            c=concept,
            d=min(position, 1),
            p=position,
        )
    for concept in held:
        api.owner(
            "INSERT INTO edges (id, src_id, dst_id, type, created_at)"
            " VALUES (:id, :s, :d, 'prerequisite_of', now()) ON CONFLICT DO NOTHING",
            id=uuid4(),
            s=concept,
            d=root,
        )


def know(api: Api, user: User, concept_id: UUID) -> None:
    api.owner(
        "INSERT INTO knowledge_states (user_id, concept_id, mastery, applied,"
        " config_version, updated_seq, updated_at) VALUES (:u, :c, 900000, true, '1', 1, now())",
        u=user.id,
        c=concept_id,
    )


def personal_view(api: Api, user: User, topic_id: str) -> dict[UUID, dict[str, Any]]:
    """The `map.states` entry of each concept on a topic's streamed map, by concept id."""
    body, _ = sse(api, user, topic_id)
    (states,) = [e for e in events(body) if e["event"] == "map.states"]
    return {UUID(n["concept_id"]): n for n in states["data"]["nodes"]}


def topic_with(api: Api, user: User, held: list[UUID]) -> tuple[str, UUID]:
    name = unique("Topic")
    root = concept_row(api, name)
    stored_map(api, root, held)
    return new_topic(api, user, name)["topic_id"], root


def test_a_concept_known_under_one_topic_is_the_same_on_every_map(api: Api, user: User) -> None:
    shared, only_a, only_b = (concept_row(api, unique(n)) for n in ("Shared", "Only A", "Only B"))
    topic_a, _ = topic_with(api, user, [shared, only_a])
    topic_b, _ = topic_with(api, user, [shared, only_b])
    know(api, user, shared)

    view_a = personal_view(api, user, topic_a)
    view_b = personal_view(api, user, topic_b)
    for view, other in ((view_a, only_a), (view_b, only_b)):
        assert view[shared]["state"] == "learned" and view[shared]["visible"] is False
        assert view[other]["state"] == "unknown" and view[other]["visible"] is True


def test_a_concept_known_under_an_older_merged_id_still_counts(api: Api, user: User) -> None:
    old, other = concept_row(api, unique("Merged away")), concept_row(api, unique("Other"))
    survivor = concept_row(api, unique("Survivor"))
    know(api, user, old)  # stored before the merge
    api.owner(
        "INSERT INTO concept_aliases (old_id, new_id, alias_name, created_at)"
        " VALUES (:o, :n, :a, now())",
        o=old,
        n=survivor,
        a=unique("merged").lower(),
    )
    topic, _ = topic_with(api, user, [survivor, other])

    view = personal_view(api, user, topic)
    assert view[survivor]["state"] == "learned" and view[survivor]["visible"] is False
    assert view[other]["state"] == "unknown"
    # A map that still stores the old id shows the same state under it.
    topic_old, _ = topic_with(api, user, [old])
    assert personal_view(api, user, topic_old)[old]["state"] == "learned"


def test_a_clear_on_the_surviving_id_beats_an_old_known_row(api: Api, user: User) -> None:
    old, survivor = concept_row(api, unique("Old")), concept_row(api, unique("New"))
    know(api, user, old)
    api.owner(
        "INSERT INTO concept_aliases (old_id, new_id, alias_name, created_at)"
        " VALUES (:o, :n, :a, now())",
        o=old,
        n=survivor,
        a=unique("merged").lower(),
    )
    # A clear on the surviving id (a later "I don't know this") beats the older learned row.
    api.owner(
        "INSERT INTO knowledge_states (user_id, concept_id, mastery, applied, cleared,"
        " config_version, updated_seq, updated_at)"
        " VALUES (:u, :c, 900000, true, true, '1', 2, now())",
        u=user.id,
        c=survivor,
    )
    topic, _ = topic_with(api, user, [survivor])
    assert personal_view(api, user, topic)[survivor]["state"] == "unknown"


def test_the_list_has_every_topic_newest_first_with_counts(api: Api, user: User) -> None:
    shared, only_b = concept_row(api, unique("Shared")), concept_row(api, unique("Only B"))
    topic_a, root_a = topic_with(api, user, [shared])
    topic_b, root_b = topic_with(api, user, [shared, only_b])
    know(api, user, shared)
    know(api, user, root_a)

    response = api.client.get("/v1/topics", headers=user.headers())
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [i["topic_id"] for i in items] == [topic_b, topic_a]  # newest first
    assert items[0]["counts"] == {
        "learned": 1,
        "fading": 0,
        "learning": 0,
        "unknown": 2,
        "total": 3,
    }
    assert items[1]["counts"] == {
        "learned": 2,
        "fading": 0,
        "learning": 0,
        "unknown": 0,
        "total": 2,
    }
    assert all(i["map_ready"] for i in items)
    assert items[0]["concept_id"] == str(root_b)


def test_a_topic_without_a_stored_map_has_zero_counts(api: Api, user: User) -> None:
    topic = new_topic(api, user, unique("No map yet"))
    (item,) = api.client.get("/v1/topics", headers=user.headers()).json()["items"]
    assert item["topic_id"] == topic["topic_id"]
    assert item["map_ready"] is False
    assert item["counts"]["total"] == 0


def test_a_new_learner_has_no_topics_and_never_sees_another_learners(api: Api, user: User) -> None:
    other = Harness(api).user(confirm=True)
    topic_with(api, user, [concept_row(api, unique("Mine"))])
    assert api.client.get("/v1/topics", headers=other.headers()).json() == {"items": []}


def topic_row(api: Api, user: User, concept: UUID, *, age: int, status: str = "resolved") -> UUID:
    """A topic row written by hand, `age` seconds old, so order and duplicates are exact."""
    topic_id = uuid4()
    api.owner(
        "INSERT INTO user_topics (id, user_id, raw_text, concept_id, status, senses,"
        " policy_version, prompt_id, model, created_at) VALUES (:id, :u, 'typed', :c, :s,"
        " CASE WHEN :s = 'needs_sense' THEN '[]'::jsonb END, 'policy-1', 'p@v1', 'fixture',"
        " now() - make_interval(secs => :age))",
        id=topic_id,
        u=user.id,
        c=None if status == "needs_sense" else concept,
        s=status,
        age=age,
    )
    return topic_id


def listed(api: Api, user: User) -> list[dict[str, Any]]:
    response = api.client.get("/v1/topics", headers=user.headers())
    assert response.status_code == 200, response.text
    return response.json()["items"]  # type: ignore[no-any-return]


def test_a_concept_typed_twice_is_listed_once_with_the_newer_topic(api: Api, user: User) -> None:
    root = concept_row(api, unique("Twice"))
    stored_map(api, root, [])
    topic_row(api, user, root, age=100)
    newer = topic_row(api, user, root, age=10)
    assert [i["topic_id"] for i in listed(api, user)] == [str(newer)]


def test_two_topics_on_an_old_id_and_its_survivor_are_listed_once(api: Api, user: User) -> None:
    old, survivor = concept_row(api, unique("Old")), concept_row(api, unique("New"))
    api.owner(
        "INSERT INTO concept_aliases (old_id, new_id, alias_name, created_at)"
        " VALUES (:o, :n, :a, now())",
        o=old,
        n=survivor,
        a=unique("merged").lower(),
    )
    stored_map(api, survivor, [])
    topic_row(api, user, old, age=100)
    newer = topic_row(api, user, survivor, age=10)
    (item,) = listed(api, user)
    assert item["topic_id"] == str(newer) and item["concept_id"] == str(survivor)
    assert item["map_ready"] is True and item["counts"]["total"] == 1


def test_a_map_node_stored_under_a_merged_id_counts_once_as_its_survivor(
    api: Api, user: User
) -> None:
    old, survivor = concept_row(api, unique("Old")), concept_row(api, unique("New"))
    api.owner(
        "INSERT INTO concept_aliases (old_id, new_id, alias_name, created_at)"
        " VALUES (:o, :n, :a, now())",
        o=old,
        n=survivor,
        a=unique("merged").lower(),
    )
    topic, _ = topic_with(api, user, [old, survivor])
    know(api, user, old)
    (item,) = listed(api, user)
    assert item["topic_id"] == topic
    assert item["counts"] == {"learned": 1, "fading": 0, "learning": 0, "unknown": 1, "total": 2}


def test_a_topic_waiting_for_a_meaning_is_not_listed(api: Api, user: User) -> None:
    root = concept_row(api, unique("Ready"))
    stored_map(api, root, [])
    ready = topic_row(api, user, root, age=100)
    topic_row(api, user, root, age=1, status="needs_sense")
    assert [i["topic_id"] for i in listed(api, user)] == [str(ready)]


def test_the_list_holds_only_the_newest_topics_up_to_the_cap(
    api: Api, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("synapse.graph.topiclist.MAX_TOPICS", 2)
    ids = []
    for age in (300, 200, 100):
        root = concept_row(api, unique("Capped"))
        stored_map(api, root, [])
        ids.append(topic_row(api, user, root, age=age))
    assert [i["topic_id"] for i in listed(api, user)] == [str(ids[2]), str(ids[1])]


def test_a_two_step_merge_still_finds_what_was_known_on_the_first_id(api: Api, user: User) -> None:
    first, middle, last = (concept_row(api, unique(n)) for n in ("First", "Middle", "Last"))
    for old, new in ((first, middle), (middle, last)):
        api.owner(
            "INSERT INTO concept_aliases (old_id, new_id, alias_name, created_at)"
            " VALUES (:o, :n, :a, now())",
            o=old,
            n=new,
            a=unique("merged").lower(),
        )
    know(api, user, first)
    topic, _ = topic_with(api, user, [last])
    assert personal_view(api, user, topic)[last]["state"] == "learned"
