"""The audit log and the rate limits, through HTTP on real Postgres and Redis."""

import asyncio
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from redis import Redis as SyncRedis
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from synapse.audit.core.events import EventType, Result
from synapse.http.session import CSRF_HEADER, SESSION_COOKIE
from synapse.identity.tokens import csrf_value
from synapse.platform.db import Database
from synapse.platform.net import keyed_hash
from synapse.platform.ratelimit import DEFAULT_FILE, RateLimiter, load_limits
from tests.integration import fake_oauth
from tests.integration.conftest import USER_REF_SECRET, Stack
from tests.integration.test_identity import NEW_PASSWORD, PASSWORD, Api, unique_email
from tests.integration.test_oauth import Oauth, github_signup, make, subject
from tests.integration.test_sessions import session_of, sign_in, signed_up
from tests.telemetry import LogCapture

pytestmark = pytest.mark.integration

HOPS = {"trusted_proxy_hops": "1"}


@pytest.fixture
def api(stack: Stack) -> Iterator[Oauth]:
    """Lenient limits, one trusted proxy."""
    yield from make(stack, **HOPS)


@pytest.fixture
def strict(stack: Stack) -> Iterator[Oauth]:
    """The shipped limits."""
    yield from make(stack, limits_file=str(DEFAULT_FILE), **HOPS)


def new_ip() -> str:
    return f"203.0.{uuid4().int % 250}.{uuid4().int % 250}-{uuid4().hex[:6]}"


def ip_hash(ip: str) -> str:
    return keyed_hash(USER_REF_SECRET.encode(), "ip", ip)


def via(ip: str) -> dict[str, str]:
    return {"X-Forwarded-For": f"6.6.6.6, {ip}"}  # the first entry is the client's own claim


def events_of(api: Api, email: str) -> list[Any]:
    return api.owner(
        "SELECT e.* FROM audit_events e JOIN users u ON u.id = e.actor_user_id "
        "WHERE u.email = :email ORDER BY e.occurred_at, e.event_type",
        email=email,
    )


def events_from(api: Api, ip: str) -> list[Any]:
    return api.owner(
        "SELECT * FROM audit_events WHERE ip_hash = :hash ORDER BY occurred_at, event_type",
        hash=ip_hash(ip),
    )


def kinds(rows: list[Any]) -> list[tuple[str, str]]:
    return sorted((row.event_type, row.result) for row in rows)


def sign_in_as(api: Api, email: str, password: str, ip: str) -> Any:
    return sign_in(api, email, password, **via(ip))


def assert_limited(response: Any, *, at_most: int) -> None:
    assert response.status_code == 429, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "rate_limited"
    assert 1 <= int(response.headers["Retry-After"]) <= at_most
    assert response.headers["cache-control"] == "no-store"
    assert not response.headers.get_list("set-cookie")


# --- audit: the rows ------------------------------------------------------------------------


def test_matrix_sign_in_writes_sign_in_and_session_created(api: Oauth) -> None:
    email = signed_up(api)
    ip = new_ip()
    assert sign_in_as(api, email, PASSWORD, ip).status_code == 200
    rows = [row for row in events_of(api, email) if row.ip_hash == ip_hash(ip)]
    assert kinds(rows) == [("session_created", "success"), ("sign_in", "success")]
    assert all(row.actor_user_id is not None for row in rows)
    assert all(isinstance(row.occurred_at, datetime) for row in rows)


def test_matrix_wrong_password_is_audited_for_that_user(api: Oauth) -> None:
    email = signed_up(api)
    ip = new_ip()
    response = sign_in_as(api, email, "not the password", ip)
    assert response.status_code == 401
    assert response.json()["code"] == "invalid_credentials"
    assert kinds(events_from(api, ip)) == [("sign_in", "failure")]
    (user,) = api.owner("SELECT id FROM users WHERE email = :email", email=email)
    (row,) = events_from(api, ip)
    assert row.actor_user_id == user.id


