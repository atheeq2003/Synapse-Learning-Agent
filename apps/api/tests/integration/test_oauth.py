"""Sign in with GitHub or Google through HTTP: a fake provider, real Postgres and Redis."""

import asyncio
import base64
import hashlib
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from synapse.http.session import CSRF_COOKIE, SESSION_COOKIE
from synapse.http.v1.oauth import STATE_COOKIE, STATE_COOKIE_PATH
from synapse.identity import passwords
from synapse.platform.db import Database
from synapse.platform.email import FakeMailer
from tests.integration import fake_oauth
from tests.integration.conftest import Stack
from tests.integration.fake_oauth import CLIENT_ID, FakeProvider
from tests.integration.test_identity import (
    EMAIL_SETTINGS,
    PASSWORD,
    WEB,
    Api,
    build,
    unique_email,
)
from tests.integration.test_sessions import me, session_rows, set_cookies, sign_in, signed_up
from tests.telemetry import LogCapture

pytestmark = pytest.mark.integration

BASE_URL = "https://testserver"


class Oauth(Api):
    """The API client plus the fake provider it talks to."""

    provider: FakeProvider


def make(stack: Stack, **overrides: str) -> Iterator[Oauth]:
    settings = {**EMAIL_SETTINGS, **fake_oauth.OAUTH_SETTINGS, **overrides}
    app = build(stack, **settings)
    with TestClient(app, base_url=BASE_URL) as client:
        mailer = FakeMailer()
        app.state.mailer = mailer
        api = Oauth(client, mailer, app.state.settings, stack)
        api.provider = fake_oauth.install(api)
        yield api


@pytest.fixture
def api(stack: Stack) -> Iterator[Oauth]:
    yield from make(stack)


def subject() -> str:
    return str(uuid4().int % 10**12)


