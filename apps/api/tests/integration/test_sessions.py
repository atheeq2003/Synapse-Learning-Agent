"""Sign-in, sign-out, `/v1/me` and session cookies through HTTP, on real Postgres."""

import asyncio
import hashlib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from synapse.http.session import COOKIE_MAX_AGE, CSRF_COOKIE, CSRF_HEADER, SESSION_COOKIE
from synapse.identity import passwords
from synapse.identity.tokens import csrf_value
from synapse.platform.db import Database
from synapse.platform.email import FakeMailer
from tests.integration.conftest import Stack
from tests.integration.test_identity import (
    EMAIL_SETTINGS,
    NEW_PASSWORD,
    PASSWORD,
    Api,
    _owner_rows,
    build,
    unique_email,
)
from tests.telemetry import LogCapture

pytestmark = pytest.mark.integration

# Secure cookies are sent back only over HTTPS.
BASE_URL = "https://testserver"
UNAUTHENTICATED = "not_authenticated"


def client_for(stack: Stack, **overrides: str) -> Iterator[Api]:
    app = build(stack, **{**EMAIL_SETTINGS, **overrides})
    with TestClient(app, base_url=BASE_URL) as client:
        mailer = FakeMailer()
        app.state.mailer = mailer
        yield Api(client, mailer, app.state.settings, stack)


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from client_for(stack)


def signed_up(api: Api, *, confirm: bool = True) -> str:
    email = unique_email()
    api.sign_up(email)
    if confirm:
        response = api.post("confirm-email", {"token": api.last_token("/confirm")})
        assert response.status_code == 204
    return email


def sign_in(api: Api, email: str, password: str = PASSWORD, **headers: str) -> Any:
    response = api.client.post(
        "/v1/auth/sign-in", json={"email": email, "password": password}, headers=headers
    )
    api.client.cookies.clear()  # every later call names its cookie explicitly
    return response


def session_of(response: Any) -> str:
    token = response.cookies.get(SESSION_COOKIE)
    assert token
    return str(token)


def me(api: Api, token: str) -> Any:
    return api.client.get("/v1/me", headers={"Cookie": f"{SESSION_COOKIE}={token}"})


def sign_out(api: Api, token: str, csrf: str | None = None) -> Any:
    headers = {"Cookie": f"{SESSION_COOKIE}={token}"}
    if csrf is not None:
        headers[CSRF_HEADER] = csrf
    return api.client.post("/v1/auth/sign-out", headers=headers)


def session_rows(api: Api, email: str) -> list[Any]:
    return api.owner(
        "SELECT s.* FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE u.email = :email ORDER BY s.created_at, s.id",
        email=email,
    )


def set_cookies(response: Any) -> dict[str, str]:
    """Each `Set-Cookie` header by cookie name."""
    return {line.split("=", 1)[0]: line for line in response.headers.get_list("set-cookie")}


def assert_unauthenticated(response: Any) -> None:
    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == UNAUTHENTICATED


def test_matrix_sign_in_sets_both_cookies_and_stores_a_hash(api: Api) -> None:
    email = signed_up(api)
    response = sign_in(api, email, **{"User-Agent": "Canary/1.0 " + "x" * 400})
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"id", "email", "email_confirmed", "created_at", "is_demo"}
    assert body["email"] == email
    assert body["email_confirmed"] is True
    token = session_of(response)
    assert response.cookies.get(CSRF_COOKIE) == csrf_value(token)
    (row,) = session_rows(api, email)
    assert str(row.user_id) == body["id"]
    assert bytes(row.token_hash) == hashlib.sha256(token.encode()).digest()
    assert row.revoked_at is None
    assert row.user_agent == ("Canary/1.0 " + "x" * 400)[:256]


def test_cookie_attributes(api: Api) -> None:
    response = sign_in(api, signed_up(api))
    cookies = set_cookies(response)
    assert set(cookies) == {SESSION_COOKIE, CSRF_COOKIE}
    for name, line in cookies.items():
        attributes = {part.strip().lower() for part in line.split(";")[1:]}
        assert "secure" in attributes
        assert "samesite=lax" in attributes
        assert "path=/" in attributes
        assert f"max-age={COOKIE_MAX_AGE}" in attributes
        assert not any(part.startswith("domain=") for part in attributes)  # host-only
        assert ("httponly" in attributes) is (name == SESSION_COOKIE)
    assert COOKIE_MAX_AGE == 400 * 24 * 3600


