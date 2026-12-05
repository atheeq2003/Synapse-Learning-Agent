"""Account deletion: `users.status`, the tombstone, and the maintenance role's privileges.

`users.status` is `active` or `deleting`; the app role may set only that and the request time. A
deleting user's sessions are revoked, so nothing signs in; `due_pending_grades` skips them so no
new grading starts. `pending_deletions` shows the sweeper (ids and times only) which deleting
users still have a row, so a lost message is sent again.

`synapse_maint` is the only role that deletes user rows. It sees one user at a time:
`maint_tx(user_id)` sets `app.user_id`, and the owner policies that already limit every user table
apply to it too. Its `questions` policy is its own because the existing ones name other roles.
Anonymising audit entries is an UPDATE of the actor columns, allowed only to this role and only to
clear them. `deletion_tombstones` holds a keyed hash of the deleted user's id (never the id) so a
database restored from a backup can delete the account again.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-05
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Every table the deletion job removes rows from (the `memory.registry` list, users last).
DELETABLE = (
    "messages",
    "tutor_threads",
    "probe_items",
    "probes",
    "pending_grades",
    "check_answers",
    "verifications",
    "evidence_events",
    "knowledge_states",
    "user_topics",
    "questions",
    "budget_ledger",
    "budget_accounts",
    "budget_map_allowance",
    "sessions",
    "oauth_accounts",
    "email_tokens",
    "users",
)

OLD_TYPES = (
    "'sign_in', 'session_created', 'session_revoked', 'password_changed', 'email_changed',"
    " 'oauth_linked', 'breaker_limit_set'"
)

UPGRADE = [
    "ALTER TABLE users ADD COLUMN status text NOT NULL DEFAULT 'active'",
    "ALTER TABLE users ADD COLUMN deletion_requested_at timestamptz",
    """
    ALTER TABLE users ADD CONSTRAINT users_status CHECK (
        (status = 'active' AND deletion_requested_at IS NULL)
        OR (status = 'deleting' AND deletion_requested_at IS NOT NULL)
    )
    """,
    "GRANT UPDATE (status, deletion_requested_at) ON users TO synapse_app",
    """
    CREATE VIEW pending_deletions AS
        SELECT id AS user_id, deletion_requested_at FROM users WHERE status = 'deleting'
    """,
    "GRANT SELECT ON pending_deletions TO synapse_sched",
    """
    CREATE OR REPLACE VIEW due_pending_grades AS
        SELECT p.id, p.user_id, p.next_attempt_at
        FROM pending_grades p JOIN users u ON u.id = p.user_id
        WHERE p.status = 'pending' AND u.status = 'active'
    """,
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    f"""
    ALTER TABLE audit_events ADD CONSTRAINT audit_events_type
        CHECK (event_type IN ({OLD_TYPES}, 'account_deletion_requested', 'account_deleted'))
    """,
    """
    CREATE TABLE deletion_tombstones (
        user_ref text PRIMARY KEY,
        requested_at timestamptz NOT NULL,
        deleted_at timestamptz NOT NULL
    )
    """,
    "GRANT EXECUTE ON FUNCTION app_current_user_id() TO synapse_maint",
    "GRANT SELECT, INSERT ON deletion_tombstones TO synapse_maint",
    "GRANT SELECT, INSERT ON audit_events TO synapse_maint",
    "GRANT UPDATE (actor_user_id, actor_kind, ip_hash) ON audit_events TO synapse_maint",
    """
    CREATE POLICY audit_events_maint_anonymise ON audit_events FOR UPDATE TO synapse_maint
        USING (actor_user_id = app_current_user_id())
        WITH CHECK (actor_user_id IS NULL AND actor_kind = 'anonymous')
    """,
    # An UPDATE also needs the new row to be visible, and an anonymised row belongs to no user.
    """
    CREATE POLICY audit_events_maint_anonymous ON audit_events FOR SELECT TO synapse_maint
        USING (actor_user_id IS NULL)
    """,
    """
    CREATE POLICY questions_maint_owner ON questions TO synapse_maint
        USING (owner_user_id = app_current_user_id())
        WITH CHECK (owner_user_id = app_current_user_id())
    """,
    *[f"GRANT SELECT, DELETE ON {table} TO synapse_maint" for table in DELETABLE],
]

DOWNGRADE = [
    *[f"REVOKE ALL ON {table} FROM synapse_maint" for table in DELETABLE],
    "DROP POLICY questions_maint_owner ON questions",
    "DROP POLICY audit_events_maint_anonymise ON audit_events",
    "DROP POLICY audit_events_maint_anonymous ON audit_events",
    "REVOKE ALL ON audit_events FROM synapse_maint",
    "REVOKE ALL ON FUNCTION app_current_user_id() FROM synapse_maint",
    "DROP TABLE deletion_tombstones",
    """
    DELETE FROM audit_events
    WHERE event_type IN ('account_deletion_requested', 'account_deleted')
    """,
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    f"""
    ALTER TABLE audit_events ADD CONSTRAINT audit_events_type CHECK (event_type IN ({OLD_TYPES}))
    """,
    """
    CREATE OR REPLACE VIEW due_pending_grades AS
        SELECT id, user_id, next_attempt_at FROM pending_grades WHERE status = 'pending'
    """,
    "DROP VIEW pending_deletions",
    "ALTER TABLE users DROP CONSTRAINT users_status",
    "ALTER TABLE users DROP COLUMN deletion_requested_at",
    "ALTER TABLE users DROP COLUMN status",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
