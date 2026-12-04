"""Tutor threads: one conversation per user per concept, and its messages.

A learner message and the assistant reply to it are rows of `messages`. The assistant row is
written with status `streaming` before the model is called and finished (`complete` or `failed`,
with the text so far) when the stream ends; a partial index allows one streaming reply per thread.
`stale_streaming_messages` shows the sweeper (ids only) the replies that never finished.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE tutor_threads (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        concept_id uuid NOT NULL REFERENCES concepts (id),
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL,
        CONSTRAINT tutor_threads_one_per_concept UNIQUE (user_id, concept_id)
    )
    """,
    """
    CREATE TABLE messages (
        id uuid PRIMARY KEY,
        thread_id uuid NOT NULL REFERENCES tutor_threads (id) ON DELETE CASCADE,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        seq bigint GENERATED ALWAYS AS IDENTITY,
        role text NOT NULL,
        content text NOT NULL,
        status text NOT NULL,
        reply_to_id uuid REFERENCES messages (id),
        error_code text,
        prompt_id text,
        model text,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL,
        CONSTRAINT messages_role CHECK (role IN ('user', 'assistant')),
        CONSTRAINT messages_status CHECK (status IN ('complete', 'streaming', 'failed')),
        CONSTRAINT messages_learner_complete CHECK (role = 'assistant' OR status = 'complete'),
        CONSTRAINT messages_failed_code CHECK (status <> 'failed' OR error_code IS NOT NULL),
        CONSTRAINT messages_reply CHECK (role = 'assistant' OR reply_to_id IS NULL),
        CONSTRAINT messages_learner_length
            CHECK (role = 'assistant' OR char_length(content) BETWEEN 1 AND 4000)
    )
    """,
    "CREATE INDEX messages_thread ON messages (thread_id, seq)",
    "CREATE INDEX messages_user ON messages (user_id)",
    "CREATE UNIQUE INDEX messages_one_streaming ON messages (thread_id) WHERE status = 'streaming'",
    "CREATE INDEX messages_streaming ON messages (updated_at) WHERE status = 'streaming'",
    "ALTER TABLE tutor_threads ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY tutor_threads_owner ON tutor_threads
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "ALTER TABLE messages ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY messages_owner ON messages
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON tutor_threads TO synapse_app",
    "GRANT UPDATE (updated_at) ON tutor_threads TO synapse_app",
    "GRANT SELECT, INSERT ON messages TO synapse_app",
    "GRANT UPDATE (content, status, error_code, prompt_id, model, updated_at)"
    " ON messages TO synapse_app",
    # Ids only: the sweeper finds which user's reply is stuck, then acts as that user.
    """
    CREATE VIEW stale_streaming_messages AS
        SELECT id, user_id, updated_at FROM messages WHERE status = 'streaming'
    """,
    "GRANT SELECT ON stale_streaming_messages TO synapse_sched",
]

DOWNGRADE = [
    "DROP VIEW stale_streaming_messages",
    "DROP TABLE messages",
    "DROP TABLE tutor_threads",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
