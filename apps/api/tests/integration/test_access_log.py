"""`GET /v1/audit/events` through HTTP on real Postgres: paging, ordering, isolation, no writes."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api

pytestmark = pytest.mark.integration

PAGE_PATH = "/v1/audit/events"
BASE = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def add_events(api: Api, user: User, count: int, *, start: datetime | None = None) -> list[str]:
    """`count` events for `user`, one minute apart, written as the table owner. Returns the ids."""
    ids: list[str] = []
    first = start or BASE
    for number in range(count):
        ident = str(uuid4())
        api.owner(
            "INSERT INTO audit_events (id, occurred_at, event_type, actor_user_id, actor_kind,"
            " result) VALUES (:id, :at, 'session_created', :u, 'user', 'success')",
            id=ident,
            at=first + timedelta(minutes=number),
            u=user.id,
        )
        ids.append(ident)
    return ids


def owned_ids(api: Api, user: User) -> list[str]:
    """The user's event ids as the database orders them: newest first, id as the tie-break."""
    rows = api.owner(
        "SELECT id FROM audit_events WHERE actor_user_id = :u ORDER BY occurred_at DESC, id DESC",
        u=user.id,
    )
    return [str(row.id) for row in rows]


def page(api: Api, user: User, **params: Any) -> Any:
    return api.client.get(PAGE_PATH, params=params, headers=user.headers())


def drain(api: Api, user: User, limit: int) -> tuple[list[str], list[str]]:
    """Every page in order: the ids seen, and each page's cursor."""
    seen: list[str] = []
    cursors: list[str] = []
    params: dict[str, Any] = {"limit": limit}
    while True:
        body = page(api, user, **params).json()
        seen += [item["id"] for item in body["items"]]
        if body["next_cursor"] is None:
            return seen, cursors
        cursors.append(body["next_cursor"])
        params = {"limit": limit, "cursor": body["next_cursor"]}


def test_a_user_with_no_entries_gets_an_empty_page(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    # Sign-up writes entries; clear this user's rows as the table owner to test an empty log.
    api.owner("DELETE FROM audit_events WHERE actor_user_id = :u", u=user.id)
    body = page(api, user).json()
    assert body == {"items": [], "next_cursor": None}


def test_pages_are_newest_first_with_no_gaps_or_duplicates(api: Api) -> None:
    harness = Harness(api)
    user, other = harness.user(confirm=True), harness.user(confirm=True)
    add_events(api, user, 7)
    # Two events at the same instant: the id breaks the tie, so no page repeats or skips one.
    add_events(api, user, 1, start=BASE + timedelta(minutes=6))
    add_events(api, other, 4)
    expected = owned_ids(api, user)
    assert len(expected) >= 8
    assert not set(expected) & set(owned_ids(api, other))

    seen, cursors = drain(api, user, limit=3)
    assert seen == expected
    assert len(seen) == len(set(seen))
    assert len(cursors) == (len(expected) - 1) // 3  # pages of 3: one cursor between pages

    everything = page(api, user, limit=50).json()
    assert [item["id"] for item in everything["items"]] == expected
    assert everything["next_cursor"] is None


def test_each_entry_holds_only_the_agreed_fields(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    (ident,) = add_events(api, user, 1)
    items = {item["id"]: item for item in page(api, user, limit=50).json()["items"]}
    item = items[ident]
    assert set(item) == {"id", "occurred_at", "event", "result"}
    assert item["event"] == "session_created"
    assert item["result"] == "success"


def test_another_users_cursor_shows_only_the_callers_own_entries(api: Api) -> None:
    harness = Harness(api)
    a, b = harness.user(confirm=True), harness.user(confirm=True)
    a_ids = set(add_events(api, a, 5))
    b_ids = set(add_events(api, b, 5))
    a_first = page(api, a, limit=2).json()["next_cursor"]
    assert a_first

    borrowed = page(api, b, limit=50, cursor=a_first)
    assert borrowed.status_code == 200
    seen = {item["id"] for item in borrowed.json()["items"]}
    assert seen <= b_ids
    assert not seen & a_ids


def test_a_cursor_that_is_not_one_is_a_validation_problem(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    response = page(api, user, cursor="nope")
    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"


@pytest.mark.parametrize("limit", [0, 51])
def test_a_limit_out_of_range_is_a_validation_problem(api: Api, limit: int) -> None:
    user = Harness(api).user(confirm=True)
    response = page(api, user, limit=limit)
    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"


def test_reading_the_log_writes_nothing(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    add_events(api, user, 3)
    before = api.owner("SELECT * FROM audit_events ORDER BY id")
    for _ in range(3):
        first = page(api, user, limit=2)
        assert first.status_code == 200
        cursor = first.json()["next_cursor"]
        assert page(api, user, limit=2, cursor=cursor).status_code == 200
    after = api.owner("SELECT * FROM audit_events ORDER BY id")
    assert [tuple(row) for row in after] == [tuple(row) for row in before]


def test_an_export_appears_in_the_log(api: Api, stack: Stack) -> None:
    """The export events come from the real export route; the log shows both, newest first."""
    from tests.integration.test_exports import Recorder, run_job

    api.client.app.state.celery = Recorder()  # type: ignore[attr-defined]
    user = Harness(api).user(confirm=True)
    started = api.client.post("/v1/exports", headers=user.headers())
    assert started.status_code == 202, started.text
    export_id = UUID(started.json()["id"])
    assert run_job(stack, export_id, datetime.now(UTC)).outcome == "done"
    ready = api.client.get(f"/v1/exports/{export_id}", headers=user.headers()).json()
    assert ready["status"] == "ready"
    link = api.client.get(
        f"/v1/exports/{export_id}/download", headers=user.headers(), follow_redirects=False
    )
    assert link.status_code == 302

    items = page(api, user).json()["items"]
    exports = [item for item in items if item["event"].startswith("export_")]
    assert [item["event"] for item in exports] == ["export_downloaded", "export_requested"]
    assert all(item["result"] == "success" for item in exports)