def test_matrix_unknown_email_is_audited_as_anonymous(api: Oauth) -> None:
    ip = new_ip()
    response = sign_in_as(api, unique_email(), PASSWORD, ip)
    assert response.status_code == 401
    assert response.json()["code"] == "invalid_credentials"
    (row,) = events_from(api, ip)
    assert (row.event_type, row.result, row.actor_user_id) == ("sign_in", "failure", None)


def test_a_provider_only_account_failing_a_password_sign_in_is_audited(api: Oauth) -> None:
    email = unique_email()
    github_signup(api, email)
    ip = new_ip()
    assert sign_in_as(api, email, PASSWORD, ip).status_code == 401
    (row,) = events_from(api, ip)
    assert (row.event_type, row.result) == ("sign_in", "failure")
    assert row.actor_user_id is not None


def test_sign_out_and_idle_revoke_write_session_revoked(api: Oauth) -> None:
    email = signed_up(api)
    ip = new_ip()
    token = session_of(sign_in_as(api, email, PASSWORD, ip))
    response = api.client.post(
        "/v1/auth/sign-out",
        headers={
            "Cookie": f"{SESSION_COOKIE}={token}",
            CSRF_HEADER: csrf_value(token),
            **via(ip),
        },
    )
    assert response.status_code == 204
    revoked = [row for row in events_of(api, email) if row.event_type == "session_revoked"]
    assert [(row.result, row.ip_hash) for row in revoked] == [("success", ip_hash(ip))]

    idle = session_of(sign_in(api, email))
    api.owner(
        "UPDATE sessions SET last_seen_at = now() - interval '31 days' "
        "WHERE revoked_at IS NULL AND user_id = (SELECT id FROM users WHERE email = :email)",
        email=email,
    )
    assert (
        api.client.get("/v1/me", headers={"Cookie": f"{SESSION_COOKIE}={idle}"}).status_code == 401
    )
    revoked = [row for row in events_of(api, email) if row.event_type == "session_revoked"]
    assert len(revoked) == 2
    assert [row.ip_hash for row in revoked if row.ip_hash is None] == [None]


def test_password_reset_writes_password_changed_and_session_revoked(api: Oauth) -> None:
    email = signed_up(api)
    sign_in(api, email)
    response = api.post("password-reset", {"email": email})
    assert response.status_code == 202
    ip = new_ip()
    done = api.client.post(
        "/v1/auth/password-reset/confirm",
        json={"token": api.last_token("/reset-password"), "new_password": NEW_PASSWORD},
        headers=via(ip),
    )
    assert done.status_code == 204
    assert kinds(events_from(api, ip)) == [
        ("password_changed", "success"),
        ("session_revoked", "success"),
    ]


def test_password_reset_with_no_session_writes_no_session_revoked(api: Oauth) -> None:
    email = signed_up(api)
    api.post("password-reset", {"email": email})
    ip = new_ip()
    api.client.post(
        "/v1/auth/password-reset/confirm",
        json={"token": api.last_token("/reset-password"), "new_password": NEW_PASSWORD},
        headers=via(ip),
    )
    assert kinds(events_from(api, ip)) == [("password_changed", "success")]


def test_oauth_sign_up_link_and_refusal_are_audited(api: Oauth) -> None:
    email = unique_email()
    response = github_signup(api, email)
    assert response.status_code == 303
    assert kinds(events_of(api, email)) == [
        ("oauth_linked", "success"),
        ("session_created", "success"),
        ("sign_in", "success"),
    ]

    # The address of a password account is refused, and the refusal is anonymous.
    owner = signed_up(api)
    before = api.owner("SELECT count(*) AS n FROM audit_events WHERE actor_user_id IS NULL")[0].n
    refused = fake_oauth.flow(api, "github", api.provider.grant("github", subject(), owner))
    assert refused.status_code == 303
    assert refused.headers["location"].endswith("/sign-in?error=oauth_email_in_use")
    after = api.owner("SELECT count(*) AS n FROM audit_events WHERE actor_user_id IS NULL")[0].n
    assert after == before + 1


