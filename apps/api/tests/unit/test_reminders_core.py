"""The reminder rules: the local day and hour, the hour a reminder may go out, the gap between two
sends, the email subject, and the signed unsubscribe token."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from synapse.learning.core import reminders as rules

SECRET = b"unit-test-reminder-link-secret-0123456789abcdef"
USER = UUID("00000000-0000-7000-8000-0000000000aa")


def at(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def test_the_utc_zone_reads_the_utc_day_and_hour() -> None:
    local = rules.local_time(at(2026, 12, 11, 23, 30), "UTC")
    assert (local.day.isoformat(), local.hour) == ("2026-12-11", 23)


def test_a_zone_ahead_of_utc_can_be_on_the_next_day() -> None:
    # Auckland is UTC+13 in December: 12:00 UTC is 01:00 the next day.
    local = rules.local_time(at(2026, 12, 11, 12, 0), "Pacific/Auckland")
    assert (local.day.isoformat(), local.hour) == ("2026-12-12", 1)


def test_a_zone_behind_utc_can_be_on_the_previous_day() -> None:
    local = rules.local_time(at(2026, 12, 11, 3, 0), "America/New_York")
    assert (local.day.isoformat(), local.hour) == ("2026-12-10", 22)


def test_a_zone_that_no_longer_resolves_reads_as_utc() -> None:
    local = rules.local_time(at(2026, 12, 11, 9, 0), "Mars/Olympus_Mons")
    assert (local.day.isoformat(), local.hour) == ("2026-12-11", 9)


@pytest.mark.parametrize(
    ("name", "valid"),
    [
        ("Europe/London", True),
        ("UTC", True),
        ("Mars/Olympus_Mons", False),
        ("../etc/passwd", False),
        ("", False),
        ("Europe", False),
        ("a" * 300, False),
    ],
)
def test_only_zones_the_runtime_knows_are_valid(name: str, valid: bool) -> None:
    assert rules.valid_zone(name) is valid


def test_the_reminder_hour_has_come_at_that_hour_and_stays_come_after_it() -> None:
    eight = rules.LocalTime(at(2026, 12, 11).date(), 8)
    assert rules.is_reminder_time(rules.LocalTime(eight.day, 7), 8) is False
    assert rules.is_reminder_time(eight, 8) is True
    assert rules.is_reminder_time(rules.LocalTime(eight.day, 23), 8) is True


def test_a_second_send_needs_the_full_gap_since_the_last() -> None:
    last = at(2026, 12, 11, 8, 0)
    assert rules.may_send(at(2026, 12, 11, 8, 0), None) is True
    assert rules.may_send(last + rules.MIN_GAP - timedelta(seconds=1), last) is False
    assert rules.may_send(last + rules.MIN_GAP, last) is True


@pytest.mark.parametrize(
    ("due", "text"),
    [
        (1, "1 review due. About 1 minute."),
        (2, "2 reviews due. About 2 minutes."),
        (3, "3 reviews due. About 3 minutes."),
    ],
)
def test_the_subject_names_the_count_and_the_minutes(due: int, text: str) -> None:
    assert rules.subject(due) == text


def test_an_unsubscribe_token_reads_back_to_its_user() -> None:
    token = rules.unsubscribe_token(SECRET, USER)
    assert rules.read_unsubscribe_token(SECRET, token) == USER


def test_a_token_from_another_secret_is_refused() -> None:
    token = rules.unsubscribe_token(b"another-secret-0123456789abcdef0123", USER)
    assert rules.read_unsubscribe_token(SECRET, token) is None


def test_a_token_for_another_user_is_refused_when_its_id_is_changed() -> None:
    token = rules.unsubscribe_token(SECRET, USER)
    other = "00000000-0000-7000-8000-0000000000bb"
    forged = other + token[len(str(USER)) :]
    assert rules.read_unsubscribe_token(SECRET, forged) is None


@pytest.mark.parametrize(
    "token",
    [
        "",
        "no-dot-here",
        "not-a-uuid.abcdef",
        "00000000-0000-7000-8000-0000000000aa.",
        "00000000-0000-7000-8000-0000000000aa.deadbeef",
        "00000000-0000-7000-8000-0000000000aa.é",
    ],
)
def test_malformed_tokens_are_refused_without_error(token: str) -> None:
    assert rules.read_unsubscribe_token(SECRET, token) is None


def test_a_tampered_signature_is_refused() -> None:
    token = rules.unsubscribe_token(SECRET, USER)
    head, _, signature = token.partition(".")
    flipped = ("0" if signature[0] != "0" else "1") + signature[1:]
    assert rules.read_unsubscribe_token(SECRET, f"{head}.{flipped}") is None
