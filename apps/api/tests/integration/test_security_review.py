"""Checks from the security review of sign-in, sessions and streams, through HTTP on real Postgres
and Redis. The cases the review fixed have their own regression tests in the module each fix
belongs to; these hold the checks that needed no change."""

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from synapse.http.session import SESSION_COOKIE
from synapse.identity import service as identity
from synapse.platform.db import Database
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import PASSWORD, Api

pytestmark = pytest.mark.integration


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded"])
def test_a_sign_in_that_is_not_json_is_refused_and_sets_no_session(
    api: Api, content_type: str
) -> None:
    # A cross-site page can make a browser send a form or text post, but cannot send JSON to this
    # origin (no CORS). Such a post must not sign anyone in.
    user = Harness(api).user(confirm=True)
    body = json.dumps({"email": user.email, "password": PASSWORD})
    response = api.client.post(
        "/v1/auth/sign-in", content=body, headers={"content-type": content_type}
    )
    assert response.status_code in (400, 415, 422), response.text
    assert SESSION_COOKIE not in response.cookies
    api.client.cookies.clear()


def session_id_of(api: Api, user: User) -> UUID:
    (row,) = api.owner(
        "SELECT id FROM sessions WHERE user_id = :u"
        " AND token_hash = sha256(convert_to(:t, 'UTF8'))",
        u=user.id,
        t=user.token,
    )
    found: UUID = row.id
    return found


def working(stack: Stack, user: User, session_id: UUID) -> bool:
    async def check() -> bool:
        database = Database(stack.app_url)
        try:
            async with database.user_tx(user.id) as uow:
                return await identity.session_working(
                    uow, session_id=session_id, now=datetime.now(UTC)
                )
        finally:
            await database.dispose()

    return asyncio.run(check())


def test_a_session_stops_working_when_it_is_signed_out(api: Api, stack: Stack) -> None:
    # A stream asks this between reads: true while the session works, false once it is revoked.
    user = Harness(api).user(confirm=True)
    session_id = session_id_of(api, user)
    assert working(stack, user, session_id) is True
    response: Any = api.client.post("/v1/auth/sign-out", headers=user.headers())
    assert response.status_code == 204
    assert working(stack, user, session_id) is False