def test_oauth_link_from_a_session_is_audited(api: Oauth) -> None:
    email = signed_up(api)
    token = session_of(sign_in(api, email))
    code = api.provider.grant("github", subject(), email)
    response = fake_oauth.flow(api, "github", code, token=token)
    assert response.status_code == 303
    assert [row.result for row in events_of(api, email) if row.event_type == "oauth_linked"] == [
        "success"
    ]


def test_a_failed_oauth_callback_is_audited_as_anonymous(api: Oauth) -> None:
    before = api.owner("SELECT count(*) AS n FROM audit_events WHERE actor_user_id IS NULL")[0].n
    start = fake_oauth.begin(api, "github")
    assert start.status_code == 302
    response = fake_oauth.finish(api, "github", "bad-code", state="wrong")
    assert response.status_code == 303
    assert response.headers["location"].endswith("/sign-in?error=oauth_failed")
    rows = api.owner(
        "SELECT * FROM audit_events WHERE actor_user_id IS NULL ORDER BY occurred_at DESC LIMIT 1"
    )
    assert (rows[0].event_type, rows[0].result) == ("sign_in", "failure")
    after = api.owner("SELECT count(*) AS n FROM audit_events WHERE actor_user_id IS NULL")[0].n
    assert after == before + 1


def test_rows_hold_no_email_raw_ip_or_text(api: Oauth) -> None:
    email = signed_up(api)
    ip = "198.51.100.77"
    sign_in_as(api, email, PASSWORD, ip)
    sign_in_as(api, email, "wrong", ip)
    sign_in_as(api, "nobody@example.com", PASSWORD, ip)
    rows = events_from(api, ip)
    assert len(rows) == 4
    dumped = " ".join(str(tuple(row)) for row in rows)
    assert email not in dumped
    assert "nobody@example.com" not in dumped
    assert ip not in dumped
    assert "6.6.6.6" not in dumped
    columns = api.owner(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'audit_events'"
    )
    assert {row.column_name for row in columns} == {
        "id",
        "occurred_at",
        "event_type",
        "actor_user_id",
        "actor_kind",
        "result",
        "ip_hash",
    }


def test_every_event_type_and_result_is_allowed_by_the_database(api: Oauth) -> None:
    (types,) = api.owner(
        "SELECT pg_get_constraintdef(oid) AS d FROM pg_constraint "
        "WHERE conname = 'audit_events_type'"
    )
    (results,) = api.owner(
        "SELECT pg_get_constraintdef(oid) AS d FROM pg_constraint "
        "WHERE conname = 'audit_events_result'"
    )
    assert all(f"'{event.value}'" in types.d for event in EventType)
    assert types.d.count("'") == 2 * len(EventType)
    assert all(f"'{result.value}'" in results.d for result in Result)
    assert results.d.count("'") == 2 * len(Result)


# --- audit: isolation and tamper-proofing -----------------------------------------------------


def run_as_app(api: Api, user_id: UUID, sql: str, **params: Any) -> Any:
    async def run() -> Any:
        database = Database(api.stack.app_url)
        try:
            async with database.user_tx(user_id) as uow:
                result = await uow.session.execute(text(sql), params)
                return (
                    list(result.fetchall()) if sql.lstrip().upper().startswith("SELECT") else None
                )
        finally:
            await database.dispose()

    return asyncio.run(run())


def user_id_of(api: Api, email: str) -> UUID:
    (row,) = api.owner("SELECT id FROM users WHERE email = :email", email=email)
    return UUID(str(row.id))


def test_a_user_sees_only_their_own_events(api: Oauth) -> None:
    first, second = signed_up(api), signed_up(api)
    sign_in(api, first)
    sign_in(api, second)
    a, b = user_id_of(api, first), user_id_of(api, second)
    seen_by_a = run_as_app(api, a, "SELECT actor_user_id FROM audit_events")
    assert seen_by_a
    assert {row.actor_user_id for row in seen_by_a} == {a}
    seen_by_b = run_as_app(api, b, "SELECT actor_user_id FROM audit_events")
    assert {row.actor_user_id for row in seen_by_b} == {b}
    nobody = run_as_app(api, uuid4(), "SELECT actor_user_id FROM audit_events")
    assert nobody == []


