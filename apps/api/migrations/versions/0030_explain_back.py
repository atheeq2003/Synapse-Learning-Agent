"""Explain it back: a learner explains a concept in their own words and a grader checks it against
the concept's key points.

`explain_backs` keeps one row per graded explanation: the text, the per-point grade, the verdict and
the evidence event it wrote (`evidence_seq`). A repeated idempotency key returns that row. The
evidence log accepts a new kind, `explain_back`; the verdict and the state come from
`record_evidence`, never from this table.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = (
    "'check_answer', 'probe_answer', 'self_report', 'inferred_pass', 'chat_signal', 'memory_edit',"
    " 'downstream_mistake', 'question_retracted'"
)

UPGRADE = [
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    f"ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    f" CHECK (kind IN ({OLD_KINDS}, 'explain_back'))",
    """
    CREATE TABLE explain_backs (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        concept_id uuid NOT NULL REFERENCES concepts (id),
        idempotency_key text NOT NULL,
        answer_text text NOT NULL,
        grade jsonb NOT NULL,
        passed boolean NOT NULL,
        grader_prompt_id text NOT NULL,
        grader_model text NOT NULL,
        evidence_seq bigint NOT NULL,
        created_at timestamptz NOT NULL,
        CONSTRAINT explain_backs_key UNIQUE (user_id, idempotency_key),
        CONSTRAINT explain_backs_key_length CHECK (char_length(idempotency_key) BETWEEN 1 AND 200),
        CONSTRAINT explain_backs_answer_length CHECK (char_length(answer_text) BETWEEN 1 AND 2000)
    )
    """,
    "CREATE INDEX explain_backs_concept ON explain_backs (user_id, concept_id, created_at)",
    "ALTER TABLE explain_backs ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY explain_backs_owner ON explain_backs
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    # Rows are written once and never changed by the app role.
    "GRANT SELECT, INSERT ON explain_backs TO synapse_app",
    # Account deletion and memory reset remove a learner's rows as the maintenance role.
    "GRANT SELECT, DELETE ON explain_backs TO synapse_maint",
]

DOWNGRADE = [
    "DROP TABLE explain_backs",
    "DELETE FROM evidence_events WHERE kind = 'explain_back'",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    f"ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    f" CHECK (kind IN ({OLD_KINDS}))",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
