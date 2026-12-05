"""Memory extraction: one job row per quiet thread and last message.

`memory_extractions` is the job row: it is keyed on the thread and the newest finished
message it covers, so a thread that goes quiet twice makes two rows, each covering only the
messages after the one before. It stores the trace of the request that last wrote to the thread
(`tutor_threads` keeps that now). `users.is_demo` is the flag the sweepers skip (the demo account
itself comes later). Two id-only views serve the scheduler role: `quiet_threads` (threads with no
open reply and no extraction yet for their newest finished message; the caller filters by time)
and `pending_extractions` (waiting rows). Both leave out demo users and users being deleted.
The evidence log accepts a new kind, `chat_signal`.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-05
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = "'check_answer', 'probe_answer', 'self_report', 'inferred_pass'"

UPGRADE = [
    "ALTER TABLE users ADD COLUMN is_demo boolean NOT NULL DEFAULT false",
    "ALTER TABLE tutor_threads ADD COLUMN last_traceparent text",
    "ALTER TABLE tutor_threads ADD COLUMN last_request_id text",
    "GRANT UPDATE (last_traceparent, last_request_id) ON tutor_threads TO synapse_app",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    f"ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    f" CHECK (kind IN ({OLD_KINDS}, 'chat_signal'))",
    """
    CREATE TABLE memory_extractions (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        thread_id uuid NOT NULL REFERENCES tutor_threads (id) ON DELETE CASCADE,
        last_message_id uuid NOT NULL REFERENCES messages (id) ON DELETE CASCADE,
        from_seq bigint NOT NULL,
        to_seq bigint NOT NULL,
        quiet_since timestamptz NOT NULL,
        status text NOT NULL,
        attempts integer NOT NULL DEFAULT 0,
        next_attempt_at timestamptz NOT NULL,
        error_code text,
        notes_count integer,
        prompt_id text,
        model text,
        traceparent text,
        request_id text,
        created_at timestamptz NOT NULL,
        ended_at timestamptz,
        CONSTRAINT memory_extractions_once UNIQUE (thread_id, last_message_id),
        CONSTRAINT memory_extractions_status CHECK (status IN ('pending', 'done', 'failed')),
        CONSTRAINT memory_extractions_ended CHECK ((status = 'pending') = (ended_at IS NULL)),
        CONSTRAINT memory_extractions_failed CHECK (status <> 'failed' OR error_code IS NOT NULL),
        CONSTRAINT memory_extractions_range CHECK (from_seq < to_seq)
    )
    """,
    "CREATE INDEX memory_extractions_thread ON memory_extractions (thread_id, to_seq)",
    "CREATE INDEX memory_extractions_pending ON memory_extractions (next_attempt_at)"
    " WHERE status = 'pending'",
    "ALTER TABLE memory_extractions ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY memory_extractions_owner ON memory_extractions
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON memory_extractions TO synapse_app",
    "GRANT UPDATE (status, attempts, next_attempt_at, error_code, notes_count, prompt_id, model,"
    " ended_at) ON memory_extractions TO synapse_app",
    "GRANT SELECT, DELETE ON memory_extractions TO synapse_maint",
    # Ids and times only. The newest finished message is the one the extraction is keyed on; the
    # thread's last activity is the newest change of any of its messages.
    """
    CREATE VIEW quiet_threads AS
        SELECT t.id, t.user_id, lm.id AS last_message_id, act.last_at AS last_message_at
        FROM tutor_threads t
        JOIN users u ON u.id = t.user_id AND u.status = 'active' AND NOT u.is_demo
        CROSS JOIN LATERAL (
            SELECT m.id FROM messages m
            WHERE m.thread_id = t.id AND m.status = 'complete'
            ORDER BY m.seq DESC LIMIT 1
        ) lm
        CROSS JOIN LATERAL (
            SELECT max(m.updated_at) AS last_at FROM messages m WHERE m.thread_id = t.id
        ) act
        WHERE NOT EXISTS (
                SELECT 1 FROM messages m WHERE m.thread_id = t.id AND m.status = 'streaming')
            AND NOT EXISTS (
                SELECT 1 FROM memory_extractions e
                WHERE e.thread_id = t.id AND e.last_message_id = lm.id)
    """,
    "GRANT SELECT ON quiet_threads TO synapse_sched",
    """
    CREATE VIEW pending_extractions AS
        SELECT e.id, e.user_id, e.next_attempt_at, e.created_at, e.traceparent, e.request_id
        FROM memory_extractions e JOIN users u ON u.id = e.user_id
        WHERE e.status = 'pending' AND u.status = 'active' AND NOT u.is_demo
    """,
    "GRANT SELECT ON pending_extractions TO synapse_sched",
]

DOWNGRADE = [
    "DROP VIEW pending_extractions",
    "DROP VIEW quiet_threads",
    "DROP TABLE memory_extractions",
    "DELETE FROM evidence_events WHERE kind = 'chat_signal'",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    f"ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    f" CHECK (kind IN ({OLD_KINDS}))",
    "ALTER TABLE tutor_threads DROP COLUMN last_request_id",
    "ALTER TABLE tutor_threads DROP COLUMN last_traceparent",
    "ALTER TABLE users DROP COLUMN is_demo",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
