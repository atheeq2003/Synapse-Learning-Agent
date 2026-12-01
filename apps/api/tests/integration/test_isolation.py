"""Two-user isolation: every route is classified, and user B never reaches user A's data."""

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi import FastAPI, Response
from pydantic import BaseModel
from sqlalchemy import text

from synapse.errors import NotFoundError
from synapse.http.app import create_app
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from tests.integration.conftest import Stack
from tests.integration.isolation import (
    REGISTRY,
    Harness,
    Key,
    Kind,
    NoUserData,
    Owned,
    OwnOnly,
    User,
    harness_client,
    served,
    stale,
    unregistered,
)
from tests.integration.test_identity import Api, _owner_rows

pytestmark = pytest.mark.integration

CREATE: Key = ("POST", "/v1/test/notes")
READ: Key = ("GET", "/v1/test/notes/{note_id}")
LEAKY_READ: Key = ("GET", "/v1/test/leaky/notes/{note_id}")
LEAKY_DELETE: Key = ("DELETE", "/v1/test/leaky/notes/{note_id}")
LEAKY_EMAILS: Key = ("GET", "/v1/test/leaky/emails")


class NoteBody(BaseModel):
    body: str


def note_routes(stack: Stack) -> Callable[[FastAPI], None]:
    """Routes on the test-only `test_notes` table: one done right, two that leak."""

    def extend(app: FastAPI) -> None:
        @app.post(CREATE[1], openapi_extra={**effects("write"), **csrf_header()})
        async def create_note(note: NoteBody, principal: CurrentSession) -> dict[str, int]:
            note_id = await principal.uow.session.scalar(
                text("INSERT INTO test_notes (user_id, body) VALUES (:user, :body) RETURNING id"),
                {"user": principal.user_id, "body": note.body},
            )
            return {"id": int(note_id)}

        @app.get(READ[1], openapi_extra=effects("read"))
        async def read_note(note_id: int, principal: CurrentSession) -> dict[str, Any]:
            # Row-level security hides other users' rows, so theirs look like missing ones.
            body = await principal.uow.session.scalar(
                text("SELECT body FROM test_notes WHERE id = :id"), {"id": note_id}
            )
            if body is None:
                raise NotFoundError
            return {"id": note_id, "body": body}

        @app.get(LEAKY_READ[1], openapi_extra=effects("read"))
        async def leaky_read(note_id: int, principal: CurrentSession) -> dict[str, Any]:
            # Wrong on purpose: reads as the table owner, so row-level security does not apply.
            rows = await _owner_rows(
                stack.migrate_url, "SELECT body FROM test_notes WHERE id = :id", {"id": note_id}
            )
            if not rows:
                raise NotFoundError
            return {"id": note_id, "body": rows[0].body}

        @app.delete(LEAKY_DELETE[1], openapi_extra={**effects("write"), **csrf_header()})
        async def leaky_delete(note_id: int, principal: CurrentSession) -> Response:
            # Wrong on purpose: deletes any user's note, then answers 404 as if it did nothing.
            await _owner_rows(
                stack.migrate_url, "DELETE FROM test_notes WHERE id = :id", {"id": note_id}
            )
            raise NotFoundError

        @app.get(LEAKY_EMAILS[1], openapi_extra=effects("read"))
        async def leaky_emails(principal: CurrentSession) -> list[str]:
            # Wrong on purpose: an "own data" route that answers with every account's address.
            rows = await _owner_rows(stack.migrate_url, "SELECT email FROM users", {})
            return [row.email for row in rows]

    return extend


def a_note(api: Api, a: User) -> dict[str, Any]:
    response = api.client.post("/v1/test/notes", json={"body": "A's note"}, headers=a.headers())
    assert response.status_code == 200, response.text
    return {"note_id": response.json()["id"]}


NOTE_REGISTRY = {
    **REGISTRY,
    CREATE: OwnOnly(200, body={"body": "B's note"}),
    READ: Owned(a_note),
    LEAKY_READ: Owned(a_note),
    LEAKY_DELETE: Owned(a_note),
    LEAKY_EMAILS: OwnOnly(200),
}


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def notes_api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack, note_routes(stack))


