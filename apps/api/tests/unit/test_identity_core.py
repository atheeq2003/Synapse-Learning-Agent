"""Pure identity rules, plus the small helpers around them (hashing, tokens, mail, ids)."""

import asyncio
import base64
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from synapse.identity import mail, passwords
from synapse.identity.core import emails, passwords_policy
from synapse.identity.core import sessions as session_rules
from synapse.identity.core.tokens import LIFETIMES, TokenTimes, expires_at, state
from synapse.identity.passwords import DUMMY_HASH, hash_password, verify_password
from synapse.identity.tokens import TOKEN_BYTES, csrf_value, hash_token, new_token
from synapse.platform.ids import id_time_ms, new_id

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def test_lifetimes_are_a_day_for_confirm_and_an_hour_for_reset() -> None:
    assert {"confirm_email": timedelta(hours=24), "reset_password": timedelta(hours=1)} == LIFETIMES
    assert expires_at("confirm_email", NOW) == NOW + timedelta(hours=24)
    assert expires_at("reset_password", NOW) == NOW + timedelta(hours=1)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (NOW - timedelta(microseconds=1), "valid"),
        (NOW, "expired"),
        (NOW + timedelta(microseconds=1), "expired"),
    ],
)
def test_token_expires_at_its_expiry_instant(now: datetime, expected: str) -> None:
    assert state(TokenTimes(expires_at=NOW, used_at=None), now) == expected


@pytest.mark.parametrize("now", [NOW - timedelta(hours=1), NOW + timedelta(hours=1)])
def test_used_wins_over_expired(now: datetime) -> None:
    token = TokenTimes(expires_at=NOW, used_at=NOW - timedelta(hours=2))
    assert state(token, now) == "used"


@pytest.mark.parametrize(
    ("length", "allowed"), [(0, False), (11, False), (12, True), (128, True), (129, False)]
)
def test_password_length_bounds(length: int, allowed: bool) -> None:
    assert passwords_policy.is_allowed("x" * length) is allowed


def test_password_length_counts_characters_not_bytes() -> None:
    assert passwords_policy.is_allowed("é" * 12)
    assert not passwords_policy.is_allowed("é" * 11)


def test_no_composition_rules() -> None:
    assert passwords_policy.is_allowed("a" * 12)
    assert passwords_policy.is_allowed("correct horse battery")


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [(" Ada@Example.COM ", "ada@example.com"), ("ada@example.com", "ada@example.com")],
)
def test_email_is_trimmed_and_lower_cased(raw: str, normalized: str) -> None:
    assert emails.normalize(raw) == normalized


@pytest.mark.parametrize(
    ("email", "valid"),
    [
        ("ada@example.com", True),
        ("a.b+tag@mail.example.co.uk", True),
        ("ada@localhost", False),
        ("ada", False),
        ("@example.com", False),
        ("ada@@example.com", False),
        ("a da@example.com", False),
        ("ada@example.", False),
        ("a\x00b@example.com", False),
        ("ada@example.com\x00", False),
        ("a\x1fb@example.com", False),
        ("a\x7fb@example.com", False),
        ("ada@example.com,evil.com", False),
        ("ada@example.com;evil@example.com", False),
        ("<ada@example.com>", False),
        ('"ada"@example.com', False),
        ("ada(x)@example.com", False),
        ("ada@[127.0.0.1].com", False),
        ("ada\\x@example.com", False),
        ("a" * 250 + "@example.com", False),
    ],
)
def test_email_shape(email: str, valid: bool) -> None:
    assert emails.is_valid(email) is valid


def test_token_is_32_random_bytes_as_base64url() -> None:
    token = new_token()
    assert TOKEN_BYTES == 32
    assert len(token) == 43  # 32 bytes, base64url without padding
    assert set(token) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    assert new_token() != token


def test_token_hash_is_sha256_of_the_text() -> None:
    assert hash_token("abc") == hashlib.sha256(b"abc").digest()
    assert len(hash_token(new_token())) == 32


def test_password_hash_is_argon2id_and_verifies() -> None:
    password = secrets.token_urlsafe(16)
    hashed = asyncio.run(hash_password(password))
    assert hashed.startswith("$argon2id$")
    assert password not in hashed
    assert asyncio.run(verify_password(hashed, password)) is True
    assert asyncio.run(verify_password(hashed, password + "x")) is False
    assert asyncio.run(verify_password("not-a-hash", password)) is False


def test_links_point_at_the_web_app() -> None:
    links = mail.Links("https://app.synapse.test")
    assert links.confirm("a-b_c") == "https://app.synapse.test/confirm?token=a-b_c"
    assert links.reset_password("t") == "https://app.synapse.test/reset-password?token=t"
    assert links.sign_in() == "https://app.synapse.test/sign-in"
    assert links.forgot_password() == "https://app.synapse.test/reset-password"


