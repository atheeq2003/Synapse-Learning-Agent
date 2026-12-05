"""The pure parts of account deletion: the registry and the rules."""

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from synapse.memory.core import deletion as rules
from synapse.memory.core.registry import (
    ENTRIES,
    Entry,
    delete_sequence,
    duplicate_orders,
    unregistered,
)
from synapse.tutor.core.history import STALE_AFTER_SECONDS

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def test_every_entry_has_its_own_delete_order_and_users_is_last() -> None:
    assert duplicate_orders() == []
    sequence = delete_sequence()
    assert sequence[-1].table == "users"
    assert [e.delete_order for e in sequence] == sorted(e.delete_order for e in ENTRIES)


def test_tables_are_registered_once() -> None:
    tables = [entry.table for entry in ENTRIES]
    assert len(tables) == len(set(tables))


def test_a_missing_table_and_a_wrong_column_are_named() -> None:
    owned = {entry.table: entry.owner_column for entry in ENTRIES}
    owned["new_things"] = "owner_user_id"
    owned["sessions"] = "owner_user_id"
    del owned["probes"]
    assert unregistered(owned) == [
        "new_things: has owner_user_id but is not in memory.registry",
        "sessions: registered with user_id but the table has owner_user_id",
        "probes: registered but not in the schema",
    ]


def test_a_complete_schema_has_no_problems() -> None:
    assert unregistered({entry.table: entry.owner_column for entry in ENTRIES}) == []


@pytest.mark.parametrize("name", ["users; DROP TABLE x", "Users", "a-b", "a b"])
def test_a_registry_name_must_be_a_plain_identifier(name: str) -> None:
    with pytest.raises(ValueError, match="identifier"):
        Entry(name, "user_id", 1, None)
    with pytest.raises(ValueError, match="identifier"):
        Entry("things", name, 1, None)


def test_the_lease_matches_the_tutor_sweeper() -> None:
    assert rules.LEASE_SECONDS == STALE_AFTER_SECONDS


def test_leases_ended() -> None:
    assert rules.leases_ended(None, NOW)
    assert not rules.leases_ended(NOW, NOW)
    assert not rules.leases_ended(NOW - timedelta(seconds=rules.LEASE_SECONDS - 1), NOW)
    assert rules.leases_ended(NOW - timedelta(seconds=rules.LEASE_SECONDS), NOW)


@pytest.mark.parametrize(
    ("typed", "ok"),
    [("delete", True), ("Delete", True), ("  DELETE ", True), ("delet", False), ("", False)],
)
def test_the_confirm_word(typed: str, ok: bool) -> None:
    assert rules.is_confirmed(typed) is ok


@given(st.integers(min_value=0, max_value=200))
def test_backoff_doubles_up_to_a_ceiling(attempt: int) -> None:
    assert rules.BACKOFF_BASE_SECONDS <= rules.backoff_seconds(attempt) <= rules.BACKOFF_MAX_SECONDS
    assert rules.backoff_seconds(attempt + 1) >= rules.backoff_seconds(attempt)
