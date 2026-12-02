"""Sign-up, email confirmation and password reset through HTTP, on real Postgres."""

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote
from uuid import UUID

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.http.app import create_app
from synapse.http.effects import effects
from synapse.identity import service
from synapse.identity.errors import EmailNotConfirmedError, TokenUsedError
from synapse.identity.mail import Links
from synapse.identity.passwords import verify_password
from synapse.platform.db import Database
from synapse.platform.email import EmailMessage, EmailSendError, FakeMailer
from synapse.platform.ids import new_id
from synapse.platform.settings import Settings
from synapse.platform.telemetry import configure_telemetry
from tests.integration.conftest import Stack
from tests.telemetry import LogCapture

pytestmark = pytest.mark.integration

WEB = "https://app.synapse.test"
PASSWORD = "correct horse battery"
NEW_PASSWORD = "another long passphrase"
OTHER_PASSWORD = "a different password"
EMAIL_SETTINGS = {
    "feature_email": "true",
    "web_base_url": WEB,
    "resend_api_key": "re_integration_test_key",
    "email_from": "Synapse <no-reply@synapse.test>",
}


def unique_email() -> str:
    return f"learner-{new_id().hex[-12:]}@example.com"


@dataclass
class Api:
    client: TestClient
    mailer: FakeMailer
    settings: Settings
    stack: Stack

    def post(self, path: str, body: dict[str, Any]) -> Any:
        return self.client.post(f"/v1/auth/{path}", json=body)

    def sign_up(self, email: str, password: str = PASSWORD) -> None:
        response = self.post("sign-up", {"email": email, "password": password})
        assert response.status_code == 202, response.text
        assert response.content == b""

    def last_token(self, path: str) -> str:
        """The token in the newest message's link to `path`."""
        match = re.search(rf"{re.escape(WEB + path)}\?token=(\S+)", self.mailer.messages[-1].text)
        assert match is not None
        return unquote(match[1])

    def owner(self, sql: str, **params: Any) -> list[Any]:
        """Rows read as the table owner (migrate role), which row-level security skips."""
        return asyncio.run(_owner_rows(self.stack.migrate_url, sql, params))


async def _owner_rows(url: str, sql: str, params: dict[str, Any]) -> list[Any]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            result = await connection.execute(text(sql), params)
            return list(result.fetchall()) if result.returns_rows else []
    finally:
        await engine.dispose()


def build(stack: Stack, **overrides: str) -> FastAPI:
    app = create_app(stack.settings(**overrides))

    # Stands in for the routes that will need a confirmed address (such as starting a map).
    @app.post("/v1/test/needs-confirmed-email", openapi_extra=effects("write"))
    async def needs_confirmed(request: Request) -> dict[str, bool]:
        user_id = UUID(request.headers["X-Test-User"])
        async with request.app.state.database.user_tx(user_id) as uow:
            await service.require_confirmed_email(uow, flags=request.app.state.settings.flags())
        return {"ok": True}

    return app


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    app = build(stack, **EMAIL_SETTINGS)
    with TestClient(app) as client:
        mailer = FakeMailer()
        app.state.mailer = mailer
        yield Api(client, mailer, app.state.settings, stack)


@pytest.fixture
def no_email_api(stack: Stack) -> Iterator[Api]:
    app = build(stack)  # self_host: the email flag is off
    with TestClient(app) as client:
        assert app.state.mailer is None
        mailer = FakeMailer()
        app.state.mailer = mailer  # would record anything sent anyway
        yield Api(client, mailer, app.state.settings, stack)


@pytest.fixture
def email_off_but_configured_api(stack: Stack) -> Iterator[Api]:
    """Email off, with the email settings left in place: the flag alone must stop all mail."""
    app = build(stack, **{**EMAIL_SETTINGS, "feature_email": "false"})
    with TestClient(app) as client:
        assert app.state.mailer is None
        mailer = FakeMailer()
        app.state.mailer = mailer  # would record anything sent anyway
        yield Api(client, mailer, app.state.settings, stack)