def test_mail_templates_hold_only_the_address_and_the_link() -> None:
    links = mail.Links("https://app.synapse.test")
    confirm = mail.confirmation("ada@example.com", links.confirm("tok"))
    reset = mail.password_reset("ada@example.com", links.reset_password("tok"))
    existing = mail.already_registered("ada@example.com", links)
    assert {confirm.to, reset.to, existing.to} == {"ada@example.com"}
    assert "/confirm?token=tok" in confirm.text
    assert "24 hours" in confirm.text
    assert "/reset-password?token=tok" in reset.text
    assert "1 hour" in reset.text
    assert "You already have an account. Sign in or reset your password." in existing.text
    assert "token=" not in existing.text
    for message in (confirm, reset, existing):
        assert "ada@example.com" not in message.text


@pytest.mark.parametrize(
    ("delta", "text"),
    [
        (timedelta(hours=1), "1 hour"),
        (timedelta(hours=24), "24 hours"),
        (timedelta(minutes=30), "30 minutes"),
        (timedelta(minutes=1), "1 minute"),
        (timedelta(minutes=90), "90 minutes"),
    ],
)
def test_mail_duration_wording_follows_the_value(delta: timedelta, text: str) -> None:
    assert mail.duration(delta) == text


def test_new_id_is_a_uuid_v7() -> None:
    value = new_id()
    assert isinstance(value, UUID)
    assert value.version == 7
    assert value.variant == "specified in RFC 4122"


def test_new_id_holds_the_current_time() -> None:
    before = int(datetime.now(UTC).timestamp() * 1000)
    value = new_id()
    after = int(datetime.now(UTC).timestamp() * 1000)
    assert before - 1 <= id_time_ms(value) <= after + 1


def test_new_ids_sort_in_the_order_they_were_made() -> None:
    ids = [new_id() for _ in range(5000)]  # many share a millisecond
    assert len(set(ids)) == len(ids)
    assert sorted(ids) == ids
    assert sorted(str(value) for value in ids) == [str(value) for value in ids]


def test_new_id_keeps_order_when_the_counter_runs_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("synapse.platform.ids.time.time_ns", lambda: 1_000_000_000_000)
    ids = [new_id() for _ in range(5000)]  # more than 2^12 in one frozen millisecond
    assert sorted(ids) == ids
    assert all(value.version == 7 for value in ids)


# Sessions.


def test_session_limits_are_thirty_idle_days_and_five_minute_touches() -> None:
    assert timedelta(days=30) == session_rules.IDLE_LIMIT
    assert timedelta(minutes=5) == session_rules.TOUCH_INTERVAL


@pytest.mark.parametrize(
    ("idle_for", "expected"),
    [
        (timedelta(0), "active"),
        (timedelta(days=29), "active"),
        (timedelta(days=30), "active"),
        (timedelta(days=30, seconds=1), "idle"),
        (timedelta(days=30, microseconds=1), "idle"),
    ],
)
def test_session_is_idle_only_after_thirty_days(idle_for: timedelta, expected: str) -> None:
    assert session_rules.state(None, NOW - idle_for, NOW) == expected


@pytest.mark.parametrize("last_seen", [NOW, NOW - timedelta(days=31)])
def test_revoked_wins_over_idle(last_seen: datetime) -> None:
    assert session_rules.state(NOW - timedelta(days=40), last_seen, NOW) == "revoked"


@pytest.mark.parametrize(
    ("since", "expected"),
    [
        (timedelta(0), False),
        (timedelta(minutes=5), False),
        (timedelta(minutes=5, microseconds=1), True),
        (timedelta(days=1), True),
    ],
)
def test_needs_touch_after_five_minutes(since: timedelta, expected: bool) -> None:
    assert session_rules.needs_touch(NOW - since, NOW) is expected


def test_csrf_value_is_bound_to_the_session_token() -> None:
    token = new_token()
    expected = hashlib.sha256(b"csrf:" + token.encode()).digest()
    value = csrf_value(token)
    assert base64.urlsafe_b64decode(value + "=") == expected
    assert "=" not in value
    assert value == csrf_value(token)
    assert value != csrf_value(new_token())
    assert token not in value


def test_dummy_hash_uses_the_current_hasher_parameters() -> None:
    # Fails when argon2 parameters change: regenerate DUMMY_HASH so its verify costs the same.
    assert passwords._hasher.check_needs_rehash(DUMMY_HASH) is False
    assert DUMMY_HASH.startswith("$argon2id$")
