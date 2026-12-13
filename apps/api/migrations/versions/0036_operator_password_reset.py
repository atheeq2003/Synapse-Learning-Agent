"""The audit log records an operator's password reset.

`synapse users reset-password` changes an account's password when the owner cannot get a reset
link (email is off on a self-hosted instance). It signs the account out everywhere and writes one
audit entry with the operator as actor. The event type is added to the audit constraint here; no
other table changes.

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-13
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The event types as 0027 left them (the constraint before this revision).
AUDIT_TYPES_BEFORE = (
    "'sign_in', 'session_created', 'session_revoked', 'password_changed', 'email_changed',"
    " 'oauth_linked', 'breaker_limit_set', 'account_deletion_requested', 'account_deleted',"
    " 'memory_bulk_edit', 'export_requested', 'export_downloaded', 'memory_reset',"
    " 'byo_key_saved', 'byo_key_first_used', 'byo_key_deleted', 'question_retracted'"
)

UPGRADE = [
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    "ALTER TABLE audit_events ADD CONSTRAINT audit_events_type CHECK (event_type IN"
    f" ({AUDIT_TYPES_BEFORE}, 'password_reset_by_operator'))",
]

DOWNGRADE = [
    "DELETE FROM audit_events WHERE event_type = 'password_reset_by_operator'",
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    "ALTER TABLE audit_events ADD CONSTRAINT audit_events_type CHECK (event_type IN"
    f" ({AUDIT_TYPES_BEFORE}))",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