def test_cookie_domain_and_plain_http_settings_reach_set_cookie(stack: Stack) -> None:
    for api in client_for(stack, cookie_domain="synapse.test", cookie_secure="false"):
        response = sign_in(api, signed_up(api))
        assert response.status_code == 200
        for line in set_cookies(response).values():
            attributes = {part.strip().lower() for part in line.split(";")[1:]}
            assert "domain=synapse.test" in attributes
            assert "secure" not in attributes
        # The jar drops cookies for another domain, so read the token from the header.
        token = set_cookies(response)[SESSION_COOKIE].split(";")[0].split("=", 1)[1]
        signed_out = sign_out(api, token, csrf_value(token))
        assert signed_out.status_code == 204
        cleared = set_cookies(signed_out)
        assert set(cleared) == {SESSION_COOKIE, CSRF_COOKIE}
        for line in cleared.values():
            attributes = {part.strip().lower() for part in line.split(";")[1:]}
            assert "domain=synapse.test" in attributes
            assert "max-age=0" in attributes
            assert "secure" not in attributes


def test_matrix_me_answers_each_user_with_their_own_profile(api: Api) -> None:
    email_a, email_b = signed_up(api), signed_up(api)
    token_a = session_of(sign_in(api, email_a))
    token_b = session_of(sign_in(api, email_b))
    a, b = me(api, token_a), me(api, token_b)
    assert (a.status_code, b.status_code) == (200, 200)
    assert a.json()["email"] == email_a
    assert b.json()["email"] == email_b
    assert a.json()["id"] != b.json()["id"]


def test_matrix_wrong_password_and_unknown_email_look_the_same(api: Api) -> None:
    email = signed_up(api)
    wrong = sign_in(api, email, "not the right password")
    unknown = sign_in(api, unique_email())
    for response in (wrong, unknown):
        assert response.status_code == 401
        assert response.headers["content-type"] == "application/problem+json"
        assert "set-cookie" not in response.headers
    bodies = [response.json() for response in (wrong, unknown)]
    for body in bodies:
        assert body.pop("request_id")
    assert bodies[0] == bodies[1]
    assert bodies[0]["code"] == "invalid_credentials"
    assert session_rows(api, email) == []


@pytest.mark.parametrize("cookie", [None, "garbage", "A" * 43, "x" * 5000])
def test_matrix_no_or_unknown_cookie_is_not_authenticated(api: Api, cookie: str | None) -> None:
    headers = {} if cookie is None else {"Cookie": f"{SESSION_COOKIE}={cookie}"}
    response = api.client.get("/v1/me", headers=headers)
    assert_unauthenticated(response)
    if cookie:
        assert cookie not in response.text


@pytest.mark.parametrize("csrf", [None, "", "wrong", "garbage-é"])
def test_matrix_sign_out_without_the_right_csrf_header_is_refused(
    api: Api, csrf: str | None
) -> None:
    email = signed_up(api)
    token = session_of(sign_in(api, email))
    headers = {b"cookie": f"{SESSION_COOKIE}={token}".encode()}
    if csrf is not None:
        headers[CSRF_HEADER.encode()] = csrf.encode("utf-8")
    response = api.client.post("/v1/auth/sign-out", headers=headers)
    assert response.status_code == 403
    assert response.json()["code"] == "csrf_failed"
    (row,) = session_rows(api, email)
    assert row.revoked_at is None
    assert me(api, token).status_code == 200


def test_csrf_value_of_another_session_is_refused(api: Api) -> None:
    token_a = session_of(sign_in(api, signed_up(api)))
    token_b = session_of(sign_in(api, signed_up(api)))
    assert sign_out(api, token_a, csrf_value(token_b)).status_code == 403
    assert me(api, token_a).status_code == 200


