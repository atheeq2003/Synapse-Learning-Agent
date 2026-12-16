"""The registry of user-owned tables: what a user's data is, and how it is removed.

Every table with `user_id` or `owner_user_id` has one entry. `delete_order` puts a table's rows
before the rows they point at, so a deletion never meets a foreign key (the schema test checks
this against the real constraints). `export` names the archive section the table's rows go to
(`None`: never exported, e.g. sessions, tokens, budget and job bookkeeping). `reset_clears`
marks the tables a memory reset empties while the account stays.

Pure data; nothing here reads a database.
"""

from dataclasses import dataclass
from typing import Final

IDENTIFIER: Final = frozenset("abcdefghijklmnopqrstuvwxyz_0123456789")


@dataclass(frozen=True, slots=True)
class Entry:
    table: str
    owner_column: str
    delete_order: int
    export: str | None
    reset_clears: bool = False

    def __post_init__(self) -> None:
        # Names are put into SQL by the repository, so they must be plain identifiers.
        if not (set(self.table) <= IDENTIFIER and set(self.owner_column) <= IDENTIFIER):
            raise ValueError("a registry name is a lower-case identifier")


ENTRIES: Final[tuple[Entry, ...]] = (
    Entry("memory_extractions", "user_id", 4, None, reset_clears=True),
    Entry("episodic_entries", "user_id", 5, "episodic_entries", reset_clears=True),
    # Agent study plans name the run that proposed them: they go before their run. Derived from
    # the learner's state and goals, so a reset clears them too.
    Entry("study_plans", "user_id", 6, "study_plans", reset_clears=True),
    # One model call of an agent run: it points at its run, so it goes before the run. Kept by a
    # reset, like the budget ledger: it holds no learner text, and the daily run cap counts runs.
    # Exported as counts and cost only (no digests, no text).
    Entry("agent_steps", "user_id", 7, "agent_steps"),
    # Relate plans name messages (their source reply) and concepts: they go before the messages.
    # Derived from memory and tutor replies, so a reset clears them too.
    Entry("relate_plans", "user_id", 8, None, reset_clears=True),
    # One agent run: its route, status, stop reason and cost. Kept by a reset, so a reset cannot
    # restore the daily run cap. A reset clears its answer text, the only learner text it holds.
    Entry("agent_runs", "user_id", 9, "agent_runs"),
    Entry("messages", "user_id", 10, "tutor_threads", reset_clears=True),
    Entry("tutor_threads", "user_id", 20, "tutor_threads", reset_clears=True),
    Entry("probe_items", "user_id", 30, None, reset_clears=True),
    Entry("probes", "user_id", 40, None, reset_clears=True),
    Entry("quick_check_items", "user_id", 45, None, reset_clears=True),
    Entry("quick_checks", "user_id", 47, None, reset_clears=True),
    Entry("pending_grades", "user_id", 50, None, reset_clears=True),
    # Explanations written in the learner's own words (explain it back, 0030): like graded answers,
    # they are not exported and go with a reset.
    Entry("explain_backs", "user_id", 55, None, reset_clears=True),
    # Graded answers: the open misconception flags are read from them, so they go with a reset.
    Entry("check_answers", "user_id", 60, None, reset_clears=True),
    Entry("verifications", "user_id", 70, None, reset_clears=True),
    # Open and closed flags: a reset clears them; the export lists the open ones.
    Entry("misconception_flags", "user_id", 65, "misconception_flags", reset_clears=True),
    Entry("evidence_events", "user_id", 80, "evidence_log", reset_clears=True),
    Entry("knowledge_states", "user_id", 90, "knowledge_states", reset_clears=True),
    Entry("user_topics", "user_id", 100, "topics"),
    # Extra levels a learner asked for under a map: what they added, then the request.
    # Not exported (derived from the map and the model) and not cleared by a reset.
    Entry("map_extension_edges", "user_id", 102, None),
    Entry("map_extension_nodes", "user_id", 104, None),
    Entry("map_extensions", "user_id", 106, None),
    Entry("questions", "owner_user_id", 110, None),
    # A learner's own provider key (encrypted). Never exported and never cleared by a reset: it
    # goes only with the account.
    Entry("byo_keys", "user_id", 115, None),
    Entry("budget_ledger", "user_id", 120, None),
    Entry("budget_accounts", "user_id", 130, None),
    Entry("budget_map_allowance", "user_id", 140, None),
    Entry("sessions", "user_id", 150, None),
    Entry("oauth_accounts", "user_id", 160, None),
    Entry("email_tokens", "user_id", 170, None),
    # Reminder send rows: bookkeeping for the once-a-day rule, not learner content.
    Entry("reminder_sends", "user_id", 165, None),
    # Archives are deleted by the export sweep after 24 hours; a deletion removes the rows. A reset
    # removes them too: an archive holds the memory it was built from.
    Entry("exports", "user_id", 180, None, reset_clears=True),
    # The reset job rows themselves: a reset keeps them (its own row says it is done).
    Entry("memory_resets", "user_id", 185, None),
    # Last: every table above points at it.
    Entry("users", "id", 1000, "account"),
)

# The sections of an export archive (`memory.core.exports`). Every registry entry with an export
# name names one of them, and the schema test checks that each one appears in the archive.
# Rows of this table are kept (anonymised) rather than deleted: it is append-only.
ANONYMISED: Final = "audit_events"


# The job tables whose `pending` rows a memory reset cancels (status `skipped`) before it deletes
# anything, so a job that already holds one writes nothing afterwards. Each has `status`,
# `ended_at` and `user_id`. A future per-user job that writes knowledge joins this list.
RESET_CANCELS: Final[tuple[str, ...]] = ("memory_extractions", "pending_grades")


def delete_sequence() -> tuple[Entry, ...]:
    """The entries in the order their rows are deleted."""
    return tuple(sorted(ENTRIES, key=lambda entry: entry.delete_order))


def reset_sequence() -> tuple[Entry, ...]:
    """The entries a memory reset empties, in delete order."""
    return tuple(entry for entry in delete_sequence() if entry.reset_clears)


def unregistered(owned: dict[str, str]) -> list[str]:
    """Tables in `owned` (`{table: owner column}`, read from the real schema) with no entry, or
    registered with another owner column. One line per problem."""
    registered = {entry.table: entry.owner_column for entry in ENTRIES}
    problems = [
        f"{table}: has {column} but is not in memory.registry"
        for table, column in sorted(owned.items())
        if table not in registered
    ]
    problems += [
        f"{table}: registered with {registered[table]} but the table has {column}"
        for table, column in sorted(owned.items())
        if table in registered and registered[table] != column
    ]
    problems += [
        f"{table}: registered but not in the schema"
        for table in sorted(set(registered) - set(owned))
    ]
    return problems


def duplicate_orders() -> list[int]:
    orders = [entry.delete_order for entry in ENTRIES]
    return sorted({order for order in orders if orders.count(order) > 1})
