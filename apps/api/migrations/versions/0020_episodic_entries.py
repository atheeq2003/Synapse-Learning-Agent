"""Episodic entries: what the app notes about how one learner learns, one append-only row each.

The first kind is `rating` (helpful or not, on a tutor message or one analogy block in it); later
kinds hold notes taken from finished threads. A changed mind is a newer row: the app role can
insert and read rows, never update or delete them. Only the maintenance role deletes, when an
account is deleted. `idempotency_key` makes a retried write return the first row.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-05
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE episodic_entries (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        kind text NOT NULL,
        concept_id uuid REFERENCES concepts (id),
        thread_id uuid REFERENCES tutor_threads (id),
        message_id uuid REFERENCES messages (id),
        payload jsonb NOT NULL DEFAULT '{}'::jsonb,
        idempotency_key text NOT NULL,
        created_at timestamptz NOT NULL,
        CONSTRAINT episodic_entries_key UNIQUE (user_id, idempotency_key),
        CONSTRAINT episodic_entries_kind CHECK (kind ~ '^[a-z][a-z_]{0,29}$'),
        CONSTRAINT episodic_entries_payload
            CHECK (jsonb_typeof(payload) = 'object' AND octet_length(payload::text) <= 2000),
        CONSTRAINT episodic_entries_key_length
            CHECK (char_length(idempotency_key) BETWEEN 1 AND 200)
    )
    """,
    "CREATE INDEX episodic_entries_thread ON episodic_entries (user_id, thread_id, created_at)",
    "ALTER TABLE episodic_entries ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY episodic_entries_owner ON episodic_entries
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON episodic_entries TO synapse_app",
    "GRANT SELECT, DELETE ON episodic_entries TO synapse_maint",
]

DOWNGRADE = [
    "DROP TABLE episodic_entries",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
