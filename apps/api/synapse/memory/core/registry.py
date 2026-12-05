"""The registry of user-owned tables: what a user's data is, and how it is removed.

Every table with `user_id` or `owner_user_id` has one entry. `delete_order` puts a table's rows
before the rows they point at, so a deletion never meets a foreign key (the schema test checks
this against the real constraints). `export` names the serializer a later story fills in
(`None`: the table is never exported, e.g. sessions and tokens). `reset_clears` marks the tables
a memory reset empties while the account stays.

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
    Entry("memory_extractions", "user_id", 4, "memory.extractions", reset_clears=True),
    Entry("episodic_entries", "user_id", 5, "memory.episodic", reset_clears=True),
    Entry("messages", "user_id", 10, "tutor.messages", reset_clears=True),
    Entry("tutor_threads", "user_id", 20, "tutor.threads", reset_clears=True),
    Entry("probe_items", "user_id", 30, "learning.probe_items"),
    Entry("probes", "user_id", 40, "learning.probes"),
    Entry("pending_grades", "user_id", 50, "learning.pending_grades"),
    Entry("check_answers", "user_id", 60, "learning.check_answers"),
    Entry("verifications", "user_id", 70, "learning.verifications"),
    Entry("evidence_events", "user_id", 80, "learning.evidence", reset_clears=True),
    Entry("knowledge_states", "user_id", 90, "learning.states", reset_clears=True),
    Entry("user_topics", "user_id", 100, "graph.topics"),
    Entry("questions", "owner_user_id", 110, "learning.private_questions"),
    Entry("budget_ledger", "user_id", 120, "budget.ledger"),
    Entry("budget_accounts", "user_id", 130, "budget.accounts"),
    Entry("budget_map_allowance", "user_id", 140, None),
    Entry("sessions", "user_id", 150, None),
    Entry("oauth_accounts", "user_id", 160, "identity.linked_accounts"),
    Entry("email_tokens", "user_id", 170, None),
    # Last: every table above points at it.
    Entry("users", "id", 1000, "identity.account"),
)

# Rows of this table are kept (anonymised) rather than deleted: it is append-only.
ANONYMISED: Final = "audit_events"


def delete_sequence() -> tuple[Entry, ...]:
    """The entries in the order their rows are deleted."""
    return tuple(sorted(ENTRIES, key=lambda entry: entry.delete_order))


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