def password_session(api: Api, email: str) -> tuple[str, str]:
    """Sign in with the password: the session token and the user's id."""
    response = api.client.post("/v1/auth/sign-in", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    token = str(response.cookies.get(SESSION_COOKIE))
    api.client.cookies.clear()  # every call names its cookies
    return token, str(response.json()["id"])


def users_with(api: Api, email: str) -> list[Any]:
    return api.owner("SELECT * FROM users WHERE email = :email", email=email)


def accounts_of(api: Api, email: str) -> list[Any]:
    return api.owner(
        "SELECT o.* FROM oauth_accounts o JOIN users u ON u.id = o.user_id WHERE u.email = :email",
        email=email,
    )


def count_rows(api: Api, table: str) -> int:
    (row,) = api.owner(f"SELECT count(*) AS n FROM {table}")  # noqa: S608
    return int(row.n)


def assert_problem(response: Any, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == code
    assert not response.headers.get_list("set-cookie") or all(
        not line.startswith((f"{SESSION_COOKIE}=", f"{CSRF_COOKIE}="))
        for line in response.headers.get_list("set-cookie")
    )


def assert_refused(response: Any, code: str) -> None:
    """A refused callback sends the browser to the sign-in screen with the code and no session."""
    assert response.status_code == 303, response.text
    assert response.headers["location"] == f"{WEB}/sign-in?error={code}"
    assert not response.content
    assert response.headers["cache-control"] == "no-store"
    cookies = response.headers.get_list("set-cookie")
    assert all(not line.startswith((f"{SESSION_COOKIE}=", f"{CSRF_COOKIE}=")) for line in cookies)
    cleared = [line for line in cookies if line.startswith(f"{STATE_COOKIE}=")]
    assert len(cleared) == 1, cookies
    assert "max-age=0" in cleared[0].lower()
    assert f"path={STATE_COOKIE_PATH}" in cleared[0].lower()


def github_signup(api: Oauth, email: str, *, verified: bool = True, sub: str | None = None) -> Any:
    code = api.provider.grant("github", sub or subject(), email, verified=verified)
    return fake_oauth.flow(api, "github", code)


# --- instance listing and providers that are off -------------------------------------------


def test_matrix_instance_lists_exactly_the_providers_that_are_on(stack: Stack) -> None:
    for overrides, expected in (
        ({}, ["github", "google"]),
        ({"google_client_id": "", "google_client_secret": ""}, ["github"]),
        (
            {
                "github_client_id": "",
                "github_client_secret": "",
                "google_client_id": "",
                "google_client_secret": "",
                "api_base_url": "",
            },
            [],
        ),
    ):
        for api in make(stack, **overrides):
            assert api.client.get("/v1/instance").json()["oauth_providers"] == expected


def test_matrix_a_provider_that_is_off_is_not_found(stack: Stack) -> None:
    for api in make(stack, google_client_id="", google_client_secret=""):
        for provider in ("google", "gitlab"):
            response = api.client.get(f"/v1/auth/oauth/{provider}/start", follow_redirects=False)
            assert_problem(response, 404, "not_found")
            response = api.client.get(
                f"/v1/auth/oauth/{provider}/callback",
                params={"code": "x", "state": "y"},
                follow_redirects=False,
            )
            assert_problem(response, 404, "not_found")


# --- start: the authorization URL, PKCE and the state cookie ------------------------------------


@pytest.mark.parametrize(
    ("provider", "host", "scope"),
    [
        ("github", "github.com", "read:user user:email"),
        ("google", "accounts.google.com", "openid email"),
    ],
)
def test_start_redirects_to_the_provider_with_pkce_and_state(
    api: Oauth, provider: str, host: str, scope: str
) -> None:
    response = fake_oauth.begin(api, provider)
    assert response.status_code == 302
    location = urlsplit(response.headers["location"])
    query = {key: values[0] for key, values in parse_qs(location.query).items()}
    assert location.hostname == host
    assert query["client_id"] == CLIENT_ID
    assert query["response_type"] == "code"
    assert query["scope"] == scope
    assert query["redirect_uri"] == f"https://api.synapse.test/v1/auth/oauth/{provider}/callback"
    assert query["code_challenge_method"] == "S256"
    assert len(query["code_challenge"]) == 43
    assert len(query["state"]) >= 32
    cookie = set_cookies(response)[STATE_COOKIE].lower()
    assert f"{STATE_COOKIE}={query['state']}".lower() in cookie
    for attribute in ("httponly", "secure", "samesite=lax", "path=/v1/auth/oauth", "max-age=600"):
        assert attribute in cookie, attribute


def test_state_is_kept_in_redis_for_ten_minutes_under_its_hash(api: Oauth, stack: Stack) -> None:
    state = fake_oauth.state_of(fake_oauth.begin(api, "github"))
    key = "oauth:state:" + hashlib.sha256(state.encode()).hexdigest()
    with Redis.from_url(stack.redis_url) as redis:
        value, ttl = redis.get(key), redis.ttl(key)
    assert value is not None
    assert 0 < ttl <= 600
    assert state.encode() not in value  # the state itself is only in the cookie and the URL


# --- matrix: new accounts -----------------------------------------------------------------


def test_matrix_new_verified_account_is_created_confirmed_and_signed_in(api: Oauth) -> None:
    email = unique_email()
    sub = subject()
    response = github_signup(api, email, sub=sub)
    assert response.status_code == 303
    assert response.headers["location"] == WEB
    cookies = set_cookies(response)
    assert {SESSION_COOKIE, CSRF_COOKIE} <= set(cookies)
    assert "httponly" in cookies[SESSION_COOKIE].lower()
    assert STATE_COOKIE in cookies  # cleared
    (user,) = users_with(api, email)
    assert user.password_hash is None
    assert user.email_confirmed_at is not None
    (account,) = accounts_of(api, email)
    assert (account.provider, account.provider_subject) == ("github", sub)
    token = response.cookies.get(SESSION_COOKIE)
    assert token
    assert [row.revoked_at for row in session_rows(api, email)] == [None]
    me_response = me(api, str(token))
    assert me_response.status_code == 200
    assert me_response.json()["email"] == email
    assert me_response.json()["email_confirmed"] is True
    assert api.mailer.messages == []


def test_oauth_sessions_keep_the_country_a_trusted_proxy_sends(stack: Stack) -> None:
    for api in make(stack, trusted_proxy_hops="1", country_header="CF-IPCountry"):
        email = unique_email()
        sub = subject()
        via_proxy = {"X-Forwarded-For": "203.0.113.9", "CF-IPCountry": "DE"}
        for _ in range(2):  # the first call signs up, the second signs in
            code = api.provider.grant("github", sub, email)
            response = fake_oauth.flow(api, "github", code, headers=via_proxy)
            assert response.status_code == 303
        assert [row.country for row in session_rows(api, email)] == ["DE", "DE"]


def test_matrix_google_sign_up_works_too(api: Oauth) -> None:
    email = unique_email()
    sub = subject()
    response = fake_oauth.flow(api, "google", api.provider.grant("google", sub, email))
    assert response.status_code == 303
    (account,) = accounts_of(api, email)
    assert (account.provider, account.provider_subject) == ("google", sub)


def test_matrix_unverified_email_must_be_confirmed_like_a_password_sign_up(api: Oauth) -> None:
    email = unique_email()
    response = github_signup(api, email, verified=False)
    assert response.status_code == 303
    (user,) = users_with(api, email)
    assert user.email_confirmed_at is None
    token = response.cookies.get(SESSION_COOKIE)
    assert token
    assert me(api, str(token)).json()["email_confirmed"] is False
    (message,) = api.mailer.messages
    assert message.to == email
    confirmed = api.post("confirm-email", {"token": api.last_token("/confirm")})
    assert confirmed.status_code == 204
    assert users_with(api, email)[0].email_confirmed_at is not None


def test_unverified_email_is_confirmed_at_once_when_the_instance_sends_no_email(
    stack: Stack,
) -> None:
    for api in make(stack, feature_email="false"):
        email = unique_email()
        assert github_signup(api, email, verified=False).status_code == 303
        assert users_with(api, email)[0].email_confirmed_at is not None
        assert api.mailer.messages == []


def test_a_provider_only_account_cannot_sign_in_with_a_password(api: Oauth) -> None:
    email = unique_email()
    github_signup(api, email)
    wrong = sign_in(api, email, PASSWORD)
    unknown = sign_in(api, unique_email(), PASSWORD)
    assert wrong.status_code == 401
    assert wrong.json()["code"] == "invalid_credentials"
    assert wrong.json()["detail"] == unknown.json()["detail"]


def test_a_reset_unlinks_a_provider_account_made_on_an_unproven_address(api: Oauth) -> None:
    # The account is made from a provider address the provider does not vouch for. Its owner then
    # takes the address back by password reset; the provider account must not sign in again.
    email, subject_id = unique_email(), subject()
    github_signup(api, email, verified=False, sub=subject_id)
    (user,) = users_with(api, email)
    assert user.email_confirmed_at is None
    assert api.post("password-reset", {"email": email}).status_code == 202
    token = api.last_token("/reset-password")
    new = "a brand new passphrase"
    assert (
        api.post("password-reset/confirm", {"token": token, "new_password": new}).status_code == 204
    )
    assert accounts_of(api, email) == []
    assert sign_in(api, email, new).status_code == 200  # the owner still gets in
    assert_refused(github_signup(api, email, verified=True, sub=subject_id), "oauth_email_in_use")
    assert accounts_of(api, email) == []


def test_a_reset_keeps_the_provider_accounts_of_a_proven_address(api: Oauth) -> None:
    email, subject_id = unique_email(), subject()
    github_signup(api, email, verified=True, sub=subject_id)
    assert api.post("password-reset", {"email": email}).status_code == 202
    token = api.last_token("/reset-password")
    assert (
        api.post(
            "password-reset/confirm",
            {"token": token, "new_password": "a brand new passphrase"},
        ).status_code
        == 204
    )
    assert len(accounts_of(api, email)) == 1
    response = github_signup(api, email, verified=True, sub=subject_id)
    assert response.status_code == 303
    assert response.cookies.get(SESSION_COOKIE)


def test_a_provider_only_account_can_set_a_password_by_reset(api: Oauth) -> None:
    email = unique_email()
    github_signup(api, email)
    assert api.post("password-reset", {"email": email}).status_code == 202
    token = api.last_token("/reset-password")
    new = "a brand new passphrase"
    assert (
        api.post("password-reset/confirm", {"token": token, "new_password": new}).status_code == 204
    )
    assert sign_in(api, email, new).status_code == 200
    (user,) = users_with(api, email)
    assert asyncio.run(passwords.verify_password(user.password_hash, new))


# --- matrix: returning users --------------------------------------------------------------


def test_matrix_returning_user_signs_in_without_new_rows(api: Oauth) -> None:
    email = unique_email()
    sub = subject()
    first = github_signup(api, email, sub=sub)
    users, accounts = count_rows(api, "users"), count_rows(api, "oauth_accounts")
    second = github_signup(api, "changed-" + email, sub=sub)  # the address may change at GitHub
    assert second.status_code == 303, second.text
    assert (count_rows(api, "users"), count_rows(api, "oauth_accounts")) == (users, accounts)
    first_token, second_token = (
        first.cookies.get(SESSION_COOKIE),
        second.cookies.get(SESSION_COOKIE),
    )
    assert first_token and second_token and first_token != second_token
    assert me(api, str(second_token)).json()["email"] == email
    assert len(session_rows(api, email)) == 2


# --- matrix: an email that has an account -------------------------------------------------


@pytest.mark.parametrize("verified", [True, False])
def test_matrix_email_of_a_password_account_is_refused_not_linked(
    api: Oauth, verified: bool
) -> None:
    email = signed_up(api)
    accounts = count_rows(api, "oauth_accounts")
    response = github_signup(api, email, verified=verified)
    assert_refused(response, "oauth_email_in_use")
    assert count_rows(api, "oauth_accounts") == accounts
    assert accounts_of(api, email) == []
    assert len(users_with(api, email)) == 1
    assert session_rows(api, email) == []


def test_matrix_link_after_signing_in_with_the_existing_method(api: Oauth) -> None:
    email = signed_up(api)
    sub = subject()
    token, user_id = password_session(api, email)
    response = fake_oauth.flow(api, "github", api.provider.grant("github", sub, email), token=token)
    assert response.status_code == 303
    assert SESSION_COOKIE not in set_cookies(response)  # the session in use stays the one in use
    (account,) = accounts_of(api, email)
    assert account.provider_subject == sub
    assert str(account.user_id) == user_id
    # Now the provider signs that account in, with no session needed.
    again = fake_oauth.flow(api, "github", api.provider.grant("github", sub, email))
    assert again.status_code == 303
    assert me(api, str(again.cookies.get(SESSION_COOKIE))).json()["id"] == user_id
    assert len(users_with(api, email)) == 1


def test_linking_the_same_account_again_changes_nothing(api: Oauth) -> None:
    email = signed_up(api)
    token, _ = password_session(api, email)
    sub = subject()
    for _ in range(2):
        code = api.provider.grant("github", sub, email)
        assert fake_oauth.flow(api, "github", code, token=token).status_code == 303
    assert len(accounts_of(api, email)) == 1


def test_matrix_a_provider_account_linked_elsewhere_is_refused(api: Oauth) -> None:
    owner_email = unique_email()
    sub = subject()
    github_signup(api, owner_email, sub=sub)
    other = signed_up(api)
    token, _ = password_session(api, other)
    before = count_rows(api, "oauth_accounts")
    response = fake_oauth.flow(api, "github", api.provider.grant("github", sub, other), token=token)
    assert_refused(response, "oauth_account_in_use")
    assert accounts_of(api, other) == []
    assert count_rows(api, "oauth_accounts") == before


def test_a_second_account_of_the_same_provider_is_refused(api: Oauth) -> None:
    email = unique_email()
    first = github_signup(api, email)
    token = str(first.cookies.get(SESSION_COOKIE))
    api.client.cookies.clear()
    response = fake_oauth.flow(
        api, "github", api.provider.grant("github", subject(), email), token=token
    )
    assert_refused(response, "oauth_account_in_use")
    assert len(accounts_of(api, email)) == 1


def test_a_link_flow_ends_if_its_session_is_gone_at_the_callback(api: Oauth) -> None:
    email = signed_up(api)
    token, _ = password_session(api, email)
    start = fake_oauth.begin(api, "github", token=token)
    code = api.provider.grant("github", subject(), email)
    # The callback arrives without the session (signed out, another browser profile, ...).
    response = fake_oauth.finish(api, "github", code, state=fake_oauth.state_of(start))
    assert_refused(response, "oauth_failed")
    assert accounts_of(api, email) == []


def test_a_link_flow_cannot_be_finished_by_another_user(api: Oauth) -> None:
    email = signed_up(api)
    other = signed_up(api)
    tokens = [password_session(api, address)[0] for address in (email, other)]
    start = fake_oauth.begin(api, "github", token=tokens[0])
    code = api.provider.grant("github", subject(), email)
    response = fake_oauth.finish(
        api, "github", code, state=fake_oauth.state_of(start), token=tokens[1]
    )
    assert_refused(response, "oauth_failed")
    assert accounts_of(api, email) == accounts_of(api, other) == []


def test_a_dead_session_on_start_means_a_plain_sign_in(api: Oauth) -> None:
    email = unique_email()
    start = fake_oauth.begin(api, "github", token="not-a-session")  # noqa: S106
    code = api.provider.grant("github", subject(), email)
    response = fake_oauth.finish(api, "github", code, state=fake_oauth.state_of(start))
    assert response.status_code == 303
    assert len(accounts_of(api, email)) == 1


# --- matrix: bad flows -----------------------------------------------------------------------


def assert_nothing_written(api: Oauth, before: tuple[int, int, int]) -> None:
    assert (
        count_rows(api, "users"),
        count_rows(api, "oauth_accounts"),
        count_rows(api, "sessions"),
    ) == before


def table_counts(api: Oauth) -> tuple[int, int, int]:
    return (
        count_rows(api, "users"),
        count_rows(api, "oauth_accounts"),
        count_rows(api, "sessions"),
    )


def test_matrix_bad_flows_write_nothing_and_say_oauth_failed(api: Oauth) -> None:
    email = unique_email()
    before = table_counts(api)
    good = api.provider.grant("github", subject(), email)

    start = fake_oauth.begin(api, "github")
    state = fake_oauth.state_of(start)
    cases: dict[str, Any] = {
        "denied": api.client.get(
            "/v1/auth/oauth/github/callback",
            params={"error": "access_denied", "state": state},
            headers={"Cookie": f"{STATE_COOKIE}={state}"},
            follow_redirects=False,
        ),
        "no code": api.client.get(
            "/v1/auth/oauth/github/callback",
            params={"state": state},
            headers={"Cookie": f"{STATE_COOKIE}={state}"},
            follow_redirects=False,
        ),
        "no state": api.client.get(
            "/v1/auth/oauth/github/callback", params={"code": good}, follow_redirects=False
        ),
        "no cookie": api.client.get(
            "/v1/auth/oauth/github/callback",
            params={"code": good, "state": state},
            follow_redirects=False,
        ),
        "cookie for another state": fake_oauth.finish(
            api, "github", good, state=state, cookie_state="somebody-elses-state"
        ),
        "state never issued": fake_oauth.finish(api, "github", good, state="never-issued"),
        "wrong provider": fake_oauth.finish(api, "google", good, state=state),
        "over-long code": fake_oauth.finish(api, "github", "c" * 5000, state=state),
        "over-long state": fake_oauth.finish(api, "github", good, state="s" * 5000),
        "over-long error": api.client.get(
            "/v1/auth/oauth/github/callback",
            params={"error": "e" * 5000, "state": state},
            headers={"Cookie": f"{STATE_COOKIE}={state}"},
            follow_redirects=False,
        ),
    }
    for name, response in cases.items():
        assert_refused(response, "oauth_failed")
        assert good not in response.text, name
        assert state not in response.text, name
    assert_nothing_written(api, before)


def test_matrix_a_state_works_once_only(api: Oauth) -> None:
    email = unique_email()
    start = fake_oauth.begin(api, "github")
    state = fake_oauth.state_of(start)
    code = api.provider.grant("github", subject(), email)
    assert fake_oauth.finish(api, "github", code, state=state).status_code == 303
    before = table_counts(api)
    replay = fake_oauth.finish(
        api, "github", api.provider.grant("github", subject(), email), state=state
    )
    assert_refused(replay, "oauth_failed")
    assert_nothing_written(api, before)


def test_a_code_the_provider_refuses_is_oauth_failed(api: Oauth) -> None:
    before = table_counts(api)
    logs = LogCapture(api.settings)
    state = fake_oauth.state_of(fake_oauth.begin(api, "github"))
    response = fake_oauth.finish(api, "github", "forged-code", state=state)
    assert_refused(response, "oauth_failed")
    assert "forged-code" not in response.text
    (failure,) = logs.events("oauth_exchange_failed")
    assert failure["provider"] == "github"
    assert failure["error"]  # the kind of failure, as a class name
    for secret in ("forged-code", state, fake_oauth.CLIENT_SECRET):
        assert secret not in logs.text
    assert_nothing_written(api, before)


def test_the_token_request_carries_the_pkce_verifier_and_credentials(api: Oauth) -> None:
    start = fake_oauth.begin(api, "github")
    challenge = parse_qs(urlsplit(start.headers["location"]).query)["code_challenge"][0]
    fake_oauth.finish(
        api,
        "github",
        api.provider.grant("github", subject(), unique_email()),
        state=fake_oauth.state_of(start),
    )
    (request,) = api.provider.token_requests
    assert request["grant_type"] == "authorization_code"
    assert request["redirect_uri"] == "https://api.synapse.test/v1/auth/oauth/github/callback"
    digest = hashlib.sha256(request["code_verifier"].encode()).digest()
    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == challenge


def test_a_github_user_with_no_email_at_all_is_oauth_failed(api: Oauth) -> None:
    before = table_counts(api)
    api.provider.github_emails = []
    response = github_signup(api, unique_email())
    assert_refused(response, "oauth_failed")
    assert_nothing_written(api, before)


def test_github_uses_the_verified_address_over_an_unverified_primary(api: Oauth) -> None:
    email = unique_email()
    api.provider.github_emails = [
        {"email": "primary-unverified@example.com", "primary": True, "verified": False},
        {"email": email, "primary": False, "verified": True},
    ]
    response = github_signup(api, "ignored@example.com")
    assert response.status_code == 303
    assert users_with(api, email)[0].email_confirmed_at is not None


# --- privacy and storage -----------------------------------------------------------------


def test_logs_name_the_events_and_never_hold_secrets(api: Oauth) -> None:
    logs = LogCapture(api.settings)
    email = unique_email()
    sub = subject()
    start = fake_oauth.begin(api, "github")
    state = fake_oauth.state_of(start)
    code = api.provider.grant("github", sub, email)
    response = fake_oauth.finish(api, "github", code, state=state)
    session_token = str(response.cookies.get(SESSION_COOKIE))
    fake_oauth.flow(api, "github", api.provider.grant("github", sub, email))  # returning
    taken = signed_up(api)
    github_signup(api, taken)  # email in use
    fake_oauth.finish(api, "github", "bad", state="bad")  # failed
    assert len(logs.events("oauth_started")) == 3
    assert len(logs.events("oauth_signed_up")) == 1
    assert len(logs.events("oauth_signed_in")) == 1
    assert len(logs.events("oauth_email_in_use")) == 1
    assert len(logs.events("oauth_failed")) == 1
    signed_up_event = logs.events("oauth_signed_up")[0]
    assert signed_up_event["provider"] == "github"
    assert len(signed_up_event["user_ref"]) == 64
    for secret in (
        email,
        email.split("@")[0],
        taken,
        sub,
        code,
        state,
        session_token,
        fake_oauth.CLIENT_SECRET,
        "token-" + code,
    ):
        assert secret not in logs.text, secret


def test_users_see_only_their_own_provider_accounts(api: Oauth, stack: Stack) -> None:
    users = []
    for _ in range(2):
        email = unique_email()
        github_signup(api, email)
        users.append(users_with(api, email)[0].id)

    async def check() -> None:
        database = Database(stack.app_url)
        try:
            for user, other in (users, users[::-1]):
                async with database.user_tx(user) as uow:
                    rows = await uow.session.execute(text("SELECT user_id FROM oauth_accounts"))
                    assert {row.user_id for row in rows} == {user}
                async with database.user_tx(user) as uow:
                    with pytest.raises(DBAPIError):  # a row for another user fails the policy
                        await uow.session.execute(
                            text(
                                "INSERT INTO oauth_accounts"
                                " (id, user_id, provider, provider_subject)"
                                " VALUES (gen_random_uuid(), :id, 'google', 'x')"
                            ),
                            {"id": other},
                        )
        finally:
            await database.dispose()

    asyncio.run(check())


def test_app_role_can_only_read_insert_and_unlink_provider_accounts(stack: Stack) -> None:
    async def check() -> dict[str, bool]:
        database = Database(stack.app_url)
        try:
            async with database.engine.connect() as connection:
                found = {}
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    found[privilege] = bool(
                        await connection.scalar(
                            text("SELECT has_table_privilege('oauth_accounts', :p)"),
                            {"p": privilege},
                        )
                    )
                found["lookup_public"] = bool(
                    await connection.scalar(
                        text(
                            "SELECT has_function_privilege("
                            "'public', 'auth_user_id_by_oauth(text, text)', 'EXECUTE')"
                        )
                    )
                )
                found["lookup_app"] = bool(
                    await connection.scalar(
                        text(
                            "SELECT has_function_privilege("
                            "'auth_user_id_by_oauth(text, text)', 'EXECUTE')"
                        )
                    )
                )
                return found
        finally:
            await database.dispose()

    # DELETE is for the unlink on a password reset of an unproven address; the row policy keeps it
    # to the signed-in user's own links.
    assert asyncio.run(check()) == {
        "SELECT": True,
        "INSERT": True,
        "UPDATE": False,
        "DELETE": True,
        "lookup_public": False,
        "lookup_app": True,
    }


def test_deleting_the_user_removes_their_provider_accounts(api: Oauth) -> None:
    email = unique_email()
    github_signup(api, email)
    assert len(accounts_of(api, email)) == 1
    api.owner("DELETE FROM users WHERE email = :email", email=email)
    assert accounts_of(api, email) == []


def test_without_a_web_app_a_refused_callback_is_a_problem(stack: Stack) -> None:
    for api in make(
        stack, feature_email="false", web_base_url="", resend_api_key="", email_from=""
    ):
        email = unique_email()
        api.sign_up(email)  # no email is sent, so the account counts as confirmed
        response = github_signup(api, email)
        assert_problem(response, 409, "oauth_email_in_use")
        assert "Sign in with your existing method" in response.json()["detail"]
        response = fake_oauth.finish(
            api, "github", "x", state=fake_oauth.state_of(fake_oauth.begin(api, "github"))
        )
        assert_problem(response, 400, "oauth_failed")
