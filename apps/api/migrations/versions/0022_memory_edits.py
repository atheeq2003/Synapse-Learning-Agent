"""Memory edits: a learner can delete one of their memory notes.

`episodic_entries` stays append-only (the app role keeps SELECT and INSERT only). Deleting a note
appends a marker row, `kind = 'deleted'`, whose `deletes_entry_id` names the note; every read of
notes leaves out a note that has a marker. One marker per note at most, so a second delete adds
nothing. The note's text is removed with every other row by a memory reset or account deletion.
The evidence log accepts a new kind, `memory_edit` (it changes no state), and the audit log a new
type, `memory_bulk_edit`.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-07
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = "'check_answer', 'probe_answer', 'self_report', 'inferred_pass', 'chat_signal'"
OLD_TYPES = (
    "'sign_in', 'session_created', 'session_revoked', 'password_changed', 'email_changed',"
    " 'oauth_linked', 'breaker_limit_set', 'account_deletion_requested', 'account_deleted'"
)

UPGRADE = [
    "ALTER TABLE episodic_entries ADD COLUMN deletes_entry_id uuid"
    " REFERENCES episodic_entries (id) ON DELETE CASCADE",
    "ALTER TABLE episodic_entries ADD CONSTRAINT episodic_entries_marker"
    " CHECK ((kind = 'deleted') = (deletes_entry_id IS NOT NULL))",
    "CREATE UNIQUE INDEX episodic_entries_deletes ON episodic_entries (deletes_entry_id)"
    " WHERE deletes_entry_id IS NOT NULL",
    "CREATE INDEX episodic_entries_concept ON episodic_entries (user_id, concept_id, created_at)",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    f"ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    f" CHECK (kind IN ({OLD_KINDS}, 'memory_edit'))",
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    f"ALTER TABLE audit_events ADD CONSTRAINT audit_events_type"
    f" CHECK (event_type IN ({OLD_TYPES}, 'memory_bulk_edit'))",
]

DOWNGRADE = [
    "DELETE FROM audit_events WHERE event_type = 'memory_bulk_edit'",
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    f"ALTER TABLE audit_events ADD CONSTRAINT audit_events_type"
    f" CHECK (event_type IN ({OLD_TYPES}))",
    "DELETE FROM evidence_events WHERE kind = 'memory_edit'",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    f"ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    f" CHECK (kind IN ({OLD_KINDS}))",
    # Without markers a deleted note would read as live again, so the notes go too (their markers
    # follow by ON DELETE CASCADE); then any marker left.
    "DELETE FROM episodic_entries WHERE id IN"
    " (SELECT deletes_entry_id FROM episodic_entries WHERE kind = 'deleted')",
    "DELETE FROM episodic_entries WHERE kind = 'deleted'",
    "DROP INDEX episodic_entries_concept",
    "DROP INDEX episodic_entries_deletes",
    "ALTER TABLE episodic_entries DROP CONSTRAINT episodic_entries_marker",
    "ALTER TABLE episodic_entries DROP COLUMN deletes_entry_id",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