def user_row(api: Api, email: str) -> Any:
    (row,) = api.owner("SELECT * FROM users WHERE email = :email", email=email)
    return row


def token_rows(api: Api, user_id: UUID) -> list[Any]:
    return api.owner(
        "SELECT * FROM email_tokens WHERE user_id = :id ORDER BY created_at, id", id=user_id
    )


def needs_confirmed(api: Api, user_id: UUID) -> Any:
    return api.client.post("/v1/test/needs-confirmed-email", headers={"X-Test-User": str(user_id)})


def test_matrix_sign_up_stores_a_hash_and_mails_a_link(api: Api) -> None:
    email = unique_email()
    api.sign_up(email)
    user = user_row(api, email)
    assert user.id.version == 7
    assert user.password_hash.startswith("$argon2id$")
    assert PASSWORD not in user.password_hash
    assert user.email_confirmed_at is None
    (token,) = token_rows(api, user.id)
    assert token.purpose == "confirm_email"
    assert token.used_at is None
    assert timedelta(hours=23, minutes=59) < token.expires_at - token.created_at
    assert token.expires_at - token.created_at <= timedelta(hours=24)
    (message,) = api.mailer.messages
    assert message.to == email
    assert f"{WEB}/confirm?token=" in message.text
    plain = api.last_token("/confirm")
    assert bytes(token.token_hash) == hashlib.sha256(plain.encode()).digest()


def test_db_rows_hold_no_plain_token_or_password(api: Api) -> None:
    email = unique_email()
    api.sign_up(email)
    plain = api.last_token("/confirm")
    user = user_row(api, email)
    rows = [*api.owner("SELECT * FROM users WHERE id = :id", id=user.id), *token_rows(api, user.id)]
    for row in rows:
        for value in row:
            as_bytes = value if isinstance(value, bytes) else str(value).encode()
            assert plain.encode() not in as_bytes
            assert PASSWORD.encode() not in as_bytes


def test_email_is_trimmed_and_lower_cased(api: Api) -> None:
    email = unique_email()
    api.sign_up(f"  {email.upper()} ")
    assert user_row(api, email).email == email
    assert api.mailer.messages[-1].to == email


def test_matrix_sign_up_without_email_counts_as_confirmed(no_email_api: Api) -> None:
    api = no_email_api
    email = unique_email()
    api.sign_up(email)
    user = user_row(api, email)
    assert token_rows(api, user.id) == []
    assert api.mailer.messages == []
    assert user.email_confirmed_at is not None
    assert needs_confirmed(api, user.id).json() == {"ok": True}


def test_account_made_without_email_stays_confirmed_when_email_is_turned_on(
    no_email_api: Api, stack: Stack
) -> None:
    email = unique_email()
    no_email_api.sign_up(email)
    user_id = user_row(no_email_api, email).id
    with TestClient(build(stack, **EMAIL_SETTINGS)) as client:
        response = client.post(
            "/v1/test/needs-confirmed-email", headers={"X-Test-User": str(user_id)}
        )
    assert response.json() == {"ok": True}


def test_resend_and_reset_send_nothing_without_email(no_email_api: Api) -> None:
    api = no_email_api
    email = unique_email()
    api.sign_up(email)
    assert api.post("confirm-email/resend", {"email": email}).status_code == 202
    assert api.post("password-reset", {"email": email}).status_code == 202
    assert token_rows(api, user_row(api, email).id) == []
    assert api.mailer.messages == []


def test_email_flag_off_sends_nothing_even_with_email_settings(
    email_off_but_configured_api: Api,
) -> None:
    api = email_off_but_configured_api
    email = unique_email()
    api.sign_up(email)
    assert api.post("confirm-email/resend", {"email": email}).status_code == 202
    assert api.post("password-reset", {"email": email}).status_code == 202
    assert token_rows(api, user_row(api, email).id) == []
    assert api.mailer.messages == []


