"""Concept states and misconception flags.

A concept's state is decided by `learning.core.knowledge.effective_state` from its stored inputs,
never read from a stored label. `knowledge_states` keeps those inputs: the mastery score, whether
the learner said "I don't know this" with no later pass (`cleared`), whether a correct apply or
transfer answer or an inferred pass has been seen (`applied`), and whether the concept has been
Learned before (`once_learned`, which Fading needs). The old `state` label goes: nothing reads it.

Evidence rows gain the question they came from (`question_id`), its level, the learner's "sure"
tag, the key points the answer touched, and a new kind `question_retracted`, which cancels the
effect of a question's answers on replay.

`misconception_flags` holds one row per (learner, concept, key point): `open` after a wrong answer
tagged sure, `closed` after a later correct answer on that key point. It is user-owned (RLS,
`user_id NOT NULL`) and written only by `learning.service.record_evidence`.

`question_evidence_index` lists the learners with evidence on a question (ids only, owned by the
migrate role), so a retraction can find the learners to replay.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS_BEFORE = (
    "'check_answer', 'probe_answer', 'self_report', 'inferred_pass', 'chat_signal', 'memory_edit',"
    " 'downstream_mistake'"
)

# The audit event types before this revision (the list 0025 leaves, with its byo key types).
AUDIT_TYPES_BEFORE = (
    "'sign_in', 'session_created', 'session_revoked', 'password_changed', 'email_changed',"
    " 'oauth_linked', 'breaker_limit_set', 'account_deletion_requested', 'account_deleted',"
    " 'memory_bulk_edit', 'export_requested', 'export_downloaded', 'memory_reset',"
    " 'byo_key_saved', 'byo_key_first_used', 'byo_key_deleted'"
)

UPGRADE = [
    "ALTER TABLE evidence_events ADD COLUMN question_id uuid REFERENCES questions (id)",
    "ALTER TABLE evidence_events ADD COLUMN level text",
    "ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_level"
    " CHECK (level IN ('recall', 'apply', 'transfer'))",
    "ALTER TABLE evidence_events ADD COLUMN sure boolean NOT NULL DEFAULT false",
    "ALTER TABLE evidence_events ADD COLUMN key_point_ids text[]",
    "ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_key_points"
    " CHECK (key_point_ids IS NULL OR cardinality(key_point_ids) >= 1)",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    f"ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    f" CHECK (kind IN ({KINDS_BEFORE}, 'question_retracted'))",
    "ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_retraction"
    " CHECK (kind <> 'question_retracted' OR question_id IS NOT NULL)",
    "CREATE INDEX evidence_events_question ON evidence_events (user_id, question_id)"
    " WHERE question_id IS NOT NULL",
    # A retraction is written by the maintenance job, through `record_evidence`.
    "GRANT INSERT ON evidence_events TO synapse_maint",
    # A graded answer waiting for its grader keeps the learner's "sure" tag until it is graded.
    "ALTER TABLE pending_grades ADD COLUMN sure boolean NOT NULL DEFAULT false",
    "ALTER TABLE knowledge_states ADD COLUMN cleared boolean NOT NULL DEFAULT false",
    "ALTER TABLE knowledge_states ADD COLUMN applied boolean NOT NULL DEFAULT false",
    "ALTER TABLE knowledge_states ADD COLUMN once_learned boolean NOT NULL DEFAULT false",
    "ALTER TABLE knowledge_states DROP CONSTRAINT knowledge_states_state",
    "ALTER TABLE knowledge_states DROP COLUMN state",
    """
    CREATE TABLE misconception_flags (
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        concept_id uuid NOT NULL REFERENCES concepts (id),
        key_point_id text NOT NULL,
        status text NOT NULL,
        question_id uuid REFERENCES questions (id),
        updated_seq bigint NOT NULL,
        updated_at timestamptz NOT NULL,
        PRIMARY KEY (user_id, concept_id, key_point_id),
        CONSTRAINT misconception_flags_status CHECK (status IN ('open', 'closed')),
        CONSTRAINT misconception_flags_key_length
            CHECK (char_length(key_point_id) BETWEEN 1 AND 100),
        CONSTRAINT misconception_flags_seq CHECK (updated_seq >= 1)
    )
    """,
    "ALTER TABLE misconception_flags ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY misconception_flags_owner ON misconception_flags
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT, UPDATE ON misconception_flags TO synapse_app",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON misconception_flags TO synapse_maint",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON knowledge_states TO synapse_maint",
    """
    CREATE VIEW question_evidence_index AS
        SELECT DISTINCT user_id, question_id FROM evidence_events WHERE question_id IS NOT NULL
    """,
    "GRANT SELECT ON question_evidence_index TO synapse_maint",
    # An operator retraction is audited.
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    "ALTER TABLE audit_events ADD CONSTRAINT audit_events_type CHECK (event_type IN"
    f" ({AUDIT_TYPES_BEFORE}, 'question_retracted'))",
]

DOWNGRADE = [
    "DELETE FROM audit_events WHERE event_type = 'question_retracted'",
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    "ALTER TABLE audit_events ADD CONSTRAINT audit_events_type CHECK (event_type IN"
    f" ({AUDIT_TYPES_BEFORE}))",
    "REVOKE SELECT ON question_evidence_index FROM synapse_maint",
    "DROP VIEW question_evidence_index",
    "DROP TABLE misconception_flags",
    "ALTER TABLE knowledge_states ADD COLUMN state text NOT NULL DEFAULT 'unknown'",
    "ALTER TABLE knowledge_states ADD CONSTRAINT knowledge_states_state"
    " CHECK (state IN ('unknown', 'known'))",
    "UPDATE knowledge_states SET state = 'known' WHERE applied OR once_learned",
    "ALTER TABLE knowledge_states DROP COLUMN once_learned",
    "ALTER TABLE knowledge_states DROP COLUMN applied",
    "ALTER TABLE knowledge_states DROP COLUMN cleared",
    "ALTER TABLE pending_grades DROP COLUMN sure",
    "REVOKE INSERT ON evidence_events FROM synapse_maint",
    "DROP INDEX evidence_events_question",
    "DELETE FROM evidence_events WHERE kind = 'question_retracted'",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_retraction",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    f"ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    f" CHECK (kind IN ({KINDS_BEFORE}))",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_key_points",
    "ALTER TABLE evidence_events DROP COLUMN key_point_ids",
    "ALTER TABLE evidence_events DROP COLUMN sure",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_level",
    "ALTER TABLE evidence_events DROP COLUMN level",
    "ALTER TABLE evidence_events DROP COLUMN question_id",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
