"""Memory resets: a learner wipes their learning memory and keeps the account.

`memory_resets` is the job row: `queued` until the maintenance job has deleted the memory, then
`done`; `failed` when the retries run out. A request names an idempotency key, so the same
request sent twice gives one row; at most one `queued` reset per learner. The app role only
inserts and reads it; the job (`synapse_maint`) moves it on. `pending_memory_resets` is the
scheduler's id-only view of queued rows of active learners.

Before it deletes anything, the job cancels the learner's pending extractions and grades: they
end as `skipped`, so a job still holding one writes nothing afterwards. The audit log gains
`memory_reset`.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_TYPES = (
    "'sign_in', 'session_created', 'session_revoked', 'password_changed', 'email_changed',"
    " 'oauth_linked', 'breaker_limit_set', 'account_deletion_requested', 'account_deleted',"
    " 'memory_bulk_edit', 'export_requested', 'export_downloaded'"
)
# The job tables a reset cancels, with their statuses before this revision.
CANCELLED = {
    "memory_extractions": "'pending', 'done', 'failed'",
    "pending_grades": "'pending', 'graded', 'failed'",
}

UPGRADE = [
    """
    CREATE TABLE memory_resets (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        status text NOT NULL,
        idempotency_key text NOT NULL,
        attempts integer NOT NULL DEFAULT 0,
        next_attempt_at timestamptz NOT NULL,
        lease_until timestamptz,
        error_code text,
        traceparent text,
        request_id text,
        created_at timestamptz NOT NULL,
        ended_at timestamptz,
        CONSTRAINT memory_resets_status CHECK (status IN ('queued', 'done', 'failed')),
        CONSTRAINT memory_resets_ended CHECK ((status = 'queued') = (ended_at IS NULL)),
        CONSTRAINT memory_resets_failed CHECK (status <> 'failed' OR error_code IS NOT NULL),
        CONSTRAINT memory_resets_attempts CHECK (attempts >= 0),
        CONSTRAINT memory_resets_key UNIQUE (user_id, idempotency_key)
    )
    """,
    "CREATE UNIQUE INDEX memory_resets_one_queued ON memory_resets (user_id)"
    " WHERE status = 'queued'",
    "CREATE INDEX memory_resets_due ON memory_resets (next_attempt_at) WHERE status = 'queued'",
    "ALTER TABLE memory_resets ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY memory_resets_owner ON memory_resets
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON memory_resets TO synapse_app",
    "GRANT SELECT, DELETE ON memory_resets TO synapse_maint",
    "GRANT UPDATE (status, attempts, next_attempt_at, lease_until, error_code, ended_at)"
    " ON memory_resets TO synapse_maint",
    """
    CREATE VIEW pending_memory_resets AS
        SELECT r.id, r.user_id, r.next_attempt_at, r.lease_until
        FROM memory_resets r JOIN users u ON u.id = r.user_id
        WHERE r.status = 'queued' AND u.status = 'active' AND NOT u.is_demo
    """,
    "GRANT SELECT ON pending_memory_resets TO synapse_sched",
    *[
        statement
        for table, statuses in CANCELLED.items()
        for statement in (
            f"ALTER TABLE {table} DROP CONSTRAINT {table}_status",
            f"ALTER TABLE {table} ADD CONSTRAINT {table}_status"
            f" CHECK (status IN ({statuses}, 'skipped'))",
            f"GRANT UPDATE (status, ended_at) ON {table} TO synapse_maint",
        )
    ],
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    f"ALTER TABLE audit_events ADD CONSTRAINT audit_events_type"
    f" CHECK (event_type IN ({OLD_TYPES}, 'memory_reset'))",
]

DOWNGRADE = [
    "DELETE FROM audit_events WHERE event_type = 'memory_reset'",
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    f"ALTER TABLE audit_events ADD CONSTRAINT audit_events_type"
    f" CHECK (event_type IN ({OLD_TYPES}))",
    *[
        statement
        for table, statuses in CANCELLED.items()
        for statement in (
            f"REVOKE UPDATE (status, ended_at) ON {table} FROM synapse_maint",
            f"DELETE FROM {table} WHERE status = 'skipped'",  # noqa: S608 (constant names)
            f"ALTER TABLE {table} DROP CONSTRAINT {table}_status",
            f"ALTER TABLE {table} ADD CONSTRAINT {table}_status CHECK (status IN ({statuses}))",
        )
    ],
    "DROP VIEW pending_memory_resets",
    "DROP TABLE memory_resets",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