def test_a_user_cannot_write_an_event_for_someone_else(api: Oauth) -> None:
    a, b = user_id_of(api, signed_up(api)), user_id_of(api, signed_up(api))
    insert = (
        "INSERT INTO audit_events (id, occurred_at, event_type, actor_user_id, actor_kind, result) "
        "VALUES (:id, now(), 'sign_in', :actor, :kind, 'success')"
    )
    with pytest.raises(DBAPIError, match="row-level security"):
        run_as_app(api, a, insert, id=uuid4(), actor=b, kind="user")
    run_as_app(api, a, insert, id=uuid4(), actor=a, kind="user")  # their own
    run_as_app(api, a, insert, id=uuid4(), actor=None, kind="anonymous")  # nobody's


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_events SET result = 'success'",
        "DELETE FROM audit_events",
        "TRUNCATE audit_events",
    ],
)
def test_the_app_role_cannot_change_or_delete_events(api: Oauth, statement: str) -> None:
    user = user_id_of(api, signed_up(api))
    sign_in(api, signed_up(api))
    with pytest.raises(DBAPIError, match="permission denied"):
        run_as_app(api, user, statement)


def test_the_app_role_has_only_select_and_insert(api: Oauth) -> None:
    async def check() -> dict[str, bool]:
        database = Database(api.stack.app_url)
        try:
            async with database.engine.connect() as connection:
                return {
                    privilege: bool(
                        await connection.scalar(
                            text("SELECT has_table_privilege('audit_events', :p)"),
                            {"p": privilege},
                        )
                    )
                    for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
                }
        finally:
            await database.dispose()

    assert asyncio.run(check()) == {
        "SELECT": True,
        "INSERT": True,
        "UPDATE": False,
        "DELETE": False,
        "TRUNCATE": False,
    }


# --- rate limits ------------------------------------------------------------------------------


def test_matrix_ip_over_the_limit_gets_429_and_retry_after(strict: Oauth) -> None:
    ip = new_ip()
    email = unique_email()
    for _ in range(5):
        assert sign_in_as(strict, email, PASSWORD, ip).status_code == 401
    audited = len(events_from(strict, ip))
    assert audited == 5
    blocked = sign_in_as(strict, email, PASSWORD, ip)
    assert_limited(blocked, at_most=60)
    assert len(events_from(strict, ip)) == audited  # the refused attempt wrote nothing


def test_matrix_account_over_the_limit_gets_429_from_any_ip(strict: Oauth) -> None:
    email = unique_email()
    for _ in range(10):
        assert sign_in_as(strict, email, PASSWORD, new_ip()).status_code == 401
    assert_limited(sign_in_as(strict, email, PASSWORD, new_ip()), at_most=900)
    other = sign_in_as(strict, unique_email(), PASSWORD, new_ip())
    assert other.status_code == 401  # another address is not affected


def test_matrix_another_ip_is_not_blocked(strict: Oauth) -> None:
    blocked_ip = new_ip()
    for _ in range(5):
        sign_in_as(strict, unique_email(), PASSWORD, blocked_ip)
    assert sign_in_as(strict, unique_email(), PASSWORD, blocked_ip).status_code == 429
    assert sign_in_as(strict, unique_email(), PASSWORD, new_ip()).status_code == 401


def test_a_right_password_is_also_refused_while_blocked(strict: Oauth, api: Oauth) -> None:
    email = signed_up(api)  # sign-up through the lenient app: the strict one limits it hard
    ip = new_ip()
    for _ in range(5):
        sign_in_as(strict, email, "wrong", ip)
    assert_limited(sign_in_as(strict, email, PASSWORD, ip), at_most=60)


