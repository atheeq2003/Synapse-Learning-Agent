"""`GET /v1/sessions` and `DELETE /v1/sessions/{id}` through HTTP, on real Postgres."""

from collections.abc import Iterator
from typing import Any

import pytest

from synapse.http.session import CSRF_COOKIE, CSRF_HEADER, SESSION_COOKIE
from synapse.identity.tokens import csrf_value
from tests.integration.conftest import Stack
from tests.integration.test_identity import Api
from tests.integration.test_sessions import (
    assert_unauthenticated,
    client_for,
    me,
    session_of,
    session_rows,
    sign_in,
    signed_up,
)

pytestmark = pytest.mark.integration

CHROME = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from client_for(stack)


def headers(token: str) -> dict[str, str]:
    csrf = csrf_value(token)
    return {"Cookie": f"{SESSION_COOKIE}={token}; {CSRF_COOKIE}={csrf}", CSRF_HEADER: csrf}


def listing(api: Api, token: str, **params: Any) -> Any:
    return api.client.get("/v1/sessions", params=params, headers=headers(token))


def revoke(api: Api, token: str, session_id: str) -> Any:
    return api.client.delete(f"/v1/sessions/{session_id}", headers=headers(token))


def three_sessions(api: Api) -> tuple[str, list[str]]:
    """An email with three sessions; their tokens, oldest first."""
    email = signed_up(api)
    tokens = [session_of(sign_in(api, email, **{"User-Agent": CHROME})) for _ in range(3)]
    return email, tokens


def ids_of(response: Any) -> list[str]:
    return [item["id"] for item in response.json()["items"]]


def audit_count(api: Api, email: str) -> int:
    (row,) = api.owner(
        "SELECT count(*) AS n FROM audit_events e JOIN users u ON u.id = e.actor_user_id "
        "WHERE u.email = :email AND e.event_type = 'session_revoked'",
        email=email,
    )
    return int(row.n)


def test_matrix_list_is_newest_first_and_marks_this_device(api: Api) -> None:
    email, tokens = three_sessions(api)
    response = listing(api, tokens[0])
    assert response.status_code == 200
    body = response.json()
    stored = session_rows(api, email)  # oldest first
    assert ids_of(response) == [str(row.id) for row in reversed(stored)]
    assert body["next_cursor"] is None
    assert [item["current"] for item in body["items"]] == [False, False, True]
    first = body["items"][0]
    assert set(first) == {"id", "device", "country", "created_at", "last_seen_at", "current"}
    assert first["device"] == "Chrome on Windows"
    assert first["country"] is None
    assert CHROME not in response.text  # the raw user agent is never returned


def test_matrix_pages_by_cursor(api: Api) -> None:
    _, tokens = three_sessions(api)
    everything = ids_of(listing(api, tokens[2]))
    first = listing(api, tokens[2], limit=2)
    assert ids_of(first) == everything[:2]
    cursor = first.json()["next_cursor"]
    assert cursor
    second = listing(api, tokens[2], limit=2, cursor=cursor)
    assert ids_of(second) == everything[2:]
    assert second.json()["next_cursor"] is None
    exact = listing(api, tokens[2], limit=3)
    assert exact.json()["next_cursor"] is None


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 51}, {"cursor": "nope"}])
def test_bad_paging_is_a_validation_problem(api: Api, params: dict[str, Any]) -> None:
    _, tokens = three_sessions(api)
    response = listing(api, tokens[0], **params)
    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"


def test_matrix_revoking_another_session_ends_it_and_is_audited(api: Api) -> None:
    email, tokens = three_sessions(api)
    target = ids_of(listing(api, tokens[2]))[2]  # the oldest
    before = audit_count(api, email)
    assert revoke(api, tokens[2], target).status_code == 204
    assert_unauthenticated(me(api, tokens[0]))
    assert me(api, tokens[1]).status_code == 200
    assert target not in ids_of(listing(api, tokens[2]))
    assert audit_count(api, email) == before + 1
    assert revoke(api, tokens[2], target).status_code == 404  # already revoked


def test_matrix_the_current_session_cannot_be_revoked_from_its_own_row(api: Api) -> None:
    email, tokens = three_sessions(api)
    current = next(i["id"] for i in listing(api, tokens[1]).json()["items"] if i["current"])
    before = audit_count(api, email)
    response = revoke(api, tokens[1], current)
    assert response.status_code == 409
    assert response.json()["code"] == "session_is_current"
    assert me(api, tokens[1]).status_code == 200
    assert audit_count(api, email) == before


def test_an_unknown_id_is_not_found(api: Api) -> None:
    _, tokens = three_sessions(api)
    response = revoke(api, tokens[0], "018f0000-0000-7000-8000-000000000000")
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_another_users_session_is_not_found_and_stays_working(api: Api) -> None:
    _, mine = three_sessions(api)
    _, theirs = three_sessions(api)
    their_id = ids_of(listing(api, theirs[0]))[0]
    assert their_id not in ids_of(listing(api, mine[0]))
    assert revoke(api, mine[0], their_id).status_code == 404
    assert me(api, theirs[0]).status_code == 200


def test_an_idle_session_is_not_listed(api: Api) -> None:
    email, tokens = three_sessions(api)
    oldest = str(session_rows(api, email)[0].id)
    api.owner(
        "UPDATE sessions SET last_seen_at = now() - interval '31 days' WHERE id = :id", id=oldest
    )
    assert oldest not in ids_of(listing(api, tokens[2]))
    assert revoke(api, tokens[2], oldest).status_code == 404


def test_revoking_needs_the_csrf_header_and_a_session(api: Api) -> None:
    _, tokens = three_sessions(api)
    target = ids_of(listing(api, tokens[2]))[0]
    no_csrf = api.client.delete(
        f"/v1/sessions/{target}", headers={"Cookie": f"{SESSION_COOKIE}={tokens[2]}"}
    )
    assert no_csrf.status_code == 403
    assert no_csrf.json()["code"] == "csrf_failed"
    assert_unauthenticated(api.client.get("/v1/sessions"))
    assert_unauthenticated(api.client.delete(f"/v1/sessions/{target}"))


def test_country_comes_from_the_proxy_header_when_one_is_trusted(stack: Stack) -> None:
    settings = {"trusted_proxy_hops": "1", "country_header": "CF-IPCountry"}
    for api in client_for(stack, **settings):
        email = signed_up(api)
        via_proxy = {"X-Forwarded-For": "203.0.113.9"}
        sign_in(api, email, **via_proxy, **{"CF-IPCountry": "de"})
        sign_in(api, email, **via_proxy, **{"CF-IPCountry": "XX"})
        sign_in(api, email, **via_proxy, **{"CF-IPCountry": "Germany"})
        token = session_of(sign_in(api, email, **via_proxy))
        countries = [i["country"] for i in listing(api, token).json()["items"]]
        assert countries == [None, None, None, "DE"]
        assert "203.0.113.9" not in str(session_rows(api, email))  # no raw IP kept


def test_the_country_header_is_ignored_without_a_trusted_proxy(stack: Stack) -> None:
    for api in client_for(stack, country_header="CF-IPCountry"):  # no proxy hops
        email = signed_up(api)
        token = session_of(sign_in(api, email, **{"CF-IPCountry": "DE"}))
        assert listing(api, token).json()["items"][0]["country"] is None
