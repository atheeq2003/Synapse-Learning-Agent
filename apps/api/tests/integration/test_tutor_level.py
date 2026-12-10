"""The tutor's prompt carries the caller's level: calibration, the state of each direct
prerequisite and the open misconceptions on them, and nothing of another user or concept."""

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest

from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_probes_api import concept
from tests.integration.test_tutor_api import Tutor, events, open_thread, send, use
from tests.integration.topic_fakes import unique

pytestmark = pytest.mark.integration

A_ANSWER = "A-SECRET-ANSWER-WORDS slope is the sum"
B_ANSWER = "B-SECRET-ANSWER-WORDS derivatives are areas"


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def edge(api: Api, prerequisite: UUID, dependent: UUID) -> None:
    api.owner(
        "INSERT INTO edges (id, src_id, dst_id, type, created_at)"
        " VALUES (:id, :s, :d, 'prerequisite_of', now())",
        id=uuid4(),
        s=prerequisite,
        d=dependent,
    )


def topic_on(api: Api, user: User, root: UUID, held: list[UUID], answers: str) -> None:
    """A resolved, calibrated topic of the user whose stored base map holds `held`."""
    map_id = uuid4()
    api.owner(
        "INSERT INTO base_maps (id, root_concept_id, prompt_id, model, policy_version, created_at)"
        " VALUES (:m, :r, 'map_prerequisites@v1', 'fixture', 'policy-1', now())",
        m=map_id,
        r=root,
    )
    for position, node in enumerate([root, *held]):
        api.owner(
            "INSERT INTO base_map_nodes (base_map_id, concept_id, depth, position)"
            " VALUES (:m, :c, :d, :p)",
            m=map_id,
            c=node,
            d=min(position, 1),
            p=position,
        )
    api.owner(
        "INSERT INTO user_topics (id, user_id, raw_text, concept_id, status, policy_version,"
        " prompt_id, model, created_at, calibration, shown_depth)"
        " VALUES (:id, :u, :raw, :c, 'resolved', 'policy-1', 'topic_normalise@v1', 'fixture',"
        " now(), CAST(:cal AS jsonb), 2)",
        id=uuid4(),
        u=user.id,
        raw=f"TOPIC-TEXT-{user.id.hex[:8]}",
        c=root,
        cal=answers,
    )


def know(api: Api, user: User, concept_id: UUID) -> None:
    api.owner(
        "INSERT INTO knowledge_states (user_id, concept_id, mastery, applied,"
        " config_version, updated_seq, updated_at) VALUES (:u, :c, 900000, true, '1', 1, now())",
        u=user.id,
        c=concept_id,
    )


def set_flag(api: Api, user: User, concept_id: UUID, key_point: str, *, status: str) -> None:
    """One misconception flag row, as `learning` writes it (the key point is the misconception)."""
    api.owner(
        "INSERT INTO misconception_flags (user_id, concept_id, key_point_id, status, updated_seq,"
        " updated_at) VALUES (:u, :c, :k, :s, 1, now())"
        " ON CONFLICT (user_id, concept_id, key_point_id) DO UPDATE SET status = :s",
        u=user.id,
        c=concept_id,
        k=key_point,
        s=status,
    )


def open_flag(api: Api, user: User, concept_id: UUID, key_point: str) -> None:
    set_flag(api, user, concept_id, key_point, status="open")


def merge(api: Api, old: UUID, new: UUID) -> None:
    """`old` was merged into `new` after the data around it was stored."""
    api.owner(
        "INSERT INTO concept_aliases (old_id, new_id, alias_name, created_at)"
        " VALUES (:o, :n, :a, now())",
        o=old,
        n=new,
        a=unique("merged").lower(),
    )


def prompt_for(api: Api, user: User, concept_id: UUID) -> str:
    adapter = Tutor()
    use(api, adapter)
    thread = open_thread(api, user, concept_id)
    response = send(api, user, thread["id"], content="Explain it simply")
    assert response.status_code == 200 and events(response)[-1][0] == "msg.done"
    return adapter.requests[-1].messages[0].content


