"""The audit log: security events, append-only.

`audit_events` holds what happened, to whom (the actor, null when nobody is known, such as a
sign-in with an unknown address), the result and a keyed hash of the client IP. The app role can
read and insert rows, never change, delete or truncate them. Row-level security shows a user only
their own events, and lets a row be written for the current user or for nobody.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE audit_events (
        id uuid PRIMARY KEY,
        occurred_at timestamptz NOT NULL,
        event_type text NOT NULL,
        actor_user_id uuid,
        result text NOT NULL,
        ip_hash text,
        CONSTRAINT audit_events_type CHECK (event_type IN (
            'sign_in', 'session_created', 'session_revoked',
            'password_changed', 'email_changed', 'oauth_linked'
        )),
        CONSTRAINT audit_events_result CHECK (result IN ('success', 'failure'))
    )
    """,
    "CREATE INDEX audit_events_actor ON audit_events (actor_user_id, occurred_at)",
    "ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY audit_events_read ON audit_events FOR SELECT
        USING (actor_user_id = app_current_user_id())
    """,
    """
    CREATE POLICY audit_events_write ON audit_events FOR INSERT
        WITH CHECK (actor_user_id IS NULL OR actor_user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON audit_events TO synapse_app",
]

DOWNGRADE = [
    "DROP TABLE audit_events",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
