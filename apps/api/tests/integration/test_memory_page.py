"""The Memory page: rows, notes, deleting a note (alone or all on a concept), and the tutor no
longer using a deleted note."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest

from synapse.memory.core.listing import MAX_NOTES
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_probes_api import concept
from tests.integration.test_tutor_level import merge, prompt_for, topic_on
from tests.integration.topic_fakes import unique

pytestmark = pytest.mark.integration


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def note(
    api: Api,
    user: User,
    concept_id: UUID,
    text: str,
    *,
    minutes_ago: int = 0,
    kind: str = "misconception",
) -> UUID:
    """A memory note as extraction writes it (by the owner role)."""
    note_id = uuid4()
    api.owner(
        "INSERT INTO episodic_entries (id, user_id, kind, concept_id, payload, idempotency_key,"
        " created_at) VALUES (:id, :u, :kind, :c, CAST(:p AS jsonb), :k,"
        " now() - make_interval(mins => :ago))",
        id=note_id,
        u=user.id,
        kind=kind,
        c=concept_id,
        p=f'{{"text": "{text}"}}',
        k=f"test:{note_id}",
        ago=minutes_ago,
    )
    return note_id


def page(api: Api, user: User, **params: Any) -> Any:
    return api.client.get("/v1/memory", params=params, headers=user.headers())


def notes(api: Api, user: User, concept_id: UUID) -> Any:
    return api.client.get(f"/v1/memory/concepts/{concept_id}/notes", headers=user.headers())


def delete(api: Api, user: User, note_id: UUID) -> Any:
    return api.client.delete(f"/v1/memory/notes/{note_id}", headers=user.headers())


def delete_all(api: Api, user: User, concept_id: UUID) -> Any:
    return api.client.delete(f"/v1/memory/concepts/{concept_id}/notes", headers=user.headers())


def evidence(api: Api, user: User) -> list[Any]:
    return api.owner(
        "SELECT kind, passed, concept_id, idempotency_key FROM evidence_events"
        " WHERE user_id = :u ORDER BY seq",
        u=user.id,
    )


def dont_know(api: Api, user: User, concept_id: UUID) -> None:
    response = api.client.post(
        f"/v1/concepts/{concept_id}/dont-know",
        json={"idempotency_key": uuid4().hex},
        headers=user.headers(),
    )
    assert response.status_code == 200, response.text


def name_of(api: Api, concept_id: UUID) -> str:
    return str(api.owner("SELECT name FROM concepts WHERE id = :c", c=concept_id)[0].name)


def test_rows_list_my_concepts_newest_activity_first_with_topics_state_and_notes(
    api: Api,
) -> None:
    user = Harness(api).user(confirm=True)
    root = concept(api, unique("Root"))
    older, newer, reported = (concept(api, unique(n)) for n in ("Older", "Newer", "Reported"))
    topic_on(api, user, root, [older, newer], "{}")
    note(api, user, older, "older note", minutes_ago=30)
    note(api, user, newer, "first", minutes_ago=20)
    note(api, user, newer, "second", minutes_ago=10, kind="analogy_worked")
    dont_know(api, user, reported)  # evidence only, now

    response = page(api, user)
    assert response.status_code == 200, response.text
    body = response.json()
    assert [i["concept_id"] for i in body["items"]] == [str(reported), str(newer), str(older)]
    assert body["next_cursor"] is None
    rows = {i["concept_id"]: i for i in body["items"]}
    assert rows[str(newer)]["notes"] == 2 and rows[str(older)]["notes"] == 1
    assert rows[str(reported)]["notes"] == 0 and rows[str(reported)]["state"] == "unknown"
    assert rows[str(newer)]["name"] == name_of(api, newer)
    assert [t["name"] for t in rows[str(older)]["topics"]] == [name_of(api, root)]
    assert rows[str(reported)]["topics"] == []


def test_search_and_pages(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    tag = uuid4().hex[:6]
    made = [concept(api, f"Vector {tag} {n}") for n in range(3)]
    other = concept(api, unique("Unrelated"))
    for minutes, concept_id in enumerate([*made, other]):
        note(api, user, concept_id, "n", minutes_ago=minutes + 1)

    found = page(api, user, q=f"  VECTOR {tag.upper()} ").json()
    assert [i["concept_id"] for i in found["items"]] == [str(c) for c in made]

    first = page(api, user, limit=2).json()
    assert len(first["items"]) == 2 and first["next_cursor"]
    second = page(api, user, limit=2, cursor=first["next_cursor"]).json()
    assert second["next_cursor"] is None
    seen = [i["concept_id"] for i in first["items"] + second["items"]]
    assert seen == [str(c) for c in [*made, other]]

    bad = page(api, user, cursor="not-a-cursor")
    assert bad.status_code == 422 and bad.json()["code"] == "invalid_cursor"


def test_a_new_learner_has_an_empty_memory(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    assert page(api, user).json() == {"items": [], "next_cursor": None}


def test_deleting_a_note_hides_it_records_one_memory_edit_and_changes_no_state(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    target = concept(api, unique("Target"))
    keep = note(api, user, target, "keep me", minutes_ago=5)
    gone = note(api, user, target, "delete me", minutes_ago=1)
    assert [n["id"] for n in notes(api, user, target).json()["items"]] == [str(gone), str(keep)]
    states_before = api.owner("SELECT * FROM knowledge_states WHERE user_id = :u", u=user.id)

    assert delete(api, user, gone).status_code == 204
    listed = notes(api, user, target).json()["items"]
    assert [(n["id"], n["text"], n["kind"]) for n in listed] == [
        (str(keep), "keep me", "misconception")
    ]
    assert [(e.kind, e.passed, e.concept_id) for e in evidence(api, user)] == [
        ("memory_edit", False, target)
    ]
    assert (
        api.owner("SELECT * FROM knowledge_states WHERE user_id = :u", u=user.id) == states_before
    )

    # A second delete is harmless: nothing new is written.
    assert delete(api, user, gone).status_code == 204
    assert len(evidence(api, user)) == 1
    markers = api.owner(
        "SELECT count(*) AS n FROM episodic_entries WHERE user_id = :u AND kind = 'deleted'",
        u=user.id,
    )
    assert markers[0].n == 1
    # The note's row is still there: the table is append-only for the app.
    assert api.owner("SELECT 1 FROM episodic_entries WHERE id = :id", id=gone)


def test_the_tutor_stops_using_a_deleted_note(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    target = concept(api, unique("Target"))
    gone = note(api, user, target, "MIXES-UP-SLOPE-AND-AREA")
    note(api, user, target, "LEARNED-IT-IN-CLASS", kind="learned_where")
    before = prompt_for(api, user, target)
    assert '<data name="memory">' in before
    assert "MIXES-UP-SLOPE-AND-AREA" in before and "LEARNED-IT-IN-CLASS" in before

    assert delete(api, user, gone).status_code == 204
    after = prompt_for(api, user, target)
    assert "MIXES-UP-SLOPE-AND-AREA" not in after
    assert "LEARNED-IT-IN-CLASS" in after


def test_the_tutor_never_sees_another_learners_notes(api: Api) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    target = concept(api, unique("Target"))
    note(api, a, target, "A-ONLY-NOTE")
    prompt = prompt_for(api, b, target)
    assert "A-ONLY-NOTE" not in prompt
    assert "No notes about this learner on this concept yet." in prompt


def test_another_learners_note_is_not_found_and_nothing_is_written(api: Api) -> None:
    a, b = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    target = concept(api, unique("Target"))
    theirs = note(api, a, target, "A-PRIVATE")
    response = delete(api, b, theirs)
    assert response.status_code == 404 and response.json()["code"] == "not_found"
    assert evidence(api, a) == [] and evidence(api, b) == []
    assert notes(api, b, target).json() == {"items": []}
    assert delete_all(api, b, target).json() == {"deleted": 0}
    assert [n["id"] for n in notes(api, a, target).json()["items"]] == [str(theirs)]
    assert "A-PRIVATE" not in page(api, b).text


def test_a_rating_is_not_a_note_and_cannot_be_deleted_here(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    target = concept(api, unique("Target"))
    rating = note(api, user, target, "x", kind="rating")
    assert delete(api, user, rating).status_code == 404
    assert page(api, user).json()["items"] == []


def test_deleting_all_notes_on_a_concept_is_one_audited_edit(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    target, other = concept(api, unique("Target")), concept(api, unique("Other"))
    for text in ("one", "two"):
        note(api, user, target, text)
    stays = note(api, user, other, "other concept")

    response = delete_all(api, user, target)
    assert response.status_code == 200 and response.json() == {"deleted": 2}
    assert notes(api, user, target).json()["items"] == []
    assert [n["id"] for n in notes(api, user, other).json()["items"]] == [str(stays)]
    assert [e.kind for e in evidence(api, user)] == ["memory_edit", "memory_edit"]
    audit = api.owner(
        "SELECT actor_user_id, actor_kind, result FROM audit_events"
        " WHERE event_type = 'memory_bulk_edit' AND actor_user_id = :u",
        u=user.id,
    )
    assert [(r.actor_kind, r.result) for r in audit] == [("user", "success")]

    # The concept stays in memory (its edits are evidence), and a repeat deletes nothing.
    again = delete_all(api, user, target)
    assert again.status_code == 200 and again.json() == {"deleted": 0}
    assert len(evidence(api, user)) == 2
    assert (
        api.owner(
            "SELECT count(*) AS n FROM audit_events"
            " WHERE event_type = 'memory_bulk_edit' AND actor_user_id = :u",
            u=user.id,
        )[0].n
        == 1
    )


def test_a_concept_without_my_notes_has_an_empty_list_and_nothing_to_delete(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    stranger = concept(api, unique("Stranger"))
    assert notes(api, user, stranger).json() == {"items": []}
    response = delete_all(api, user, stranger)
    assert response.status_code == 200 and response.json() == {"deleted": 0}
    assert evidence(api, user) == []
    assert not api.owner(
        "SELECT 1 FROM audit_events WHERE event_type = 'memory_bulk_edit' AND actor_user_id = :u",
        u=user.id,
    )


def test_i_dont_know_this_from_a_row_uses_the_map_route_and_the_row_reloads(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    target = concept(api, unique("Target"))
    api.owner(
        "INSERT INTO knowledge_states (user_id, concept_id, mastery, applied,"
        " config_version, updated_seq, updated_at) VALUES (:u, :c, 900000, true, '0', 1, now())",
        u=user.id,
        c=target,
    )
    note(api, user, target, "x")
    assert page(api, user).json()["items"][0]["state"] == "learned"
    dont_know(api, user, target)
    assert page(api, user).json()["items"][0]["state"] == "unknown"


def test_writes_need_the_csrf_header(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    target = concept(api, unique("Target"))
    mine = note(api, user, target, "x")
    headers = {k: v for k, v in user.headers().items() if k.lower() != "x-synapse-csrf"}
    response = api.client.delete(f"/v1/memory/notes/{mine}", headers=headers)
    assert response.status_code == 403
    response = api.client.delete(f"/v1/memory/concepts/{target}/notes", headers=headers)
    assert response.status_code == 403
    assert [n["id"] for n in notes(api, user, target).json()["items"]] == [str(mine)]


def test_deleting_all_notes_reaches_past_one_page_of_notes(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    target = concept(api, unique("Target"))
    for index in range(MAX_NOTES + 3):
        note(api, user, target, f"note {index}", minutes_ago=index)

    response = delete_all(api, user, target)
    assert response.status_code == 200 and response.json() == {"deleted": MAX_NOTES + 3}
    assert notes(api, user, target).json()["items"] == []
    assert page(api, user).json()["items"][0]["notes"] == 0


def test_notes_under_a_merged_concept_belong_to_the_survivor(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    old, new = concept(api, unique("Old")), concept(api, unique("New"))
    older = note(api, user, old, "stored under the old id", minutes_ago=5)
    newer = note(api, user, new, "stored under the new id")
    merge(api, old, new)

    rows = page(api, user).json()["items"]
    assert [(r["concept_id"], r["notes"]) for r in rows] == [(str(new), 2)]
    listed = notes(api, user, new).json()["items"]
    assert [n["id"] for n in listed] == [str(newer), str(older)]
    assert delete_all(api, user, new).json() == {"deleted": 2}
    assert notes(api, user, old).json()["items"] == []