def test_the_prompt_holds_my_level_and_none_of_another_users(api: Api) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    target = concept(api, unique("Derivative"))
    known_p = concept(api, unique("Limits"))
    unknown_p = concept(api, unique("Slope"))
    deep = concept(api, unique("Deep prerequisite"))
    other = concept(api, unique("Unrelated concept"))
    edge(api, known_p, target)
    edge(api, unknown_p, target)
    edge(api, deep, known_p)  # a prerequisite of a prerequisite is not a direct one
    edge(api, other, concept(api, unique("Elsewhere")))
    names = {
        c: api.owner("SELECT name FROM concepts WHERE id = :c", c=c)[0].name
        for c in (known_p, unknown_p, deep, other)
    }
    topic_on(api, a, target, [known_p, unknown_p], '{"goal": "work", "background": "new"}')
    topic_on(
        api, b, target, [known_p, unknown_p], '{"goal": "mastery", "background": "experienced"}'
    )
    know(api, a, known_p)
    know(api, b, unknown_p)
    open_flag(api, a, unknown_p, "a_adds_slopes")
    open_flag(api, b, known_p, "b_confuses_area")

    mine = prompt_for(api, a, target)
    assert '<data name="level">' in mine
    assert f"- {names[known_p]}: known" in mine
    assert f"- {names[unknown_p]}: unknown; open misconceptions: a_adds_slopes" in mine
    assert "goal=work, background=new" in mine
    for text in (
        "mastery",
        "experienced",
        "b_confuses_area",
        B_ANSWER,
        A_ANSWER,  # ids only: not even my own answer words
        f"TOPIC-TEXT-{b.id.hex[:8]}",
        f"TOPIC-TEXT-{a.id.hex[:8]}",
        names[deep],
        names[other],
        str(a.id),
        str(b.id),
    ):
        assert text not in mine

    theirs = prompt_for(api, b, target)
    assert f"- {names[known_p]}: unknown; open misconceptions: b_confuses_area" in theirs
    assert f"- {names[unknown_p]}: known" in theirs
    assert "goal=mastery, background=experienced" in theirs
    for text in ("a_adds_slopes", A_ANSWER, B_ANSWER, "goal=work"):
        assert text not in theirs


def test_without_prerequisites_or_calibration_the_tutor_still_answers(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    alone = concept(api, unique("Standalone"))
    prompt = prompt_for(api, user, alone)
    assert "The learner has not told us their goal, background or depth." in prompt
    assert "This concept has no prerequisites." in prompt


def test_a_skipped_calibration_counts_as_none(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    target, prerequisite = concept(api, unique("Target")), concept(api, unique("Pre"))
    edge(api, prerequisite, target)
    topic_on(api, user, target, [prerequisite], "{}")
    prompt = prompt_for(api, user, target)
    assert "The learner has not told us" in prompt
    assert ": unknown" in prompt


def test_a_closed_misconception_is_not_in_the_prompt(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    target, prerequisite = concept(api, unique("Target")), concept(api, unique("Pre"))
    edge(api, prerequisite, target)
    open_flag(api, user, prerequisite, "old_mistake")
    set_flag(api, user, prerequisite, "old_mistake", status="closed")
    assert "old_mistake" not in prompt_for(api, user, target)


def test_an_open_flag_on_another_key_point_is_still_in_the_prompt(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    target, prerequisite = concept(api, unique("Target")), concept(api, unique("Pre"))
    edge(api, prerequisite, target)
    open_flag(api, user, prerequisite, "old_mistake")
    set_flag(api, user, prerequisite, "another_point", status="closed")
    assert "old_mistake" in prompt_for(api, user, target)


def test_a_thread_on_a_merged_concept_still_gets_its_prerequisites(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    old, survivor = concept(api, unique("Old name")), concept(api, unique("Survivor"))
    prerequisite = concept(api, unique("Pre"))
    edge(api, prerequisite, survivor)
    adapter = Tutor()
    use(api, adapter)
    thread = open_thread(api, user, old)  # stored on the id the learner clicked
    merge(api, old, survivor)  # merged afterwards
    name = api.owner("SELECT name FROM concepts WHERE id = :c", c=prerequisite)[0].name
    response = send(api, user, thread["id"], content="Explain it simply")
    assert response.status_code == 200 and events(response)[-1][0] == "msg.done"
    prompt = adapter.requests[-1].messages[0].content
    assert f"- {name}: unknown" in prompt
    assert "This concept has no prerequisites." not in prompt


def test_calibration_follows_a_merged_concept(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    root, held, survivor = (concept(api, unique(n)) for n in ("Root", "Held", "Survivor"))
    topic_on(api, user, root, [held], '{"goal": "mastery", "background": "new"}')
    merge(api, held, survivor)  # the stored map node is the old id
    assert "goal=mastery, background=new" in prompt_for(api, user, survivor)


def test_two_prerequisites_merged_into_one_are_listed_once(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    target = concept(api, unique("Target"))
    first, second = concept(api, unique("First")), concept(api, unique("Second"))
    edge(api, first, target)
    edge(api, second, target)
    merge(api, second, first)  # both edges now point at one concept
    know(api, user, first)
    name = api.owner("SELECT name FROM concepts WHERE id = :c", c=first)[0].name
    prompt = prompt_for(api, user, target)
    assert prompt.count(f"- {name}:") == 1
    assert f"- {name}: known" in prompt
