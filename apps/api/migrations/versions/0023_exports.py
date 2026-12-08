"""Exports: one job row per archive of a learner's memory.

`exports` is the job row: `queued` until the job stores the archive, then `ready` with its
storage key and a 24-hour `expires_at`; `failed` when the retries run out; `expired` once the
sweep has deleted the archive. At most one `queued` export per learner, so a repeated request
returns the one in progress. Two id-only views serve the scheduler role: `pending_exports`
(queued rows of active learners) and `ready_exports` (archives and their expiry). The audit log
gains `export_requested` and `export_downloaded`.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_TYPES = (
    "'sign_in', 'session_created', 'session_revoked', 'password_changed', 'email_changed',"
    " 'oauth_linked', 'breaker_limit_set', 'account_deletion_requested', 'account_deleted',"
    " 'memory_bulk_edit'"
)

UPGRADE = [
    """
    CREATE TABLE exports (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        status text NOT NULL,
        attempts integer NOT NULL DEFAULT 0,
        next_attempt_at timestamptz NOT NULL,
        lease_until timestamptz,
        storage_key text,
        size_bytes bigint,
        error_code text,
        traceparent text,
        request_id text,
        created_at timestamptz NOT NULL,
        ready_at timestamptz,
        expires_at timestamptz,
        ended_at timestamptz,
        CONSTRAINT exports_status CHECK (status IN ('queued', 'ready', 'failed', 'expired')),
        CONSTRAINT exports_ended CHECK ((status = 'queued') = (ended_at IS NULL)),
        CONSTRAINT exports_ready CHECK (
            status <> 'ready' OR (storage_key IS NOT NULL AND expires_at IS NOT NULL)
        ),
        CONSTRAINT exports_failed CHECK (status <> 'failed' OR error_code IS NOT NULL),
        CONSTRAINT exports_attempts CHECK (attempts >= 0)
    )
    """,
    "CREATE UNIQUE INDEX exports_one_queued ON exports (user_id) WHERE status = 'queued'",
    "CREATE INDEX exports_due ON exports (next_attempt_at) WHERE status = 'queued'",
    "CREATE INDEX exports_expiry ON exports (expires_at) WHERE status = 'ready'",
    "ALTER TABLE exports ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY exports_owner ON exports
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON exports TO synapse_app",
    "GRANT UPDATE (status, attempts, next_attempt_at, lease_until, storage_key, size_bytes,"
    " error_code, ready_at, expires_at, ended_at) ON exports TO synapse_app",
    "GRANT SELECT, DELETE ON exports TO synapse_maint",
    """
    CREATE VIEW pending_exports AS
        SELECT e.id, e.user_id, e.next_attempt_at, e.lease_until
        FROM exports e JOIN users u ON u.id = e.user_id
        WHERE e.status = 'queued' AND u.status = 'active' AND NOT u.is_demo
    """,
    "GRANT SELECT ON pending_exports TO synapse_sched",
    """
    CREATE VIEW ready_exports AS
        SELECT e.id, e.user_id, e.storage_key, e.expires_at
        FROM exports e
        WHERE e.status = 'ready'
    """,
    "GRANT SELECT ON ready_exports TO synapse_sched",
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    f"ALTER TABLE audit_events ADD CONSTRAINT audit_events_type"
    f" CHECK (event_type IN ({OLD_TYPES}, 'export_requested', 'export_downloaded'))",
]

DOWNGRADE = [
    "DELETE FROM audit_events WHERE event_type IN ('export_requested', 'export_downloaded')",
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    f"ALTER TABLE audit_events ADD CONSTRAINT audit_events_type"
    f" CHECK (event_type IN ({OLD_TYPES}))",
    "DROP VIEW ready_exports",
    "DROP VIEW pending_exports",
    "DROP TABLE exports",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
