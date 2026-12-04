"""Verifications: the 2-question check that follows "I know this".

A verification belongs to one user and one concept. It holds the ids of the questions it asks
(none while the bank is being filled), a status, and when it started; the answers are the
ordinary `check_answers` rows. `self_report` becomes a kind of evidence event.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    "ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    " CHECK (kind IN ('check_answer', 'probe_answer', 'self_report'))",
    """
    CREATE TABLE verifications (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        concept_id uuid NOT NULL REFERENCES concepts (id),
        status text NOT NULL,
        question_ids uuid[] NOT NULL DEFAULT '{}',
        self_report_seq bigint,
        idempotency_key text NOT NULL,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL,
        ended_at timestamptz,
        CONSTRAINT verifications_key UNIQUE (user_id, idempotency_key),
        CONSTRAINT verifications_status
            CHECK (status IN ('preparing', 'verifying', 'done', 'dropped')),
        CONSTRAINT verifications_ended
            CHECK ((status IN ('done', 'dropped')) = (ended_at IS NOT NULL)),
        CONSTRAINT verifications_questions
            CHECK (status = 'preparing' OR status = 'dropped' OR cardinality(question_ids) = 2),
        CONSTRAINT verifications_key_length CHECK (char_length(idempotency_key) BETWEEN 1 AND 200)
    )
    """,
    # One open verification per user and concept.
    "CREATE UNIQUE INDEX verifications_open ON verifications (user_id, concept_id)"
    " WHERE status IN ('preparing', 'verifying')",
    "CREATE INDEX verifications_concept ON verifications (user_id, concept_id, created_at)",
    "ALTER TABLE verifications ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY verifications_owner ON verifications
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON verifications TO synapse_app",
    "GRANT UPDATE (status, question_ids, updated_at, ended_at) ON verifications TO synapse_app",
]

DOWNGRADE = [
    "DROP TABLE verifications",
    "DELETE FROM evidence_events WHERE kind = 'self_report'",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    "ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    " CHECK (kind IN ('check_answer', 'probe_answer'))",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