@pytest.mark.parametrize(
    "body",
    [
        {"email": "ada@example.com", "password": "short-canary"[:11]},
        {"email": "ada@example.com", "password": "x" * 129},
        {"email": "not-an-email-canary", "password": PASSWORD},
        {"email": "ada@example.com"},
    ],
)
def test_matrix_bad_sign_up_is_validation_failed_without_input(
    api: Api, body: dict[str, Any]
) -> None:
    response = api.post("sign-up", body)
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "validation_failed"
    assert "canary" not in response.text
    assert "xxxx" not in response.text
    assert api.mailer.messages == []


def test_matrix_confirm_then_reuse_is_token_used(api: Api) -> None:
    email = unique_email()
    api.sign_up(email)
    token = api.last_token("/confirm")
    user = user_row(api, email)
    assert needs_confirmed(api, user.id).status_code == 403
    assert api.post("confirm-email", {"token": token}).status_code == 204
    assert user_row(api, email).email_confirmed_at is not None
    assert needs_confirmed(api, user.id).json() == {"ok": True}
    again = api.post("confirm-email", {"token": token})
    assert again.status_code == 400
    assert again.json()["code"] == "token_used"
    assert token not in again.text


def test_matrix_expired_token(api: Api) -> None:
    email = unique_email()
    api.sign_up(email)
    token = api.last_token("/confirm")
    user = user_row(api, email)
    api.owner(
        "UPDATE email_tokens SET expires_at = now() - interval '1 second' WHERE user_id = :id",
        id=user.id,
    )
    response = api.post("confirm-email", {"token": token})
    assert response.status_code == 400
    assert response.json()["code"] == "token_expired"
    assert user_row(api, email).email_confirmed_at is None


@pytest.mark.parametrize("token", ["garbage", "x" * 43, "A" * 256])
def test_matrix_garbage_token_is_invalid(api: Api, token: str) -> None:
    for path in ("confirm-email", "password-reset/confirm"):
        body = {"token": token, "new_password": NEW_PASSWORD}
        response = api.post(path, body)
        assert response.status_code == 400
        problem = response.json()
        assert problem["code"] == "token_invalid"
        assert problem["type"] == "urn:synapse:problem:token_invalid"
        assert token not in response.text


def test_token_for_another_purpose_is_invalid(api: Api) -> None:
    email = unique_email()
    api.sign_up(email)
    confirm = api.last_token("/confirm")
    api.post("password-reset", {"email": email})
    reset = api.last_token("/reset-password")
    wrong = api.post("password-reset/confirm", {"token": confirm, "new_password": NEW_PASSWORD})
    assert wrong.json()["code"] == "token_invalid"
    assert api.post("confirm-email", {"token": reset}).json()["code"] == "token_invalid"


def test_matrix_reset_changes_the_password_once(api: Api) -> None:
    email = unique_email()
    api.sign_up(email)
    assert api.post("password-reset", {"email": email}).status_code == 202
    (message,) = [m for m in api.mailer.messages if "/reset-password?token=" in m.text]
    assert message.to == email
    token = api.last_token("/reset-password")
    body = {"token": token, "new_password": NEW_PASSWORD}
    assert api.post("password-reset/confirm", body).status_code == 204
    stored = user_row(api, email).password_hash
    assert asyncio.run(verify_password(stored, PASSWORD)) is False
    assert asyncio.run(verify_password(stored, NEW_PASSWORD)) is True
    # The link proved control of the inbox, so the address counts as confirmed.
    assert user_row(api, email).email_confirmed_at is not None
    again = api.post("password-reset/confirm", body)
    assert again.status_code == 400
    assert again.json()["code"] == "token_used"


def test_reset_with_a_short_password_is_validation_failed(api: Api) -> None:
    response = api.post("password-reset/confirm", {"token": "t", "new_password": "short"})
    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"


def test_expired_reset_token_keeps_the_password(api: Api) -> None:
    email = unique_email()
    api.sign_up(email)
    api.post("password-reset", {"email": email})
    token = api.last_token("/reset-password")
    user = user_row(api, email)
    api.owner(
        "UPDATE email_tokens SET expires_at = now() WHERE user_id = :id "
        "AND purpose = 'reset_password'",
        id=user.id,
    )
    response = api.post("password-reset/confirm", {"token": token, "new_password": NEW_PASSWORD})
    assert response.json()["code"] == "token_expired"
    assert user_row(api, email).password_hash == user.password_hash