def test_matrix_the_window_passes(stack: Stack, tmp_path: Path) -> None:
    path = tmp_path / "limits.yaml"
    path.write_text(
        Path(DEFAULT_FILE)
        .read_text(encoding="utf-8")
        .replace("ip: { limit: 5, window_seconds: 60 }", "ip: { limit: 2, window_seconds: 1 }"),
        encoding="utf-8",
    )
    for api in make(stack, limits_file=str(path), **HOPS):
        ip = new_ip()
        assert sign_in_as(api, unique_email(), PASSWORD, ip).status_code == 401
        assert sign_in_as(api, unique_email(), PASSWORD, ip).status_code == 401
        blocked = sign_in_as(api, unique_email(), PASSWORD, ip)
        assert_limited(blocked, at_most=1)
        time.sleep(1.1)
        assert sign_in_as(api, unique_email(), PASSWORD, ip).status_code == 401


def test_matrix_a_forged_forwarded_entry_does_not_change_the_subject(strict: Oauth) -> None:
    ip = new_ip()
    for index in range(5):
        response = strict.client.post(
            "/v1/auth/sign-in",
            json={"email": unique_email(), "password": PASSWORD},
            headers={"X-Forwarded-For": f"10.9.9.{index}, {ip}"},
        )
        assert response.status_code == 401
    blocked = strict.client.post(
        "/v1/auth/sign-in",
        json={"email": unique_email(), "password": PASSWORD},
        headers={"X-Forwarded-For": f"10.9.9.99, {ip}"},
    )
    assert_limited(blocked, at_most=60)


def test_forwarded_for_split_over_several_header_lines_is_read_in_order(api: Oauth) -> None:
    ip = new_ip()
    response = api.client.post(
        "/v1/auth/sign-in",
        json={"email": unique_email(), "password": PASSWORD},
        headers=[("X-Forwarded-For", "6.6.6.6"), ("X-Forwarded-For", ip)],
    )
    assert response.status_code == 401
    assert kinds(events_from(api, ip)) == [("sign_in", "failure")]


def test_without_trusted_proxies_the_header_is_ignored(stack: Stack) -> None:
    for api in make(stack, limits_file=str(DEFAULT_FILE)):  # hops 0: the peer is the client
        spoof = new_ip()
        for _ in range(5):
            sign_in_as(api, unique_email(), PASSWORD, spoof)
        assert sign_in_as(api, unique_email(), PASSWORD, new_ip()).status_code == 429


def test_a_blocked_client_does_not_extend_its_own_block(strict: Oauth) -> None:
    ip = new_ip()
    for _ in range(5):
        sign_in_as(strict, unique_email(), PASSWORD, ip)
    for _ in range(4):
        assert sign_in_as(strict, unique_email(), PASSWORD, ip).status_code == 429
    redis = SyncRedis.from_url(strict.stack.redis_url)
    try:
        assert int(redis.zcard(f"syn:rl:sign_in:ip:{ip_hash(ip)}")) == 5  # type: ignore[arg-type]
        ttl = int(redis.ttl(f"syn:rl:sign_in:ip:{ip_hash(ip)}"))  # type: ignore[arg-type]
        assert 0 < ttl <= 61
    finally:
        redis.close()


def test_the_other_routes_are_limited_too(strict: Oauth) -> None:
    ip = new_ip()
    for _ in range(5):
        response = strict.client.post(
            "/v1/auth/sign-up",
            json={"email": unique_email(), "password": PASSWORD},
            headers=via(ip),
        )
        assert response.status_code == 202
    assert_limited(
        strict.client.post(
            "/v1/auth/sign-up",
            json={"email": unique_email(), "password": PASSWORD},
            headers=via(ip),
        ),
        at_most=3600,
    )

    email = unique_email()
    for route in ("password-reset", "confirm-email/resend"):
        for _ in range(3):
            response = strict.client.post(
                f"/v1/auth/{route}", json={"email": email}, headers=via(new_ip())
            )
            assert response.status_code == 202
        limited = strict.client.post(
            f"/v1/auth/{route}", json={"email": email}, headers=via(new_ip())
        )
        assert_limited(limited, at_most=3600)


