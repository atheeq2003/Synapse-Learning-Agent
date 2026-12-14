"""Memory reset rules: what a reset clears and cancels, and when it retries."""

from synapse.memory.core import resets as rules
from synapse.memory.core.registry import ENTRIES, IDENTIFIER, RESET_CANCELS, reset_sequence

# What a reset must clear: the learner's knowledge and everything it was read from.
CLEARED = {
    "evidence_events",
    "knowledge_states",
    "misconception_flags",
    "episodic_entries",
    "memory_extractions",
    "probe_items",
    "probes",
    "quick_check_items",
    "quick_checks",
    "explain_backs",
    "check_answers",
    "verifications",
    "pending_grades",
    "tutor_threads",
    "messages",
    "relate_plans",
    "study_plans",
    "exports",
}
# What it must keep: the account and its login, settings, topics and job bookkeeping.
KEPT = {"users", "sessions", "oauth_accounts", "user_topics", "budget_accounts", "memory_resets"}


def test_a_reset_clears_the_memory_tables_and_keeps_the_account() -> None:
    cleared = {entry.table for entry in reset_sequence()}
    assert cleared == CLEARED
    assert not cleared & KEPT


def test_a_reset_deletes_in_the_account_deletion_order() -> None:
    orders = [entry.delete_order for entry in reset_sequence()]
    assert orders == sorted(orders)


def test_the_cancelled_job_tables_are_registered_and_cleared() -> None:
    registered = {entry.table for entry in ENTRIES}
    for table in RESET_CANCELS:
        assert table in registered
        assert table in CLEARED
        assert set(table) <= IDENTIFIER


def test_the_reset_rows_are_registered_but_not_exported() -> None:
    (entry,) = [e for e in ENTRIES if e.table == "memory_resets"]
    assert entry.export is None
    assert not entry.reset_clears


def test_retries_grow_then_stop() -> None:
    countdowns = [rules.retry_countdown(attempt) for attempt in range(1, rules.MAX_ATTEMPTS + 1)]
    assert countdowns[:-1] == list(rules.RETRY_COUNTDOWNS)
    assert countdowns[-1] is None
    assert rules.retry_countdown(0) is None
    assert list(rules.RETRY_COUNTDOWNS) == sorted(rules.RETRY_COUNTDOWNS)


def test_the_retries_outlast_a_dead_streaming_reply() -> None:
    from synapse.memory.core.deletion import LEASE_SECONDS

    assert sum(rules.RETRY_COUNTDOWNS) > LEASE_SECONDS