@pytest.mark.parametrize("path", ["sign-up", "password-reset", "confirm-email/resend"])
def test_address_with_a_nul_is_validation_failed(api: Api, path: str) -> None:
    response = api.post(path, {"email": "ada\x00canary@example.com", "password": PASSWORD})
    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"
    assert "canary" not in response.text


@pytest.mark.anyio
async def test_one_reset_token_used_at_once_changes_the_password_once(api: Api) -> None:
    email = unique_email()
    api.sign_up(email)
    api.post("password-reset", {"email": email})
    token = api.last_token("/reset-password")
    sql = "SELECT id, password_hash FROM users WHERE email = :email"
    ((user_id, _),) = await _owner_rows(api.stack.migrate_url, sql, {"email": email})
    database = Database(api.stack.app_url)
    started = asyncio.Event()
    waiting = 0

    async def reset(new_password: str) -> None:
        nonlocal waiting
        async with database.user_tx(user_id) as uow:
            # Both read the token as unused before either marks it used.
            await uow.session.execute(text("SELECT 1"))
            waiting += 1
            if waiting == 2:
                started.set()
            await started.wait()
            await service.reset_password(
                uow, token=token, new_password=new_password, now=datetime.now(UTC)
            )

    try:
        results = await asyncio.gather(
            reset(NEW_PASSWORD), reset(OTHER_PASSWORD), return_exceptions=True
        )
    finally:
        await database.dispose()
    failures = [result for result in results if isinstance(result, BaseException)]
    assert len(failures) == 1
    assert isinstance(failures[0], TokenUsedError)
    ((_, stored),) = await _owner_rows(api.stack.migrate_url, sql, {"email": email})
    matches = [await verify_password(stored, pw) for pw in (NEW_PASSWORD, OTHER_PASSWORD)]
    assert sorted(matches) == [False, True]


@pytest.mark.parametrize("path", ["password-reset", "confirm-email/resend"])
def test_matrix_unknown_email_gets_202_and_no_mail(api: Api, path: str) -> None:
    response = api.post(path, {"email": unique_email()})
    assert response.status_code == 202
    assert response.content == b""
    assert api.mailer.messages == []


def test_existing_email_gets_the_same_answer_and_a_notice(api: Api) -> None:
    email = unique_email()
    api.sign_up(email)
    user = user_row(api, email)
    api.sign_up(email.upper(), OTHER_PASSWORD)
    assert user_row(api, email).password_hash == user.password_hash
    assert len(token_rows(api, user.id)) == 1
    _, second = api.mailer.messages
    assert second.to == email
    assert "You already have an account. Sign in or reset your password." in second.text
    assert "token=" not in second.text


def test_resend_replaces_the_old_link(api: Api) -> None:
    email = unique_email()
    api.sign_up(email)
    old = api.last_token("/confirm")
    assert api.post("confirm-email/resend", {"email": email}).status_code == 202
    new = api.last_token("/confirm")
    assert new != old
    assert api.post("confirm-email", {"token": old}).json()["code"] == "token_used"
    assert api.post("confirm-email", {"token": new}).status_code == 204


def test_resend_after_confirming_sends_nothing(api: Api) -> None:
    email = unique_email()
    api.sign_up(email)
    api.post("confirm-email", {"token": api.last_token("/confirm")})
    sent = len(api.mailer.messages)
    assert api.post("confirm-email/resend", {"email": email}).status_code == 202
    assert len(api.mailer.messages) == sent


def test_new_reset_link_retires_the_older_one(api: Api) -> None:
    email = unique_email()
    api.sign_up(email)
    api.post("password-reset", {"email": email})
    old = api.last_token("/reset-password")
    api.post("password-reset", {"email": email})
    body = {"token": old, "new_password": NEW_PASSWORD}
    assert api.post("password-reset/confirm", body).json()["code"] == "token_used"