def test_redis_down_lets_the_request_through_and_logs_it(strict: Oauth) -> None:
    dead = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.5)
    limits = load_limits(DEFAULT_FILE)
    strict.client.app.state.limiter = RateLimiter(dead, limits)  # type: ignore[attr-defined]
    logs = LogCapture(strict.settings)
    response = sign_in_as(strict, unique_email(), PASSWORD, new_ip())
    assert response.status_code == 401
    assert logs.events("rate_limit_unavailable")
    asyncio.run(dead.aclose())


def test_limits_log_the_route_and_never_the_address_or_ip(strict: Oauth) -> None:
    logs = LogCapture(strict.settings)
    ip = new_ip()
    email = unique_email()
    for _ in range(6):
        sign_in_as(strict, email, PASSWORD, ip)
    (event,) = logs.events("rate_limited")
    assert event["route"] == "sign_in"
    for secret in (email, ip, ip_hash(ip), "6.6.6.6"):
        assert secret not in logs.text


def post_from(api: Api, path: str, body: dict[str, Any], ip: str) -> Any:
    return api.client.post(f"/v1/auth/{path}", json=body, headers=via(ip))


def test_matrix_token_routes_limit_guessing_per_ip(strict: Oauth) -> None:
    routes = (
        ("confirm-email", {"token": "not-a-token"}, 20),
        ("password-reset/confirm", {"token": "not-a-token", "new_password": NEW_PASSWORD}, 10),
    )
    for path, body, limit in routes:
        ip = new_ip()
        for _ in range(limit):
            assert post_from(strict, path, body, ip).status_code != 429
        assert_limited(post_from(strict, path, body, ip), at_most=3600)
        # The limit is per address: another client still gets the route's normal answer.
        assert post_from(strict, path, body, new_ip()).status_code != 429


def test_the_two_token_routes_count_separately(strict: Oauth) -> None:
    ip = new_ip()
    body = {"token": "not-a-token", "new_password": NEW_PASSWORD}
    for _ in range(10):
        post_from(strict, "password-reset/confirm", body, ip)
    assert_limited(post_from(strict, "password-reset/confirm", body, ip), at_most=3600)
    assert post_from(strict, "confirm-email", {"token": "not-a-token"}, ip).status_code != 429


def test_oauth_start_is_limited_per_ip(strict: Oauth) -> None:
    ip = new_ip()
    for _ in range(30):
        response = strict.client.get(
            "/v1/auth/oauth/github/start", headers=via(ip), follow_redirects=False
        )
        assert response.status_code == 302
    blocked = strict.client.get(
        "/v1/auth/oauth/github/start", headers=via(ip), follow_redirects=False
    )
    assert_limited(blocked, at_most=3600)


def test_refused_oauth_callbacks_stop_filling_the_audit_log(strict: Oauth) -> None:
    ip = new_ip()
    for _ in range(30):
        response = strict.client.get(
            "/v1/auth/oauth/github/callback",
            params={"code": "x", "state": "y"},
            headers=via(ip),
            follow_redirects=False,
        )
        assert response.status_code == 303
    assert len(events_from(strict, ip)) == 30
    blocked = strict.client.get(
        "/v1/auth/oauth/github/callback",
        params={"code": "x", "state": "y"},
        headers=via(ip),
        follow_redirects=False,
    )
    assert_limited(blocked, at_most=3600)
    assert len(events_from(strict, ip)) == 30  # the refused callback wrote nothing


def test_a_bad_limits_file_stops_startup_naming_the_problem(stack: Stack, tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from synapse.http.app import create_app
    from synapse.platform.ratelimit import LimitsError

    path = tmp_path / "limits.yaml"
    path.write_text("sign_in:\n  ip: { limit: 0, window_seconds: 60 }\n", encoding="utf-8")
    app = create_app(stack.settings(limits_file=str(path)))
    with pytest.raises(LimitsError), TestClient(app):
        pass