def test_every_route_is_in_the_registry(stack: Stack) -> None:
    app = create_app(stack.settings())
    missing, gone = unregistered(app), stale(app)
    assert not (missing or gone), (
        "tests/integration/isolation.py REGISTRY: add "
        + (", ".join(missing) or "nothing")
        + "; remove "
        + (", ".join(gone) or "nothing")
    )


def complete(app: FastAPI) -> dict[Key, Kind]:
    """A registry with every route of `app`, so the tests below do not depend on `REGISTRY`
    being complete: only `test_every_route_is_in_the_registry` fails when it is not."""
    return {key: NoUserData("placeholder") for key in served(app)}


def test_a_route_without_an_entry_is_named(stack: Stack) -> None:
    app = create_app(stack.settings())
    registry = complete(app)

    @app.get("/v1/test/unregistered", openapi_extra=effects("read"))
    async def unlisted() -> None: ...

    assert unregistered(app, registry) == ["GET /v1/test/unregistered"]


def test_an_entry_without_a_route_is_named(stack: Stack) -> None:
    app = create_app(stack.settings())
    registry = {**complete(app), ("GET", "/v1/gone"): Owned(a_note)}
    assert stale(app, registry) == ["GET /v1/gone"]


@pytest.mark.parametrize("key", sorted(REGISTRY), ids=" ".join)
def test_user_b_never_reaches_user_a(api: Api, key: Key) -> None:
    assert Harness(api).run(key) is None


def test_fixture_routes_are_all_registered(stack: Stack) -> None:
    app = create_app(stack.settings())
    registry = {**complete(app), **NOTE_REGISTRY}
    note_routes(stack)(app)
    assert unregistered(app, registry) == []
    test_keys = (CREATE, READ, LEAKY_READ, LEAKY_DELETE, LEAKY_EMAILS)
    notes = {key: NOTE_REGISTRY[key] for key in test_keys}
    assert stale(app, notes) == []


def test_a_correct_owned_route_passes(notes_api: Api) -> None:
    harness = Harness(notes_api, NOTE_REGISTRY)
    assert harness.run(READ) is None


def test_creating_as_b_leaves_a_alone(notes_api: Api) -> None:
    harness = Harness(notes_api, NOTE_REGISTRY)
    assert harness.run(CREATE) is None


def test_a_leaky_read_is_caught(notes_api: Api) -> None:
    harness = Harness(notes_api, NOTE_REGISTRY)
    assert harness.run(LEAKY_READ) == (
        "GET /v1/test/leaky/notes/{note_id}: B got 200 without a problem code for A's "
        "resource, not 404 not_found"
    )


def test_a_leaky_own_data_response_is_caught(notes_api: Api) -> None:
    harness = Harness(notes_api, NOTE_REGISTRY)
    assert harness.run(LEAKY_EMAILS) == (
        "GET /v1/test/leaky/emails: the response to B holds A's id or email"
    )


def test_a_wrong_status_is_caught(notes_api: Api) -> None:
    registry = {**NOTE_REGISTRY, CREATE: OwnOnly(201, body={"body": "B's note"})}
    assert (
        Harness(notes_api, registry).run(CREATE) == "POST /v1/test/notes: B got 200, expected 201"
    )


def test_a_factory_that_creates_nothing_is_caught(notes_api: Api) -> None:
    registry = {**NOTE_REGISTRY, READ: Owned(lambda api, a: {"note_id": 2**31 - 1})}
    assert Harness(notes_api, registry).run(READ) == (
        "GET /v1/test/notes/{note_id}: the factory created nothing for A"
    )


def test_a_route_that_hides_the_resource_from_its_owner_is_caught(notes_api: Api) -> None:
    def wrong_id(api: Api, a: User) -> dict[str, Any]:
        a_note(api, a)
        return {"note_id": 2**31 - 1}  # A's note exists, but this is not its id

    registry = {**NOTE_REGISTRY, READ: Owned(wrong_id)}
    assert Harness(notes_api, registry).run(READ) == (
        "GET /v1/test/notes/{note_id}: A got 404 for A's own resource"
    )


def test_a_leaky_write_is_caught(notes_api: Api) -> None:
    harness = Harness(notes_api, NOTE_REGISTRY)
    assert harness.run(LEAKY_DELETE) == (
        "DELETE /v1/test/leaky/notes/{note_id}: B's call changed A's data"
    )