def test_matrix_unconfirmed_user_gets_email_not_confirmed(api: Api) -> None:
    email = unique_email()
    api.sign_up(email)
    response = needs_confirmed(api, user_row(api, email).id)
    assert response.status_code == 403
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "email_not_confirmed"


def test_confirmation_not_required_counts_as_confirmed(stack: Stack) -> None:
    app = build(stack, **EMAIL_SETTINGS, feature_require_email_confirmation="false")
    with TestClient(app) as client:
        app.state.mailer = FakeMailer()
        email = unique_email()
        client.post("/v1/auth/sign-up", json={"email": email, "password": PASSWORD})
        (row,) = asyncio.run(
            _owner_rows(stack.migrate_url, "SELECT id FROM users WHERE email = :e", {"e": email})
        )
        response = client.post(
            "/v1/test/needs-confirmed-email", headers={"X-Test-User": str(row.id)}
        )
    assert response.json() == {"ok": True}


def test_send_failure_keeps_the_answer(api: Api, stack: Stack) -> None:
    class Broken(FakeMailer):
        async def send(self, message: EmailMessage) -> None:
            raise EmailSendError("Resend did not accept the message (status 500).")

    api.client.app.state.mailer = Broken()  # type: ignore[attr-defined]
    logs = LogCapture(api.settings)
    email = unique_email()
    api.sign_up(email)
    assert user_row(api, email).id is not None  # committed before the send failed
    assert len(logs.events("email_send_failed")) == 1


def test_logs_carry_user_ref_and_never_the_email_or_token(api: Api) -> None:
    logs = LogCapture(api.settings)
    email = unique_email()
    api.sign_up(email)
    first = api.last_token("/confirm")
    api.post("confirm-email/resend", {"email": email})
    token = api.last_token("/confirm")
    api.post("confirm-email", {"token": token})
    api.sign_up(email, OTHER_PASSWORD)  # taken
    api.post("password-reset", {"email": email})
    reset = api.last_token("/reset-password")
    api.post("password-reset/confirm", {"token": reset, "new_password": NEW_PASSWORD})
    events = [
        "user_signed_up",
        "confirmation_resent",
        "email_confirmed",
        "password_reset_requested",
        "password_reset",
    ]
    refs = {line["user_ref"] for event in events for line in logs.events(event)}
    assert len(refs) == 1
    (ref,) = refs
    assert isinstance(ref, str)
    assert len(ref) == 64
    assert all(logs.events(event) for event in events)
    (taken,) = logs.events("sign_up_email_taken")
    assert taken["user_ref"] is None  # the id chosen for that request has no account
    user = user_row(api, email)
    secrets = (email, email.split("@")[0], first, token, reset, PASSWORD, NEW_PASSWORD)
    for secret in (*secrets, OTHER_PASSWORD, str(user.id)):
        assert secret not in logs.text


# Isolation: each account sees only its own rows, whatever the query asks for.

USER_A = new_id()
USER_B = new_id()


@pytest.fixture
async def two_users(stack: Stack) -> AsyncIterator[Database]:
    database = Database(stack.app_url)
    now = datetime.now(UTC)
    for user, digest in ((USER_A, b"a" * 32), (USER_B, b"b" * 32)):
        async with database.user_tx(user) as uow:
            await uow.session.execute(
                text(
                    "INSERT INTO users (id, email, password_hash) "
                    "VALUES (:id, :email, 'x') ON CONFLICT DO NOTHING"
                ),
                {"id": user, "email": f"{user.hex}@example.com"},
            )
            await uow.session.execute(
                text(
                    "INSERT INTO email_tokens (id, user_id, purpose, token_hash, expires_at) "
                    "VALUES (:id, :user, 'confirm_email', :digest, :expires) "
                    "ON CONFLICT DO NOTHING"
                ),
                {"id": new_id(), "user": user, "digest": digest, "expires": now},
            )
    try:
        yield database
    finally:
        await database.dispose()


async def visible(database: Database, user: UUID) -> tuple[set[UUID], set[UUID]]:
    async with database.user_tx(user) as uow:
        users = {row.id for row in await uow.session.execute(text("SELECT id FROM users"))}
        tokens = {
            row.user_id
            for row in await uow.session.execute(text("SELECT user_id FROM email_tokens"))
        }
    return users, tokens