def test_matrix_sign_out_revokes_and_clears_the_cookies(api: Api) -> None:
    email = signed_up(api)
    token = session_of(sign_in(api, email))
    response = sign_out(api, token, csrf_value(token))
    assert response.status_code == 204
    assert response.content == b""
    cookies = set_cookies(response)
    assert set(cookies) == {SESSION_COOKIE, CSRF_COOKIE}
    for line in cookies.values():
        attributes = {part.strip().lower() for part in line.split(";")[1:]}
        assert "max-age=0" in attributes
        assert "path=/" in attributes
    (row,) = session_rows(api, email)
    assert row.revoked_at is not None
    assert_unauthenticated(me(api, token))
    assert_unauthenticated(sign_out(api, token, csrf_value(token)))


def test_sign_out_without_a_session_is_not_authenticated(api: Api) -> None:
    assert_unauthenticated(api.client.post("/v1/auth/sign-out"))


def test_sign_out_ends_only_that_session(api: Api) -> None:
    email = signed_up(api)
    first = session_of(sign_in(api, email))
    second = session_of(sign_in(api, email))
    assert sign_out(api, first, csrf_value(first)).status_code == 204
    assert_unauthenticated(me(api, first))
    assert me(api, second).status_code == 200


def test_matrix_idle_session_is_revoked(api: Api) -> None:
    email = signed_up(api)
    token = session_of(sign_in(api, email))
    (row,) = session_rows(api, email)
    api.owner(
        "UPDATE sessions SET last_seen_at = now() - interval '30 days 1 second' WHERE id = :id",
        id=row.id,
    )
    logs = LogCapture(api.settings)
    assert_unauthenticated(me(api, token))
    (row,) = session_rows(api, email)
    assert row.revoked_at is not None
    (revoked,) = logs.events("session_revoked")
    assert revoked["reason"] == "idle"
    assert revoked["user_ref"]
    assert_unauthenticated(me(api, token))


def test_matrix_session_used_within_thirty_days_is_kept_and_touched(api: Api) -> None:
    email = signed_up(api)
    token = session_of(sign_in(api, email))
    (row,) = session_rows(api, email)
    api.owner(
        "UPDATE sessions SET last_seen_at = now() - interval '29 days' WHERE id = :id", id=row.id
    )
    assert me(api, token).status_code == 200
    (row,) = session_rows(api, email)
    assert row.revoked_at is None
    assert datetime.now(UTC) - row.last_seen_at < timedelta(minutes=1)


def test_recent_session_is_not_touched_on_every_request(api: Api) -> None:
    email = signed_up(api)
    token = session_of(sign_in(api, email))
    (before,) = session_rows(api, email)
    assert me(api, token).status_code == 200
    (after,) = session_rows(api, email)
    assert after.last_seen_at == before.last_seen_at


def test_matrix_password_reset_revokes_every_session(api: Api) -> None:
    email = signed_up(api)
    tokens = [session_of(sign_in(api, email)) for _ in range(2)]
    assert all(me(api, token).status_code == 200 for token in tokens)
    logs = LogCapture(api.settings)
    api.post("password-reset", {"email": email})
    body = {"token": api.last_token("/reset-password"), "new_password": NEW_PASSWORD}
    assert api.post("password-reset/confirm", body).status_code == 204
    for token in tokens:
        assert_unauthenticated(me(api, token))
    assert all(row.revoked_at is not None for row in session_rows(api, email))
    (revoked,) = logs.events("session_revoked")
    assert revoked["reason"] == "password_reset"
    assert revoked["count"] == 2
    assert revoked["user_ref"]
    assert sign_in(api, email).status_code == 401
    assert sign_in(api, email, NEW_PASSWORD).status_code == 200


def test_matrix_unconfirmed_account_may_sign_in(api: Api) -> None:
    assert api.settings.flags().require_email_confirmation is True
    response = sign_in(api, signed_up(api, confirm=False))
    assert response.status_code == 200
    assert response.json()["email_confirmed"] is False
    assert me(api, session_of(response)).json()["email_confirmed"] is False


def test_sign_in_email_is_trimmed_and_lower_cased(api: Api) -> None:
    email = signed_up(api)
    assert sign_in(api, f"  {email.upper()} ").status_code == 200


