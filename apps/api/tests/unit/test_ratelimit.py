"""The sliding window, the limits file, the client IP, and the 429 answer."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from synapse.errors import RateLimitedError
from synapse.http.problems import STATUS_BY_CODE, install_problem_handlers
from synapse.platform.net import client_ip, keyed_hash, split_forwarded
from synapse.platform.ratelimit import (
    ACCOUNT_ROUTES,
    DEFAULT_FILE,
    ROUTES,
    USER_ROUTES,
    LimitsError,
    decide,
    load_limits,
)

# --- decide ---


def test_attempts_up_to_the_limit_are_allowed() -> None:
    assert decide([1.0, 2.0, 3.0], now=3.0, limit=3, window=60).allowed


def test_the_attempt_over_the_limit_waits_for_the_oldest_to_leave() -> None:
    decision = decide([10.0, 20.0, 30.0, 40.0], now=40.0, limit=3, window=60)
    assert not decision.allowed
    assert decision.retry_after == 30  # the attempt at 10 leaves the window at 70


def test_several_over_the_limit_wait_for_enough_to_leave() -> None:
    decision = decide([10.0, 20.0, 30.0, 40.0, 50.0], now=50.0, limit=3, window=60)
    assert decision.retry_after == 30  # the second oldest (20) must leave: at 80


def test_attempts_outside_the_window_do_not_count() -> None:
    assert decide([1.0, 2.0, 3.0, 100.0], now=100.0, limit=1, window=60).allowed


def test_an_attempt_exactly_a_window_old_has_left() -> None:
    assert decide([40.0, 100.0], now=100.0, limit=1, window=60).allowed


def test_retry_after_is_whole_seconds_and_at_least_one() -> None:
    decision = decide([0.0, 59.9999, 60.0001], now=60.0001, limit=1, window=60)
    assert not decision.allowed
    assert decision.retry_after >= 1
    assert isinstance(decision.retry_after, int)


def test_the_order_of_hits_does_not_matter() -> None:
    assert decide([40.0, 10.0, 30.0, 20.0], 40.0, 3, 60) == decide(
        [10.0, 20.0, 30.0, 40.0], 40, 3, 60
    )


# --- client_ip ---


def test_without_proxies_the_peer_is_the_client() -> None:
    assert client_ip("1.1.1.1", ["6.6.6.6"], hops=0) == "1.1.1.1"


def test_one_proxy_trusts_only_the_last_entry() -> None:
    assert client_ip("10.0.0.1", ["6.6.6.6", "2.2.2.2"], hops=1) == "2.2.2.2"


def test_two_proxies_trust_the_second_from_the_right() -> None:
    assert client_ip("10.0.0.1", ["6.6.6.6", "2.2.2.2", "10.0.0.2"], hops=2) == "2.2.2.2"


def test_fewer_entries_than_hops_falls_back_to_the_peer() -> None:
    assert client_ip("10.0.0.1", ["2.2.2.2"], hops=2) == "10.0.0.1"
    assert client_ip("10.0.0.1", [], hops=1) == "10.0.0.1"


def test_an_empty_entry_falls_back_to_the_peer() -> None:
    assert client_ip("10.0.0.1", ["2.2.2.2", "  "], hops=1) == "10.0.0.1"


def test_entries_are_trimmed() -> None:
    assert client_ip(None, [" 2.2.2.2 "], hops=1) == "2.2.2.2"


def test_no_peer_and_no_header_is_unknown() -> None:
    assert client_ip(None, [], hops=0) == "unknown"


def test_forwarded_header_is_split_on_commas() -> None:
    assert split_forwarded("a, b ,c") == ["a", " b ", "c"]
    assert split_forwarded(None) == []
    assert split_forwarded("") == []


def test_hashes_depend_on_label_and_secret() -> None:
    first = keyed_hash(b"secret", "ip", "1.1.1.1")
    assert first == keyed_hash(b"secret", "ip", "1.1.1.1")
    assert first != keyed_hash(b"secret", "email", "1.1.1.1")
    assert first != keyed_hash(b"other", "ip", "1.1.1.1")
    assert "1.1.1.1" not in first


# --- limits file ---


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "limits.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def valid_text() -> str:
    rule = "{ limit: 2, window_seconds: 30 }"
    return "\n".join(
        f"{name}:\n  ip: {rule}"
        + (f"\n  account: {rule}" if name in ACCOUNT_ROUTES else "")
        + (f"\n  user: {rule}" if name in USER_ROUTES else "")
        for name in ROUTES
    )


def test_the_shipped_file_is_valid_and_matches_the_spec() -> None:
    limits = load_limits(DEFAULT_FILE)
    assert set(limits) == set(ROUTES)
    sign_in = limits["sign_in"]
    assert (sign_in.ip.limit, sign_in.ip.window_seconds) == (5, 60)
    assert sign_in.account is not None
    assert limits["sign_up"].account is None


def test_a_valid_file_loads(tmp_path: Path) -> None:
    assert load_limits(write(tmp_path, valid_text()))["sign_in"].ip.limit == 2


def test_a_missing_file_names_itself(tmp_path: Path) -> None:
    with pytest.raises(LimitsError, match=r"limits\.yaml"):
        load_limits(tmp_path / "limits.yaml")


def test_a_file_that_is_not_a_mapping_fails(tmp_path: Path) -> None:
    with pytest.raises(LimitsError, match="must map"):
        load_limits(write(tmp_path, "- sign_in"))


def test_broken_yaml_fails(tmp_path: Path) -> None:
    with pytest.raises(LimitsError, match="Cannot read"):
        load_limits(write(tmp_path, "a: [unclosed"))


def test_a_missing_route_is_named(tmp_path: Path) -> None:
    text = valid_text().replace("sign_up:", "other:")
    with pytest.raises(LimitsError) as caught:
        load_limits(write(tmp_path, text))
    assert "other" in str(caught.value)
    assert "sign_up" in str(caught.value)


@pytest.mark.parametrize("bad", ["0", "-1", "ten"])
def test_a_bad_value_is_named(tmp_path: Path, bad: str) -> None:
    text = valid_text().replace("sign_in:\n  ip: { limit: 2", f"sign_in:\n  ip: {{ limit: {bad}", 1)
    with pytest.raises(LimitsError, match=r"sign_in\.ip\.limit"):
        load_limits(write(tmp_path, text))


def test_an_unknown_key_fails(tmp_path: Path) -> None:
    text = valid_text().replace("window_seconds: 30 }", "window_seconds: 30, burst: 3 }", 1)
    with pytest.raises(LimitsError, match="burst"):
        load_limits(write(tmp_path, text))


# --- the 429 answer ---


def test_rate_limited_is_429() -> None:
    assert STATUS_BY_CODE[RateLimitedError.code] == 429


def test_retry_after_is_at_least_one_second() -> None:
    assert RateLimitedError(0).retry_after == 1
    assert RateLimitedError(42).retry_after == 42


def test_the_problem_carries_retry_after() -> None:
    app = FastAPI()
    install_problem_handlers(app)

    @app.get("/limited")
    async def limited() -> None:
        raise RateLimitedError(17)

    response = TestClient(app).get("/limited")
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "17"
    assert response.json()["code"] == "rate_limited"


def test_a_missing_account_rule_is_named(tmp_path: Path) -> None:
    text = valid_text().replace("  account: { limit: 2, window_seconds: 30 }\n", "", 1)
    with pytest.raises(LimitsError, match="account rule"):
        load_limits(write(tmp_path, text))


def test_a_signed_in_route_without_a_user_rule_is_named(tmp_path: Path) -> None:
    text = valid_text().replace("\n  user: { limit: 2, window_seconds: 30 }", "", 1)
    with pytest.raises(LimitsError, match="user rule"):
        load_limits(write(tmp_path, text))


def test_a_file_that_is_not_utf8_is_a_limits_error(tmp_path: Path) -> None:
    path = tmp_path / "limits.yaml"
    path.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(LimitsError, match="Cannot read"):
        load_limits(path)