@pytest.mark.anyio
async def test_users_see_only_their_own_rows(two_users: Database) -> None:
    assert await visible(two_users, USER_A) == ({USER_A}, {USER_A})
    assert await visible(two_users, USER_B) == ({USER_B}, {USER_B})
    async with two_users.user_tx(USER_A) as uow:
        # B's token, read by hash under A: not found, and B's row is not changed.
        found = await uow.session.scalar(
            text("SELECT count(*) FROM email_tokens WHERE token_hash = :d"), {"d": b"b" * 32}
        )
        assert found == 0
        changed = await uow.session.execute(
            text("UPDATE users SET email_confirmed_at = now() WHERE id = :id"), {"id": USER_B}
        )
        assert getattr(changed, "rowcount", None) == 0


@pytest.mark.anyio
async def test_user_cannot_write_rows_for_another(two_users: Database) -> None:
    with pytest.raises(DBAPIError, match="row-level security"):
        async with two_users.user_tx(USER_A) as uow:
            await uow.session.execute(
                text(
                    "INSERT INTO email_tokens (id, user_id, purpose, token_hash, expires_at) "
                    "VALUES (:id, :user, 'confirm_email', :digest, now())"
                ),
                {"id": new_id(), "user": USER_B, "digest": b"c" * 32},
            )


@pytest.mark.anyio
async def test_app_role_cannot_delete(two_users: Database) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with two_users.user_tx(USER_A) as uow:
            await uow.session.execute(text("DELETE FROM users WHERE id = :id"), {"id": USER_A})


@pytest.mark.anyio
async def test_unscoped_reads_see_nothing_but_lookups_find_ids(two_users: Database) -> None:
    async with two_users.engine.connect() as connection:
        assert await connection.scalar(text("SELECT count(*) FROM users")) == 0
        assert await connection.scalar(text("SELECT count(*) FROM email_tokens")) == 0
        bypass = await connection.scalar(
            text("SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
        assert bypass is False
    padded = f" {USER_A.hex.upper()}@EXAMPLE.COM"
    assert await service.find_user_by_email(two_users, padded) == USER_A
    assert await service.find_user_by_email(two_users, "nobody@example.com") is None
    by_token = await two_users.lookup(text("SELECT auth_user_id_by_token(:d)"), {"d": b"b" * 32})
    assert by_token == USER_B


@pytest.mark.anyio
async def test_require_confirmed_email_raises_for_unconfirmed(stack: Stack) -> None:
    settings = stack.settings(**EMAIL_SETTINGS)
    configure_telemetry(settings)  # the service logs; no app has set this up in this test
    database = Database(stack.app_url)
    user = new_id()
    try:
        async with database.user_tx(user) as uow:
            message = await service.sign_up(
                uow,
                email=unique_email(),
                password=PASSWORD,
                now=datetime.now(UTC),
                links=Links(WEB),
            )
            assert message is not None
        with pytest.raises(EmailNotConfirmedError):
            async with database.user_tx(user) as uow:
                await service.require_confirmed_email(uow, flags=settings.flags())
    finally:
        await database.dispose()


def test_lookup_functions_are_not_public(stack: Stack) -> None:
    rows = asyncio.run(
        _owner_rows(
            stack.migrate_url,
            "SELECT p.proname, p.prosecdef, pg_get_userbyid(p.proowner) AS owner, "
            "has_function_privilege('public', p.oid, 'EXECUTE') AS public_exec, "
            "p.proconfig FROM pg_proc p WHERE p.proname LIKE 'auth_user_id_by_%' "
            "ORDER BY p.proname",
            {},
        )
    )
    assert [row.proname for row in rows] == [
        "auth_user_id_by_email",
        "auth_user_id_by_oauth",
        "auth_user_id_by_token",
    ]
    for row in rows:
        assert row.prosecdef is True
        assert row.owner == "synapse_migrate"
        assert row.public_exec is False
        assert row.proconfig == ["search_path=pg_catalog, public"]