def test_unknown_email_sign_in_runs_one_password_verify(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real_verify = passwords.verify_password

    async def counting_verify(password_hash: str, password: str) -> bool:
        calls.append(password_hash)
        return await real_verify(password_hash, password)

    monkeypatch.setattr(passwords, "verify_password", counting_verify)
    response = sign_in(api, unique_email())
    assert response.status_code == 401
    assert response.json()["code"] == "invalid_credentials"
    assert calls == [passwords.DUMMY_HASH]


@pytest.mark.parametrize(
    "body",
    [
        {"email": "ada@example.com"},
        {"email": "canary", "password": PASSWORD},
        {"email": "ada@example.com", "password": ""},
        {"email": "ada@example.com", "password": "canary" + "x" * 123},
    ],
)
def test_bad_sign_in_body_is_validation_failed(api: Api, body: dict[str, str]) -> None:
    response = api.client.post("/v1/auth/sign-in", json=body)
    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"
    assert "canary" not in response.text
    assert "xxxx" not in response.text


def test_db_holds_no_plain_session_token(api: Api) -> None:
    email = signed_up(api)
    token = session_of(sign_in(api, email))
    for row in session_rows(api, email):
        for value in row:
            as_bytes = value if isinstance(value, bytes) else str(value).encode()
            assert token.encode() not in as_bytes
            assert csrf_value(token).encode() not in as_bytes


def test_logs_carry_user_ref_and_never_the_email_or_token(api: Api) -> None:
    email = signed_up(api)
    logs = LogCapture(api.settings)
    sign_in(api, email, "not the right password")
    sign_in(api, unique_email())
    response = sign_in(api, email, **{"User-Agent": "CanaryAgent/9"})
    token = session_of(response)
    me(api, token)
    sign_out(api, token, csrf_value(token))
    known_failure, unknown_failure = logs.events("sign_in_failed")
    (created,) = logs.events("session_created")
    (revoked,) = logs.events("session_revoked")
    assert revoked["reason"] == "sign_out"
    assert unknown_failure["user_ref"] is None
    refs = {known_failure["user_ref"], created["user_ref"], revoked["user_ref"]}
    assert len(refs) == 1
    assert len(refs.pop()) == 64
    user_id = response.json()["id"]
    for secret in (email, email.split("@")[0], token, csrf_value(token), user_id, "CanaryAgent"):
        assert secret not in logs.text


@pytest.mark.anyio
async def test_users_see_only_their_own_sessions(api: Api, stack: Stack) -> None:
    email_a, email_b = signed_up(api), signed_up(api)
    a = UUID(sign_in(api, email_a).json()["id"])
    b = UUID(sign_in(api, email_b).json()["id"])
    database = Database(stack.app_url)
    try:
        for user, other in ((a, b), (b, a)):
            async with database.user_tx(user) as uow:
                owners = {
                    row.user_id
                    for row in await uow.session.execute(text("SELECT user_id FROM sessions"))
                }
                assert owners == {user}
                changed = await uow.session.execute(
                    text("UPDATE sessions SET revoked_at = now() WHERE user_id = :id"),
                    {"id": other},
                )
                assert getattr(changed, "rowcount", None) == 0
    finally:
        await database.dispose()


def test_app_role_cannot_delete_sessions_and_lookup_is_not_public(stack: Stack) -> None:
    async def check() -> None:
        database = Database(stack.app_url)
        try:
            async with database.engine.connect() as connection:
                allowed = await connection.scalar(
                    text("SELECT has_table_privilege('sessions', 'DELETE')")
                )
                assert allowed is False
                for column, expected in (
                    ("token_hash", False),
                    ("user_id", False),
                    ("last_seen_at", True),
                    ("revoked_at", True),
                ):
                    may_update = await connection.scalar(
                        text("SELECT has_column_privilege('sessions', :column, 'UPDATE')"),
                        {"column": column},
                    )
                    assert may_update is expected, column
        finally:
            await database.dispose()

    asyncio.run(check())
    (row,) = asyncio.run(
        _owner_rows(
            stack.migrate_url,
            "SELECT p.prosecdef, pg_get_userbyid(p.proowner) AS owner, "
            "has_function_privilege('public', p.oid, 'EXECUTE') AS public_exec, "
            "has_function_privilege('synapse_app', p.oid, 'EXECUTE') AS app_exec, "
            "p.proconfig FROM pg_proc p WHERE p.proname = 'auth_session_user_id'",
            {},
        )
    )
    assert row.prosecdef is True
    assert row.owner == "synapse_migrate"
    assert row.public_exec is False
    assert row.app_exec is True
    assert row.proconfig == ["search_path=pg_catalog, public"]
