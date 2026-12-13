"""Every route is limited: the tighter per-user limits, and an attacker who locks out a sign-in.

Through HTTP on real Postgres and Redis. Each test writes its own limits file from the lenient
one (so the other routes stay clear) and changes only the rule it checks.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from synapse.http.session import SESSION_COOKIE
from synapse.platform.ratelimit import DEFAULT_FILE
from tests.integration.conftest import LENIENT_LIMITS, Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_audit import assert_limited, new_ip, sign_in_as, via
from tests.integration.test_identity import PASSWORD, Api, unique_email
from tests.integration.test_oauth import Oauth, github_signup, make, subject

pytestmark = pytest.mark.integration

LENIENT_RULE = "{ limit: 100000, window_seconds: 60 }"


def limits_file(tmp_path: Path, *changes: tuple[str, str]) -> str:
    """The lenient limits with each `(old, new)` text replaced once."""
    text = LENIENT_LIMITS.read_text(encoding="utf-8")
    for old, new in changes:
        assert text.count(old) == 1, f"the lenient file has no single {old!r}"
        text = text.replace(old, new)
    path = tmp_path / f"limits-{uuid4().hex[:8]}.yaml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def me(api: Api, user: User | None = None, *, ip: str | None = None) -> Any:
    headers: dict[str, str] = {} if user is None else user.headers()
    if ip is not None:
        headers.update(via(ip))
    return api.client.get("/v1/me", headers=headers)


@pytest.fixture
def strict(stack: Stack, tmp_path: Path) -> Iterator[Oauth]:
    """The shipped limits, one trusted proxy: the sign-in and account rules are the real ones.

    The OAuth rules are lifted: every OAuth call here comes from the test client's one address,
    and the shared test Redis carries other tests' calls too.
    """
    text = DEFAULT_FILE.read_text(encoding="utf-8")
    for route in ("oauth_start", "oauth_callback"):
        text = text.replace(
            f"{route}:\n  ip: {{ limit: 30,", f"{route}:\n  ip: {{ limit: 100000,", 1
        )
    path = tmp_path / "strict-limits.yaml"
    path.write_text(text, encoding="utf-8")
    yield from make(stack, limits_file=str(path), trusted_proxy_hops="1")


# --- map generation: 10 new maps an hour per user ------------------------------------------


def test_a_user_gets_ten_new_maps_an_hour_and_then_429(stack: Stack, tmp_path: Path) -> None:
    lenient_topics = "topics:\n  ip: { limit: 100000, window_seconds: 60 }"
    path = limits_file(
        tmp_path,
        (
            lenient_topics + "\n  user: " + LENIENT_RULE,
            lenient_topics + "\n  user: { limit: 10, window_seconds: 3600 }",
        ),
    )
    for api in harness_client(stack, limits_file=path, trusted_proxy_hops="1"):
        harness = Harness(api)
        first, second = harness.user(confirm=True), harness.user(confirm=True)
        for n in range(10):
            response = api.client.post(
                "/v1/topics", json={"text": f"calculus {n}"}, headers=_with_ip(first)
            )
            assert response.status_code == 200, response.text
        blocked = api.client.post(
            "/v1/topics", json={"text": "calculus 10"}, headers=_with_ip(first)
        )
        assert (blocked.status_code, blocked.json()["code"]) == (429, "rate_limited")
        assert 1 <= int(blocked.headers["Retry-After"]) <= 3600
        # Another user from the same address is not held to the first one's allowance.
        other = api.client.post("/v1/topics", json={"text": "algebra"}, headers=_with_ip(second))
        assert other.status_code == 200, other.text


def _with_ip(user: User) -> dict[str, str]:
    """The same address for every call: the per-address rule is lenient, the per-user one is not."""
    return {**user.headers(), **via("198.51.100.7")}


# --- signed-in reads: counted per user, and an address is counted whether or not signed in ---


def test_a_signed_in_read_is_counted_per_user(stack: Stack, tmp_path: Path) -> None:
    path = limits_file(
        tmp_path,
        (
            "read:\n  ip: " + LENIENT_RULE + "\n  user: " + LENIENT_RULE,
            "read:\n  ip: " + LENIENT_RULE + "\n  user: { limit: 2, window_seconds: 3600 }",
        ),
    )
    for api in harness_client(stack, limits_file=path, trusted_proxy_hops="1"):
        harness = Harness(api)
        first, second = harness.user(confirm=True), harness.user(confirm=True)
        ip = new_ip()
        assert me(api, first, ip=ip).status_code == 200
        assert me(api, first, ip=ip).status_code == 200
        blocked = me(api, first, ip=ip)
        assert_limited(blocked, at_most=3600)
        # Another signed-in user from the very same address still has the allowance.
        assert me(api, second, ip=ip).status_code == 200


def test_an_unsigned_flood_meets_the_address_limit_before_the_session(
    stack: Stack, tmp_path: Path
) -> None:
    path = limits_file(
        tmp_path,
        ("read:\n  ip: " + LENIENT_RULE, "read:\n  ip: { limit: 2, window_seconds: 3600 }"),
    )
    for api in harness_client(stack, limits_file=path, trusted_proxy_hops="1"):
        ip = new_ip()
        # Without a session these are 401, and the address is still counted: the third is 429.
        assert [me(api, ip=ip).status_code for _ in range(2)] == [401, 401]
        assert_limited(me(api, ip=ip), at_most=3600)


# --- one attacker, one victim's email: the sign-in lockout ------------------------------------


def test_an_attacker_who_locks_out_a_sign_in_by_email_leaves_the_real_user_a_way_in(
    strict: Oauth,
) -> None:
    victim_email = unique_email()
    victim_subject = subject()
    # The victim has only a GitHub account: its owner signs in with GitHub, not a password.
    assert github_signup(strict, victim_email, sub=victim_subject).status_code == 303

    # The attacker spends the account's sign-in allowance (10 in 15 minutes) from many addresses.
    for _ in range(10):
        assert sign_in_as(strict, victim_email, "guess", new_ip()).status_code == 401
    assert_limited(sign_in_as(strict, victim_email, "guess", new_ip()), at_most=900)

    # The real user's own password sign-in is refused from their own address too.
    victim_ip = new_ip()
    assert_limited(sign_in_as(strict, victim_email, PASSWORD, victim_ip), at_most=900)

    # Their GitHub sign-in is not counted against the email: it still signs them in.
    again = github_signup(strict, victim_email, sub=victim_subject)
    assert again.status_code == 303, again.text
    assert again.cookies.get(SESSION_COOKIE)
    assert "error=" not in again.headers["location"]

    # And a reset email is a separate allowance (3 an hour): the attacker's sign-in attempts do
    # not use it, so the emailed link is still sent.
    reset = strict.client.post(
        "/v1/auth/password-reset",
        json={"email": victim_email},
        headers=via(victim_ip),
    )
    assert reset.status_code == 202, reset.text
